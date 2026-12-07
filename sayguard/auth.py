"""Login, API keys and LAN binding (B5, #32; docs/INTERFACES.md sections 4 and 5).

Only a config that saves settings (local_file) has a login.  Its PIN (pin.json) and sessions
(sessions.json) live in its state folder, next to local.yaml; the API keys live in local.yaml under
auth.api_keys, made in the dashboard (keys in the base config are not used; a warning at start says so).
There is no default PIN.

GET    /api/auth/status           {auth_required, has_pin, logged_in, local, pin_digits, lan: {enabled, active}}
POST   /api/auth/setup {pin, old_pin}
                                  no PIN yet: sets the first one, from a local request only (else 403
                                  local_only), ends any session left from before, and logs in.  A PIN set:
                                  changes it, with a session and the current PIN (no session 401, wrong
                                  or missing current PIN 403, 429 locked like a login); every other
                                  session ends.  400 bad_pin for a PIN that breaks the rules.
POST   /api/auth/login {pin}      sets the session cookie sg_session_<port> (and ends this browser's old
                                  session); 403 wrong_pin, 409 no_pin, 429 locked (with Retry-After)
POST   /api/auth/logout           ends this session
GET    /api/auth/keys             the API keys, without their hashes
POST   /api/auth/keys {name, scope}   a new key ("read" or "write"); the key itself is in "key", shown once
DELETE /api/auth/keys/{id}        revokes a key: its next request answers 401
POST   /api/auth/lan {enabled}    saves lan.enabled, which takes effect at the next start:
                                  {enabled, restart_required, restarting}; 409 no_pin
Also: 503 pin_damaged from login, setup and lan (the PIN file cannot be read: try again, or reset it with
reset-pin; never counted as a wrong PIN); 503 state_unwritable from the writes (a PIN, session or settings file
cannot be written); 503 settings_busy from any of them (the settings cannot be read right now).
On a config without local_file every /api/auth endpoint answers 409 settings_off to a local request (from the
LAN, 403 lan_off comes first).  There is no reset endpoint: a forgotten PIN is reset at the host with
`python -m sayguard reset-pin` (reset_pin_cli).

Who may do what (AuthGuard, behind LocalGuard):
  "/" and /static/        open, so the dashboard can show the PIN prompt
  writes (POST/PUT/PATCH/DELETE)   a session or a "write" API key (401 without, 403 for a "read" key);
                          login, logout and setup are let through and decide for themselves
  other /api/auth/        a session (API keys cannot manage the PIN, the keys or LAN access)
  /api/docs, OpenAPI      a session, even locally
  other reads, streams    open to local requests; from the LAN a session, a "write" key, or a "read"
                          key for GET /api/state, /api/config, /api/events, /api/cameras, /api/rules
  config without local_file   local requests may do everything (no login); LAN requests are refused (403
                          lan_off), except reads of "/", /static/ and /favicon.ico
  WebSockets (none exist yet)   a host LocalGuard accepts and, when one is sent, a same-site Origin (browsers
                          always send one), then local peers, and from the LAN a session; others are closed
                          (1008).  Keys never let one in; from the LAN, a key header that matches no key
                          closes it too (a local one is not looked at for keys).
An X-SayGuard-Key header that does not match a key (or comes more than once) is refused (401) on every http
path above except "/", /static/ and /favicon.ico (which need nothing), on a config that has a login.  A
camera stream that is already open asks again every few seconds (access_check), so logging out, a PIN change
or a revoked key also ends it.

"Local" is the TCP peer (scope["client"]) being a loopback address, never the Host header, Origin or
X-Forwarded-For.  All loopback addresses share one failed-PIN count.  The PIN rules follow D5, decided
on 11/16 as #13's default (six digits or more; the upper bound of 12 is B5's own).
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import cookie_parser

from .config import (SettingsBusy, SettingsOff, _write_bytes_durably, effective, local_error, local_path, read_base,
                     read_local, saves_settings, update_local)
from .netguard import host_allowed, write_allowed
from .runtime import current, request_restart

log = logging.getLogger("sayguard.auth")

PIN_DIGITS = (6, 12)              # D5 (11/16, #13's default): six digits or more; 12 is B5's upper bound
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1     # 16 MiB and a few tens of ms per check
SCRYPT_MAXMEM = 64 * 1024 * 1024  # a damaged pin.json cannot make a check use more than this
SESSION_TTL_S = 30 * 24 * 3600    # D5 (11/16, #13's default): each device stays logged in for 30 days
MAX_SESSIONS = 200                # the oldest go first
READ_RETRY_S = 2.0                # sessions.json held open by a scanner or a backup: retried, never taken as empty
FAILED_READ_HOLD_S = 1.0          # after a read that failed even so, requests answer 503 at once for this long
STREAM_RECHECK_S = 3.0            # an open camera stream asks again this often whether it may go on
FAILS_PER_ADDRESS, ADDRESS_LOCK_S, FAIL_MEMORY_S = 5, 300, 900
LAN_FAILS, LAN_WINDOW_S, LAN_PAUSE_S = 20, 600, 600
BUSY_RETRY_S = 2.0                # the remaining tries are all being checked right now (parallel requests)
MAX_OPEN_BODY = 4096              # bytes: login, logout and setup carry a PIN or two, nothing more
MAX_KEYS = 50
KEY_HEADER = "x-sayguard-key"
KEY_RE = re.compile(r"sgk_([0-9a-f]{8})_([A-Za-z0-9_-]{43})")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
HEX64 = re.compile(r"[0-9a-f]{64}")
READ_KEY_PATHS = re.compile(r"/api/(?:state|config|events|cameras|rules)/?")
DOC_PATHS = re.compile(r"/api/docs(?:/.*)?|/docs(?:/.*)?|/redoc(?:/.*)?|(?:/api)?/openapi\.json")
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
SELF_CHECKING = {("GET", "/api/auth/status"), ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"),
                 ("POST", "/api/auth/setup")}

_pin_lock = threading.Lock()          # one PIN change at a time (check the current PIN, then write)
_sessions_lock = threading.RLock()
_sessions_cache: dict[str, tuple[Any, dict[str, float]]] = {}   # sessions.json -> (stat stamp, {sha256: expires})
_sessions_failed: dict[str, float] = {}     # sessions.json -> monotonic time its last read failed


def _err(status: int, code: str, message: str, headers: dict | None = None) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message}, headers=headers)


# ------------------------------------------------------------------------------------ where things live
def state_dir(cfg: Mapping[str, Any]) -> Path:
    """The config's state folder (the one that holds local.yaml); SettingsOff without local_file."""
    p = local_path(cfg)
    if p is None:
        raise SettingsOff()
    return p.parent


def _pin_file(cfg) -> Path:
    return state_dir(cfg) / "pin.json"


def _sessions_file(cfg) -> Path:
    return state_dir(cfg) / "sessions.json"


def is_loopback(host: str | None) -> bool:
    """'127.0.0.1', '::1', '::ffff:127.0.0.1' or 'localhost'; never a host name that could resolve elsewhere."""
    h = (host or "").strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


# ------------------------------------------------------------------------------------ PIN
def valid_pin(pin: str) -> bool:
    lo, hi = PIN_DIGITS
    return isinstance(pin, str) and re.fullmatch(rf"[0-9]{{{lo},{hi}}}", pin) is not None


def pin_rule_text() -> str:
    return f"The PIN must be {PIN_DIGITS[0]} to {PIN_DIGITS[1]} digits."


def _scrypt(pin: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(pin.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)


def load_pin_record(cfg) -> dict | None:
    """{salt, hash, n, r, p}; None when no PIN is set.  There is no default PIN.

    The file is read with read_bytes() straight away, never after an exists() check: from Python 3.14
    Path.exists() answers False on any OSError, so a state folder that denies access would look like
    "no PIN" and reopen first-time setup.  Only a missing file (or a missing folder) means no PIN.
    A file another program holds for a moment (a scanner, a backup) is retried for READ_RETRY_S.  A PIN
    file that still cannot be read, or cannot be parsed, raises ValueError: it still counts as "a PIN is
    set" (fail closed), and no PIN matches it until it is fixed or reset with reset-pin."""
    f = _pin_file(cfg)
    try:
        raw = _read_retrying(f)
    except OSError as e:
        raise ValueError(f"the PIN file {f.name} cannot be read ({type(e).__name__})") from e
    if raw is None:
        return None
    try:
        # bytes: json detects UTF-8 (with or without a BOM), UTF-16 and UTF-32, so a file an editor or
        # PowerShell saved again still reads.  Infinity or 1e400 in a number ends in OverflowError at
        # int(), very deep nesting in RecursionError: a damaged file, not a 500.
        rec = json.loads(raw)
        if rec.get("algo") != "scrypt":
            raise ValueError("unknown algo")
        salt, digest = bytes.fromhex(rec["salt"]), bytes.fromhex(rec["hash"])
        n, r, p = int(rec["n"]), int(rec["r"]), int(rec["p"])
        if not (len(salt) >= 16 and len(digest) == 32 and 2 <= n and n & (n - 1) == 0
                and 1 <= r <= 32 and 1 <= p <= 4 and 128 * r * n * 2 <= SCRYPT_MAXMEM):
            raise ValueError("bad parameters")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as e:
        raise ValueError(f"the PIN file {f.name} is damaged ({type(e).__name__})") from e
    return {"salt": salt, "hash": digest, "n": n, "r": r, "p": p}


def pin_state(cfg) -> str:
    """"none", "set", or "damaged" (a PIN file that cannot be read or parsed: only reset-pin fixes it)."""
    try:
        return "set" if load_pin_record(cfg) is not None else "none"
    except ValueError:
        return "damaged"


def has_pin(cfg) -> bool:
    """A damaged or unreadable PIN file counts as a PIN that is set (fail closed)."""
    return pin_state(cfg) != "none"


def check_pin(cfg, pin: str) -> bool | None:
    """True or False; None when the PIN file cannot be read or checked right now (not a wrong PIN, so the
    callers neither count it as a failure nor let it in)."""
    if not valid_pin(pin):
        return False
    try:
        rec = load_pin_record(cfg)
    except ValueError as e:
        log.warning("%s; no PIN matches until it reads again or is reset with reset-pin", e)
        return None
    if rec is None:
        return False
    try:
        got = _scrypt(pin, rec["salt"], rec["n"], rec["r"], rec["p"])
    except (ValueError, MemoryError) as e:
        log.warning("the PIN file cannot be checked (%s)", type(e).__name__)
        return None
    return hmac.compare_digest(got, rec["hash"])


def write_pin(cfg, pin: str) -> None:
    """Salted scrypt hash, written to a temporary file and moved over pin.json.  OSError when it cannot be
    written; then the old PIN stays in force."""
    if not valid_pin(pin):
        raise ValueError(pin_rule_text())
    salt = secrets.token_bytes(16)
    rec = {"algo": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": salt.hex(),
           "hash": _scrypt(pin, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P).hex()}
    _write_bytes_durably(_pin_file(cfg), json.dumps(rec).encode("utf-8"))


# ------------------------------------------------------------------------------------ sessions
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stamp(f: Path):
    """None when the file is not there; OSError (not a stamp) when it cannot be looked at."""
    try:
        st = f.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))


def _read_retrying(f: Path) -> bytes | None:
    """The file's bytes, None when it is not there.  A file another program holds (a scanner, a backup) is
    retried for READ_RETRY_S; after that the OSError goes up: it is never taken for "not there"."""
    deadline = time.monotonic() + READ_RETRY_S
    while True:
        try:
            return f.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return None
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _load_sessions(f: Path) -> dict[str, float]:
    """{sha256 of the token: expiry}.  Read again whenever the file changes, so deleting it (reset-pin)
    ends every session at once.  A file that cannot be read raises OSError and nothing is cached, so the
    next request reads it again and no write starts from an empty list; a damaged one (not JSON) means no
    sessions (log in again), and the next login writes a good one."""
    stamp = _stamp(f)
    hit = _sessions_cache.get(str(f))
    if hit is not None and hit[0] == stamp:
        return hit[1]
    failed = _sessions_failed.get(str(f))
    if failed is not None and time.monotonic() - failed < FAILED_READ_HOLD_S:
        # it failed a moment ago: answer at once, so requests do not each wait READ_RETRY_S in a worker thread
        raise PermissionError(f"{f.name} could not be read a moment ago")
    data: dict[str, float] = {}
    try:
        raw = _read_retrying(f) if stamp is not None else None
    except OSError:
        _sessions_failed[str(f)] = time.monotonic()
        raise
    _sessions_failed.pop(str(f), None)
    if raw is not None:
        try:
            for s in json.loads(raw).get("sessions", []):
                h, exp = s.get("sha256"), float(s.get("expires"))
                if isinstance(h, str) and HEX64.fullmatch(h) and exp == exp:
                    data[h] = exp
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as e:
            log.warning("%s is damaged (%s): every device has to log in again", f.name, type(e).__name__)
            data = {}
    # the stamp from before the read: a file replaced in between differs from it, and is read again next time
    _sessions_cache[str(f)] = (stamp, data)
    return data


def _save_sessions(f: Path, data: dict[str, float]) -> None:
    now = time.time()
    keep = sorted(((h, e) for h, e in data.items() if e > now), key=lambda x: x[1])[-MAX_SESSIONS:]
    body = {"sessions": [{"sha256": h, "expires": e} for h, e in keep]}
    _write_bytes_durably(f, json.dumps(body).encode("utf-8"))
    try:
        _sessions_cache[str(f)] = (_stamp(f), dict(keep))
    except OSError:
        _sessions_cache.pop(str(f), None)        # written; the next request reads it from disk


def session_valid(cfg, token: str | None) -> bool:
    """OSError when sessions.json cannot be read (AuthGuard answers 503, nobody is logged out).  No session is
    valid while there is no PIN file at all (deleted by hand): logins belong to a PIN."""
    if not token or not TOKEN_RE.fullmatch(token):
        return False
    # no lock here: only writers take _sessions_lock, so a file held open never queues every request behind it
    exp = _load_sessions(_sessions_file(cfg)).get(_sha(token))
    return exp is not None and exp > time.time() and _stamp(_pin_file(cfg)) is not None


def new_session(cfg) -> str:
    """A new session token (the cookie's value); only its SHA-256 is stored.  SettingsBusy when the sessions
    file cannot be read right now (nothing is written), another OSError when it cannot be saved."""
    token = secrets.token_urlsafe(32)
    f = _sessions_file(cfg)
    with _sessions_lock:
        try:
            data = dict(_load_sessions(f))
        except OSError as e:
            raise SettingsBusy(f"{f.name} cannot be read right now") from e
        data[_sha(token)] = time.time() + SESSION_TTL_S
        _save_sessions(f, data)
    return token


def end_session(cfg, token: str) -> None:
    f = _sessions_file(cfg)
    with _sessions_lock:
        data = dict(_load_sessions(f))
        if data.pop(_sha(token), None) is not None:
            _save_sessions(f, data)


def end_other_sessions(cfg, keep: str | None) -> None:
    """Only `keep` stays.  Needs no read of the old file, so it works even while that cannot be read."""
    f = _sessions_file(cfg)
    with _sessions_lock:
        k = _sha(keep) if keep else None
        try:
            exp = _load_sessions(f).get(k) if k else None
        except OSError:
            exp = None
        _save_sessions(f, {k: exp or time.time() + SESSION_TTL_S} if k else {})


def end_all_sessions(cfg) -> None:
    """Deletes sessions.json, retried for READ_RETRY_S while another program holds it; OSError after that."""
    f = _sessions_file(cfg)
    with _sessions_lock:
        deadline = time.monotonic() + READ_RETRY_S
        while True:
            try:
                f.unlink()
                break
            except (FileNotFoundError, NotADirectoryError):
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        _sessions_cache.pop(str(f), None)


def cookie_name(scope) -> str:
    """sg_session_<port>: browsers send cookies to every port of a host, so two instances on one PC
    (8000 and 8001) would otherwise share one login."""
    server = scope.get("server") or ("", 0)
    return f"sg_session_{server[1] if len(server) > 1 and server[1] else 0}"


# ------------------------------------------------------------------------------------ failed PINs
class Throttle:
    """Failed PINs (docs/INTERFACES.md section 4).  Per client address: after FAILS_PER_ADDRESS failures that
    address waits ADDRESS_LOCK_S.  Every loopback address counts as one ("local"): all of 127.0.0.0/8 is this
    PC, so a local program gains nothing by switching between them.  All LAN addresses together: LAN_FAILS
    failures within LAN_WINDOW_S pause LAN logins for LAN_PAUSE_S.  LAN failures never lock out local logins.
    A check that is still running counts as a failure until it ends, so parallel requests cannot get past the
    limit.  In memory only."""

    MAX_ADDRESSES = 4096
    LOCAL = "local"

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        self._pending: dict[str, int] = {}
        self._locked: dict[str, float] = {}
        self._lan_fails: deque[float] = deque()
        self._lan_pending = 0
        self._lan_paused = 0.0

    def _prune(self, now: float) -> None:
        for a in [a for a, until in self._locked.items() if until <= now]:
            del self._locked[a]
        for a in list(self._fails):
            self._fails[a] = [t for t in self._fails[a] if now - t < FAIL_MEMORY_S]
            if not self._fails[a]:
                del self._fails[a]
        while self._lan_fails and now - self._lan_fails[0] >= LAN_WINDOW_S:
            self._lan_fails.popleft()
        while len(self._fails) > self.MAX_ADDRESSES:       # many addresses: the LAN cap still holds
            del self._fails[next(iter(self._fails))]

    def begin(self, addr: str, local: bool) -> float:
        """0 when this address may try a PIN now (the try is then counted until end()), else seconds to wait."""
        addr = self.LOCAL if local else addr
        with self._lock:
            now = self.clock()
            self._prune(now)
            if addr in self._locked:
                return max(1.0, self._locked[addr] - now)
            if not local and self._lan_paused > now:
                return max(1.0, self._lan_paused - now)
            # tries still being checked fill the remaining ones: not a lock yet, so "busy, try again shortly"
            if len(self._fails.get(addr, ())) + self._pending.get(addr, 0) >= FAILS_PER_ADDRESS:
                return Busy(BUSY_RETRY_S)
            if not local and len(self._lan_fails) + self._lan_pending >= LAN_FAILS:
                return Busy(BUSY_RETRY_S)
            self._pending[addr] = self._pending.get(addr, 0) + 1
            if not local:
                self._lan_pending += 1
            return 0.0

    def end(self, addr: str, local: bool, ok: bool | None) -> None:
        """ok: the PIN was right (the address's failures are forgotten) or wrong (one more); None: it could not
        be checked (the PIN file could not be read), which is neither."""
        addr = self.LOCAL if local else addr
        with self._lock:
            now = self.clock()
            left = self._pending.get(addr, 1) - 1
            if left > 0:
                self._pending[addr] = left
            else:
                self._pending.pop(addr, None)
            if not local:
                self._lan_pending = max(0, self._lan_pending - 1)
            if ok is None:
                return
            if ok:
                self._fails.pop(addr, None)
                return
            fails = self._fails.setdefault(addr, [])
            fails.append(now)
            if len(fails) >= FAILS_PER_ADDRESS:
                self._locked[addr] = now + ADDRESS_LOCK_S
                del self._fails[addr]
                log.warning("%d wrong PINs from %s: locked out for %d minutes", FAILS_PER_ADDRESS,
                            "a local client" if local else "a LAN client", ADDRESS_LOCK_S // 60)
            if not local:
                self._lan_fails.append(now)
                if len(self._lan_fails) >= LAN_FAILS:
                    self._lan_paused = now + LAN_PAUSE_S
                    self._lan_fails.clear()
                    log.warning("%d wrong PINs from the LAN within %d minutes: LAN logins paused for %d minutes",
                                LAN_FAILS, LAN_WINDOW_S // 60, LAN_PAUSE_S // 60)


class Busy(float):
    """Throttle.begin's wait when the remaining tries are all still being checked (not a lock)."""


def _locked_error(wait: float) -> HTTPException:
    """429: "busy" while other tries are still being checked, "locked" for a lock or a LAN pause."""
    retry = {"Retry-After": str(int(wait + 0.999))}
    if isinstance(wait, Busy):
        return _err(429, "busy", "Other PIN tries are being checked; try again in a few seconds.", headers=retry)
    when = "in less than a minute" if wait < 60 else \
        f"in about {round(wait / 60)} minute{'s' if round(wait / 60) > 1 else ''}"
    return _err(429, "locked", f"Too many wrong PINs. Try again {when}.", headers=retry)


# ------------------------------------------------------------------------------------ API keys
def _key_list(settings: Mapping[str, Any]) -> list[dict]:
    auth = settings.get("auth")
    keys = auth.get("api_keys") if isinstance(auth, Mapping) else None
    return [k for k in keys if isinstance(k, Mapping)] if isinstance(keys, list) else []


_keys_lock = threading.Lock()
_keys_cache: dict[str, tuple[Any, list[dict]]] = {}     # local.yaml -> (its stamp, auth.api_keys)


def api_keys(cfg) -> list[dict]:
    """auth.api_keys of local.yaml only: keys are made and revoked in the dashboard, which writes local.yaml
    (docs/INTERFACES.md section 4).  Keys in the base config are not used (warn_unused_base_keys says so at
    start): merged in, local.yaml's list would replace them whole as soon as the first dashboard key was made.
    Read again whenever local.yaml changes on disk, so a revoked key fails at its very next request, while
    requests with made-up keys do not parse YAML each."""
    lp = local_path(cfg)
    if lp is None:
        return []
    stamp = _stamp(lp)
    with _keys_lock:
        hit = _keys_cache.get(str(lp))
        if hit is not None and hit[0] == stamp:
            return hit[1]
    keys = _key_list(read_local(cfg))
    with _keys_lock:
        _keys_cache[str(lp)] = (stamp, keys)     # read after the stamp: a change in between is read next time
    return keys


def warn_unused_base_keys(cfg) -> bool:
    """True, with a warning in the log, when the base config has anything under auth.api_keys but null or an
    empty list, mapping or string (a list of any items, a mapping, a string, even false or 0): it is never
    used.  On a config with a login, keys are made in the dashboard and kept in local.yaml; a config without
    one (no local_file) checks no keys at all, and the warning says that instead.  SayGuard starts all the
    same."""
    try:
        section = read_base(cfg).get("auth")
    except Exception:            # a base file gone or damaged is reported where the config is read
        return False
    written = section.get("api_keys") if isinstance(section, Mapping) else None
    if written is None or (isinstance(written, (list, Mapping, str)) and not written):
        return False
    if isinstance(written, list):
        what = (f"lists {len(written)} API key{'s' if len(written) > 1 else ''} under auth.api_keys, which "
                f"{'are' if len(written) > 1 else 'is'} not used")
    else:
        what = "has auth.api_keys, which is not used"
    why = ("API keys are made in the dashboard (PIN & access) and kept in local.yaml" if saves_settings(cfg) else
           "this configuration has no login (no local_file), so it checks no API keys")
    log.warning("%s %s: %s.", Path(str(cfg.get("_path") or "the config")).name, what, why)
    return True


def key_scope(cfg, key: str) -> str | None:
    """"read" or "write" for a key in auth.api_keys (api_keys(cfg): a revoked key fails at once), else None."""
    m = KEY_RE.fullmatch(key or "")
    if m is None:
        return None
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    for k in api_keys(cfg):
        # a hand-edited hash that is not 64 hex digits never matches (compare_digest raises on non-ASCII)
        if k.get("id") == m.group(1) and isinstance(k.get("sha256"), str) and HEX64.fullmatch(k["sha256"]) and \
                hmac.compare_digest(k["sha256"], digest) and k.get("scope") in ("read", "write"):
            return k["scope"]
    return None


def public_key(k: Mapping[str, Any]) -> dict:
    return {"id": k.get("id"), "name": k.get("name", ""), "scope": k.get("scope"), "created": k.get("created")}


def _auth_section(d: dict) -> dict:
    if not isinstance(d.get("auth"), dict):
        d["auth"] = {}
    if not isinstance(d["auth"].get("api_keys"), list):
        d["auth"]["api_keys"] = []
    return d["auth"]


# ------------------------------------------------------------------------------------ who is asking
@dataclass(frozen=True)
class Who:
    local: bool
    addr: str
    session: str | None = field(default=None, repr=False)    # the session token, when the cookie holds a valid one
    key: str | None = None          # the API key's scope, when X-SayGuard-Key holds a valid key
    bad_key: bool = False           # an X-SayGuard-Key header that matches no key
    key_value: str | None = field(default=None, repr=False)    # that key, to ask again (access_check)


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def identify(cfg, scope) -> Who:
    """Blocks (reads the sessions file and local.yaml): call it from a worker thread."""
    client = scope.get("client")
    addr = str(client[0]) if client else ""
    h = _headers(scope)
    local = is_loopback(addr)
    session = None
    token = cookie_parser(h.get("cookie", "")).get(cookie_name(scope)) if "cookie" in h else None
    if token and session_valid(cfg, token):
        session = token
    key = bad_key = key_value = None
    sent = [v for k, v in scope.get("headers", []) if k.decode("latin-1").lower() == KEY_HEADER]
    if len(sent) > 1:
        # more than one key: a router reading the header itself (Starlette takes the first) could see a key
        # nobody checked, so none of them counts
        bad_key = True
    elif sent:
        key_value = sent[0].decode("latin-1").strip()
        key = key_scope(cfg, key_value)
        bad_key = key is None
    return Who(local=local, addr=addr, session=session, key=key, bad_key=bool(bad_key),
               key_value=key_value if key else None)


def who(request: Request) -> Who:
    w = request.scope.get("state", {}).get("sayguard_who")
    if w is None:          # only when AuthGuard is not installed (a bare router in a test)
        raise RuntimeError("AuthGuard is not installed")
    return w


def access_check(request) -> Callable[[], bool]:
    """For a response that stays open (an MJPEG stream): a blocking check of whether this request would still
    be let in, which the stream calls every STREAM_RECHECK_S.  Logging out, a PIN change (other sessions end)
    or a revoked key then ends a stream that is already open.  Local requests (reads are open to them) and a
    config without login always may.  A file that cannot be read for a moment does not end the stream."""
    w = request.scope.get("state", {}).get("sayguard_who")
    app = request.app
    if w is None or w.local:
        return lambda: True

    def still() -> bool:
        rt = current(app)
        if rt is None or not saves_settings(rt.cfg):
            return False
        try:
            if w.session and session_valid(rt.cfg, w.session):
                return True
            return bool(w.key_value) and key_scope(rt.cfg, w.key_value) == "write"
        except (OSError, ValueError, RecursionError, yaml.YAMLError):
            return True
    return still


def _deny(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)


LOGIN_REQUIRED = "Log in with the PIN first."


def decide(method: str, path: str, w: Who) -> JSONResponse | None:
    """None when the request may go on, else the refusal (a config that saves settings)."""
    if w.bad_key:
        return _deny(401, "bad_key", "This API key is not valid (it may have been revoked).")
    if (method, path.rstrip("/") or "/") in SELF_CHECKING:
        return None
    if path.startswith("/api/auth/") or DOC_PATHS.fullmatch(path):
        if w.session:
            return None
        if w.key:
            return _deny(403, "session_required", "API keys cannot do this; log in to the dashboard instead.")
        return _deny(401, "login_required", LOGIN_REQUIRED)
    if method in WRITES:
        if w.session or w.key == "write":
            return None
        if w.key == "read":
            return _deny(403, "key_scope", "This API key may only read.")
        return _deny(401, "login_required", LOGIN_REQUIRED)
    if w.local or w.session or w.key == "write":
        return None
    if w.key == "read" and method == "GET" and READ_KEY_PATHS.fullmatch(path):
        return None
    if w.key == "read":
        return _deny(403, "key_scope", "A read key covers only /api/state, /api/config, /api/events, "
                                       "/api/cameras and /api/rules.")
    return _deny(401, "login_required", LOGIN_REQUIRED)


def _open_path(path: str) -> bool:
    return path == "/" or path.startswith("/static/") or path == "/favicon.ico"


class AuthGuard:
    """Plain ASGI middleware: who may read and write (see the module docstring).  Sits behind LocalGuard
    and in front of the camera write gate.  Puts a Who on scope["state"]["sayguard_who"] for the handlers."""

    def __init__(self, app, fastapi_app):
        self.app = app
        self.fastapi_app = fastapi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            return await self._websocket(scope, receive, send)
        if scope["type"] != "http":          # lifespan
            return await self.app(scope, receive, send)
        method, path = scope.get("method", "GET").upper(), scope.get("path", "")
        if _open_path(path) and method not in WRITES:
            return await self.app(scope, receive, send)
        if method in WRITES and (method, path.rstrip("/") or "/") in SELF_CHECKING:
            # login, logout and setup are open to anyone who can reach the server: a small body only, so nobody
            # makes it read megabytes into memory before checking anything
            h = _headers(scope)
            try:
                length = int(h.get("content-length", "0") or 0)
            except ValueError:
                length = MAX_OPEN_BODY + 1
            if "transfer-encoding" in h or length > MAX_OPEN_BODY:
                return await _deny(413, "too_large", "The request body is too large.")(scope, receive, send)
        rt = current(self.fastapi_app)
        if rt is None:
            return await _deny(503, "starting", "SayGuard is starting.")(scope, receive, send)
        cfg = rt.cfg
        if not saves_settings(cfg):
            client = scope.get("client")
            local = is_loopback(str(client[0]) if client else "")
            if not local:      # serve never binds the LAN for such a config (bind_host); refuse anyway
                return await _deny(403, "lan_off", "This configuration has no login, so it only answers "
                                                   "on the SayGuard PC itself.")(scope, receive, send)
            scope.setdefault("state", {})["sayguard_who"] = Who(local=True, addr=str(client[0]))
            return await self.app(scope, receive, send)
        try:
            w = await run_in_threadpool(identify, cfg, scope)
        except (OSError, ValueError, RecursionError, yaml.YAMLError) as e:
            # sessions.json or local.yaml held open (SettingsBusy), or local.yaml damaged past what config sets
            # aside: nobody is logged out for it.  A local read needs no identity, so it goes on (the guard's
            # dashboard keeps polling /api/state, which carries the alarms); anything that needs to know who is
            # asking is to be tried again.
            log.warning("cannot tell who is asking: %s", type(e).__name__)
            client = scope.get("client")
            if (method not in WRITES and is_loopback(str(client[0]) if client else "")
                    and not path.startswith("/api/auth/") and not DOC_PATHS.fullmatch(path)):
                scope.setdefault("state", {})["sayguard_who"] = Who(local=True, addr=str(client[0]))
                return await self.app(scope, receive, send)
            return await JSONResponse({"detail": {"code": "settings_busy", "message":
                                       "The saved settings cannot be read right now; try again in a moment."}},
                                      status_code=503, headers={"Retry-After": "2"})(scope, receive, send)
        refused = decide(method, path, w)
        if refused is not None:
            return await refused(scope, receive, send)
        scope.setdefault("state", {})["sayguard_who"] = w
        await self.app(scope, receive, send)

    async def _websocket(self, scope, receive, send):
        """No package has a WebSocket yet.  Until one does (and decides more):
          - the Host must be one LocalGuard accepts, and an Origin must be that same host: browsers apply no
            same-origin rule to WebSockets, and LocalGuard checks http requests only;
          - then it is like a read: open to local peers, and from the LAN only with a session, on a config
            that has a login.
        Others are closed with 1008 (policy violation) before the endpoint sees them."""
        client = scope.get("client")
        rt = current(self.fastapi_app)
        h = _headers(scope)
        named = ((rt.cfg.get("server") or {}).get("allowed_hosts") or []) if rt is not None else []
        extra = {x.strip().lower() for x in named if x}
        host = h.get("host", "")
        same_site = (host_allowed(host, extra)
                     and write_allowed("POST", host, h.get("origin"), h.get("sec-fetch-site")))
        allowed = same_site and is_loopback(str(client[0]) if client else "")
        if same_site and not allowed and rt is not None and saves_settings(rt.cfg):
            try:
                w = await run_in_threadpool(identify, rt.cfg, scope)
                allowed = bool(w.session) and not w.bad_key
            except (OSError, ValueError, RecursionError, yaml.YAMLError):
                allowed = False
        if allowed:
            return await self.app(scope, receive, send)
        await receive()                       # websocket.connect
        await send({"type": "websocket.close", "code": 1008})


# ------------------------------------------------------------------------------------ endpoints
router = APIRouter(prefix="/api/auth")


class PinIn(BaseModel):
    pin: str = Field(max_length=64)


class PinSetupIn(BaseModel):
    pin: str = Field(max_length=64)
    old_pin: str = Field("", max_length=64)


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    scope: Literal["read", "write"] = "read"


class LanIn(BaseModel):
    enabled: bool


def _cfg(request: Request) -> dict:
    cfg = current(request.app).cfg
    if not saves_settings(cfg):
        raise SettingsOff()
    return cfg


def _with_cookie(body: dict, request: Request, token: str) -> JSONResponse:
    resp = JSONResponse(body)
    resp.set_cookie(cookie_name(request.scope), token, max_age=SESSION_TTL_S, path="/", httponly=True,
                    samesite="strict")
    return resp


def lan_wish(cfg) -> bool:
    lan = effective(cfg).get("lan")
    return isinstance(lan, Mapping) and lan.get("enabled") is True


def _settings_or_503(fn: Callable[[], Any]) -> Any:
    """fn() reads the settings; a base config gone or damaged while running (or local.yaml held) is a 503 to
    try again, not a 500."""
    try:
        return fn()
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as e:
        log.warning("the settings cannot be read: %s", type(e).__name__)
        raise _err(503, "settings_busy", "The saved settings cannot be read right now; try again in a moment.",
                   headers={"Retry-After": "2"}) from None


def lan_active(app) -> bool:
    """SayGuard is bound to a non-loopback address right now (serve puts the address on app.state)."""
    host = getattr(app.state, "bind_host", None)
    if host is None:
        host = getattr(getattr(getattr(app.state, "server", None), "config", None), "host", None)
    return bool(host) and not is_loopback(host)


@router.get("/status")
def auth_status(request: Request) -> dict:
    cfg = _cfg(request)
    w = who(request)
    return {"auth_required": True, "has_pin": has_pin(cfg), "logged_in": w.session is not None,
            "local": w.local, "pin_digits": list(PIN_DIGITS),
            "lan": {"enabled": _settings_or_503(lambda: lan_wish(cfg)), "active": lan_active(request.app)}}


def _counted_check(request: Request, w: Who, cfg, pin: str) -> bool | None:
    """check_pin under the failed-PIN limits; 429 while this address (or the LAN) is locked out.  None (the PIN
    file could not be read) is not counted."""
    throttle: Throttle = request.app.state.auth_throttle
    wait = throttle.begin(w.addr, w.local)
    if wait:
        raise _locked_error(wait)
    ok = False
    try:
        ok = check_pin(cfg, pin)
    finally:
        throttle.end(w.addr, w.local, ok)
    return ok


def _session_or_503(cfg) -> str:
    try:
        return new_session(cfg)
    except SettingsBusy:
        raise _err(503, "settings_busy", "The logins file cannot be read right now; try again in a moment.",
                   headers={"Retry-After": "2"}) from None
    except OSError as e:
        log.warning("could not save the session: %s", type(e).__name__)
        raise _err(503, "state_unwritable", "The login could not be saved (the state folder cannot be "
                                            "written); try again in a moment.") from None


PIN_DAMAGED = ("The PIN file cannot be read.  If another program (a virus scanner, a backup) holds it, try again "
               "in a moment; if it stays like this, reset the PIN at the SayGuard PC, from an administrator prompt: "
               "`python -m sayguard reset-pin --config <config> --work <data folder>`.")


def _pin_must_be_usable(cfg) -> None:
    state = pin_state(cfg)
    if state == "none":
        raise _err(409, "no_pin", "No PIN is set yet: set one in the setup wizard at the SayGuard PC.")
    if state == "damaged":       # no PIN can match it: not a wrong PIN, and not counted as one
        raise _err(503, "pin_damaged", PIN_DAMAGED)


@router.post("/login")
def login(body: PinIn, request: Request) -> JSONResponse:
    cfg = _cfg(request)
    w = who(request)
    _pin_must_be_usable(cfg)
    throttle: Throttle = request.app.state.auth_throttle
    wait = throttle.begin(w.addr, w.local)
    if wait:
        raise _locked_error(wait)
    ok, token = False, None
    try:
        # under the PIN lock: a PIN change cannot slip in between checking the old PIN and saving the session
        # (the change ends every other session, so a login that raced it must not survive it)
        with _pin_lock:
            ok = check_pin(cfg, body.pin.strip())
            if ok:
                token = _session_or_503(cfg)
    finally:
        throttle.end(w.addr, w.local, ok)
    if ok is None:                   # the PIN file became unreadable after the check above: not a wrong PIN
        raise _err(503, "pin_damaged", PIN_DAMAGED)
    if not ok:
        raise _err(403, "wrong_pin", "Wrong PIN.")
    if w.session:                    # logged in again from the same browser: its old session ends
        try:
            end_session(cfg, w.session)
        except OSError:
            log.warning("the browser's previous session could not be ended; it expires by itself")
    return _with_cookie({"ok": True}, request, token)


@router.post("/logout")
def logout(request: Request) -> JSONResponse:
    cfg = _cfg(request)
    w = who(request)
    body, status = {"ok": True}, 200
    if w.session:
        try:
            end_session(cfg, w.session)
        except OSError:
            # the browser forgets the cookie all the same (below), and is told the session itself is not ended
            body, status = {"detail": {"code": "state_unwritable", "message":
                            "This browser is logged out, but its session could not be ended on the SayGuard PC "
                            "(the state folder cannot be written): a copy of the cookie still works until it "
                            "expires or the PIN is changed."}}, 503
    resp = JSONResponse(body, status_code=status)
    resp.delete_cookie(cookie_name(request.scope), path="/", httponly=True, samesite="strict")
    return resp


@router.post("/setup")
def setup(body: PinSetupIn, request: Request) -> JSONResponse:
    cfg = _cfg(request)
    w = who(request)
    pin = body.pin.strip()
    with _pin_lock:
        state = pin_state(cfg)
        if state == "none":
            if not w.local:
                raise _err(403, "local_only", "The first PIN can only be set at the SayGuard PC itself.")
            if not valid_pin(pin):
                raise _err(400, "bad_pin", pin_rule_text())
            # sessions left from an earlier PIN (its file deleted by hand) end before the first PIN is set
            try:
                end_all_sessions(cfg)
            except OSError:
                raise _err(503, "state_unwritable", "Old logins could not be ended (the state folder cannot "
                                                    "be written); the PIN was not set.") from None
            _write_pin_or_503(cfg, pin)
            try:
                token = new_session(cfg)
            except SettingsBusy:
                log.warning("the first PIN was set, but the sessions file could not be read")
                raise _err(503, "settings_busy", "The PIN was set, but this browser could not be logged in (the "
                                                 "logins file cannot be read right now); log in with the new PIN.",
                           headers={"Retry-After": "2"}) from None
            except OSError:
                log.warning("the first PIN was set, but the session could not be saved")
                raise _err(503, "state_unwritable", "The PIN was set, but this browser could not be logged in (the "
                                                    "state folder cannot be written); log in with the new PIN.") from None
            return _with_cookie({"ok": True}, request, token)
        if w.session is None:
            raise _err(401, "login_required", LOGIN_REQUIRED)
        if state == "damaged":
            raise _err(503, "pin_damaged", PIN_DAMAGED)
        old_ok = _counted_check(request, w, cfg, body.old_pin.strip())
        if old_ok is None:
            raise _err(503, "pin_damaged", PIN_DAMAGED)
        if not old_ok:
            raise _err(403, "wrong_pin", "The current PIN is wrong: it is needed to change the PIN.")
        if not valid_pin(pin):
            raise _err(400, "bad_pin", pin_rule_text())
        # the other sessions end first, the new PIN is written last: if a step fails, the old PIN is still the
        # PIN (try again with it), and a device that was logged out stays logged out
        try:
            end_other_sessions(cfg, keep=w.session)
        except OSError:
            log.warning("the other sessions could not be ended; the PIN was not changed")
            raise _err(503, "state_unwritable", "Other devices could not be logged out (the state folder cannot "
                                                "be written), so the PIN was not changed; try again with the "
                                                "current PIN.") from None
        _write_pin_or_503(cfg, pin)
        return JSONResponse({"ok": True})


def _write_pin_or_503(cfg, pin: str) -> None:
    try:
        write_pin(cfg, pin)
    except OSError as e:
        log.warning("could not write the PIN file: %s", type(e).__name__)
        raise _err(503, "state_unwritable", "The PIN file cannot be written (another program has it open, or "
                                            "there is no write right); the PIN did not change.") from None


def _save_settings(cfg, fn: Callable[[dict], Any]) -> None:
    """update_local(cfg, fn); a write that fails (a full disk, no write right) is a 503 state_unwritable instead of
    a 500.  SettingsBusy (local.yaml held open) keeps create_app's own 503 settings_busy, and so does a local.yaml
    that cannot be parsed and is not set aside (very deep nesting: RecursionError), since nothing is written."""
    try:
        update_local(cfg, fn)
    except SettingsBusy:
        raise
    except (ValueError, RecursionError, yaml.YAMLError) as e:
        log.warning("local.yaml cannot be read: %s", type(e).__name__)
        raise _err(503, "settings_busy", "The saved settings cannot be read right now; nothing was changed.",
                   headers={"Retry-After": "2"}) from None
    except OSError as e:
        log.warning("local.yaml could not be written: %s", type(e).__name__)
        raise _err(503, "state_unwritable", "The settings could not be saved (the state folder cannot be "
                                            "written); nothing was changed.") from None


@router.get("/keys")
def list_keys(request: Request) -> list[dict]:
    cfg = _cfg(request)
    return [public_key(k) for k in _settings_or_503(lambda: api_keys(cfg))]


@router.post("/keys", status_code=201)
def create_key(body: KeyIn, request: Request) -> dict:
    cfg = _cfg(request)
    name = body.name.strip()
    # no control or format characters, line or paragraph separators: reset-pin prints the names
    if not name or any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in name):
        raise _err(400, "bad_name", "Give the key a name (letters and digits, no line breaks).")
    secret = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    made: dict = {}

    def add(d: dict) -> None:
        keys = _auth_section(d)["api_keys"]
        if len(keys) >= MAX_KEYS:
            raise _err(409, "too_many_keys", f"There are already {MAX_KEYS} keys; revoke one first.")
        taken = {k.get("id") for k in keys if isinstance(k, dict)}
        kid = secrets.token_hex(4)
        while kid in taken:
            kid = secrets.token_hex(4)
        key = f"sgk_{kid}_{secret}"
        entry = {"id": kid, "name": name, "scope": body.scope,
                 "sha256": hashlib.sha256(key.encode("ascii")).hexdigest(), "created": int(time.time())}
        keys.append(entry)
        made.update(public_key(entry), key=key)

    _save_settings(cfg, add)
    return made


@router.delete("/keys/{key_id}")
def revoke_key(key_id: str, request: Request) -> dict:
    cfg = _cfg(request)

    def drop(d: dict) -> None:
        keys = _auth_section(d)["api_keys"]
        keep = [k for k in keys if not (isinstance(k, dict) and k.get("id") == key_id)]
        if len(keep) == len(keys):
            raise _err(404, "unknown_key", "There is no such key.")
        d["auth"]["api_keys"] = keep

    _save_settings(cfg, drop)
    return {"ok": True}


@router.post("/lan")
def set_lan(body: LanIn, request: Request) -> JSONResponse:
    cfg = _cfg(request)
    if body.enabled:                # turning it off is always allowed: it is the safe direction
        _pin_must_be_usable(cfg)    # 409 no_pin, 503 pin_damaged: bind_host would not open the LAN either

    def put(d: dict) -> None:
        if not isinstance(d.get("lan"), dict):
            d["lan"] = {}
        d["lan"]["enabled"] = body.enabled

    _save_settings(cfg, put)
    app = request.app
    required = body.enabled != lan_active(app)
    restarting = required and os.environ.get("SAYGUARD_SERVICE") == "1" and getattr(app.state, "server", None) is not None
    log.info("lan.enabled set to %s; %s", body.enabled,
             "restarting" if restarting else "takes effect at the next start" if required else "already so")
    return JSONResponse({"enabled": body.enabled, "restart_required": required, "restarting": restarting},
                        background=BackgroundTask(request_restart, app) if restarting else None)


def install(app, cfg: Mapping[str, Any] | None = None) -> None:
    """The middleware and the /api/auth router.  create_app calls it after cameras.install (so the write gate
    sits inside this guard) and before adding LocalGuard (so LocalGuard stays in front).  cfg: the config
    SayGuard starts with, checked for API keys in the base config (not used, so a warning)."""
    if cfg is not None:
        warn_unused_base_keys(cfg)
    app.state.auth_throttle = Throttle()
    app.add_middleware(AuthGuard, fastapi_app=app)
    app.include_router(router)


# ------------------------------------------------------------------------------------ /api/state "network"
_net_lock = threading.Lock()
_net = {"public": False, "checked": -1e9, "running": False}
NET_CHECK_S = 60.0


def _check_public_network() -> None:
    public = False
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                              "(Get-NetConnectionProfile).NetworkCategory -join ','"],
                             capture_output=True, text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        public = "Public" in [s.strip() for s in out.stdout.split(",")]
    except (OSError, subprocess.SubprocessError) as e:
        log.info("could not read the network profile: %s", type(e).__name__)
    with _net_lock:
        _net.update(public=public, checked=time.monotonic(), running=False)


def public_network() -> bool:
    """Windows: a connected network profile is Public, so the installer's firewall rule (Private, Domain)
    does not apply.  Checked in the background at most once a minute; the last answer is returned at once."""
    if sys.platform != "win32":
        return False
    with _net_lock:
        if not _net["running"] and time.monotonic() - _net["checked"] > NET_CHECK_S:
            _net["running"] = True
            threading.Thread(target=_check_public_network, name="sayguard-netprofile", daemon=True).start()
        return bool(_net["public"])


def network_state(app) -> dict:
    """/api/state's "network" (docs/INTERFACES.md section 7)."""
    lan = lan_active(app)
    return {"lan": lan, "public_network": lan and public_network()}


# ------------------------------------------------------------------------------------ serve: which address
class HostRefused(ValueError):
    """serve must not bind this address; the message says why.  __main__ prints it and exits with 2."""


def _pin_usable(cfg) -> bool:
    return pin_state(cfg) == "set"


def bind_host(requested: str, cfg) -> str:
    """The address serve binds (docs/INTERFACES.md section 5):
      auto         0.0.0.0 when lan.enabled is true and a PIN is set, else 127.0.0.1 (never exits, so the
                   service does not restart in a loop)
      a loopback   as asked
      anything else   as asked when a PIN is set; HostRefused without one, and always on a config without
                   local_file (no login)."""
    req = (requested or "").strip() or "0.0.0.0"     # an empty host binds every address: say so
    if req.lower() == "auto":
        if not saves_settings(cfg):
            return "127.0.0.1"
        try:
            want = lan_wish(cfg)
        except Exception as e:       # local.yaml held open, the base file gone: stay local
            log.warning("lan.enabled cannot be read (%s): binding 127.0.0.1", type(e).__name__)
            return "127.0.0.1"
        if want and not _pin_usable(cfg):
            log.warning("lan.enabled is true but %s: binding 127.0.0.1 only",
                        "the PIN file cannot be read (reset it with reset-pin)" if pin_state(cfg) == "damaged"
                        else "no PIN is set")
            return "127.0.0.1"
        return "0.0.0.0" if want else "127.0.0.1"
    if is_loopback(req):
        return req
    if not saves_settings(cfg):
        raise HostRefused(f"refusing to listen on {req or 'every address'}: this configuration has no login "
                          "(no local_file), so it may only listen on 127.0.0.1.")
    state = pin_state(cfg)
    if state == "damaged":
        raise HostRefused(f"refusing to listen on {req or 'every address'}: the PIN file cannot be read, so "
                          "nobody could log in.  Reset the PIN with `python -m sayguard reset-pin`, then start again.")
    if state != "set":
        raise HostRefused(f"refusing to listen on {req or 'every address'}: no PIN is set yet, so anyone on the "
                          "LAN could change the safety rules.  Start with --host 127.0.0.1, set the PIN in the "
                          "dashboard's setup wizard, then start again.")
    return req


# ------------------------------------------------------------------------------------ reset-pin
PRODUCT_CONFIG = Path("SayGuard") / "configs" / "product.yaml"
SERVICE = "sayguard"


def _is_installed_product(config: str) -> bool:
    pf = os.environ.get("ProgramFiles")
    if sys.platform != "win32" or not pf:
        return False
    try:
        return Path(config).resolve() == (Path(pf) / PRODUCT_CONFIG).resolve()
    except OSError:
        return False


class ServiceControl:
    """The Windows service, through sc.exe.  Its words are translated on a localized Windows ("FAILED" is
    "無法"), so only its exit code (the Windows error number) and the STATE number are read."""

    # sc.exe's exit codes (Windows error numbers) for a stop, DISABLED for a start, and three of our own: two from
    # _sc, one that stop() holds until sc answers
    ACCESS_DENIED = 5          # ERROR_ACCESS_DENIED: not an administrator prompt
    DEPENDENTS_RUNNING = 1051   # ERROR_DEPENDENT_SERVICES_RUNNING: other running services depend on it
    CANNOT_STOP = 1052          # ERROR_INVALID_SERVICE_CONTROL: the service takes no stop request
    NO_ANSWER = 1053            # ERROR_SERVICE_REQUEST_TIMEOUT: sent, the service did not answer in time
    NOT_INSTALLED = 1060        # ERROR_SERVICE_DOES_NOT_EXIST
    BUSY = 1061                 # ERROR_SERVICE_CANNOT_ACCEPT_CTRL: it is starting or stopping just now
    NOT_STARTED = 1062          # ERROR_SERVICE_NOT_ACTIVE: it is not running
    DISABLED = 1058             # ERROR_SERVICE_DISABLED (for a start)
    SC_CANNOT_RUN = -1          # sc.exe could not be run at all
    SC_HUNG = -2                # sc.exe gave no answer in time (SC_WAIT_S) and was killed
    SC_INTERRUPTED = -3         # stop()'s code until sc answers: a stop interrupted then may have been sent
    # how long sc.exe may take.  A stop gets longer: the service manager gives the service 30 s to take a stop
    # before it answers 1053, so sc.exe needs more than that to report it.
    SC_WAIT_S = {"stop": 60}
    SC_WAIT_DEFAULT_S = 30
    # the stop was never sent: the service is as it was (or as whoever else is starting or stopping it leaves it)
    NOT_SENT = frozenset({ACCESS_DENIED, DEPENDENTS_RUNNING, CANNOT_STOP, NOT_INSTALLED, BUSY, SC_CANNOT_RUN})
    # a start that cannot happen: start() does not wait for it
    START_FAILED = frozenset({ACCESS_DENIED, DISABLED, NOT_INSTALLED, SC_CANNOT_RUN})
    code = 0                    # set by stop(): sc's exit code (0 when sc took the stop)
    start_code = 0              # set by start(): sc's exit code for the start
    last_state: int | None = None   # the state the last query read; None when it read none (sc.exe failed, or
                                    # the service is not installed)
    state_before_start: int | None = None   # set by start(): the reading just before it sent the start

    def _sc(self, *args: str) -> tuple[int, str]:
        """(exit code, output); (SC_CANNOT_RUN, "") when sc.exe cannot be run, (SC_HUNG, "") when it does not
        answer in time (60 s for a stop, 30 s otherwise; it is killed then, and what it was sending may still
        arrive)."""
        wait_s = self.SC_WAIT_S.get(args[0] if args else "", self.SC_WAIT_DEFAULT_S)
        try:
            out = subprocess.run(["sc.exe", *args], capture_output=True, text=True, errors="replace",
                                 timeout=wait_s, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            log.warning("sc.exe %s gave no answer in %s s", args[0] if args else "", wait_s)
            return self.SC_HUNG, ""
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("sc.exe %s failed: %s", args[0] if args else "", type(e).__name__)
            return self.SC_CANNOT_RUN, ""
        return out.returncode, out.stdout or ""

    def _state(self) -> int | None:
        """sc's numeric state: 1 stopped, 2 start pending, 3 stop pending, 4 running; None if not installed or
        sc.exe failed.  Kept in last_state."""
        m = re.search(r"STATE\s*:\s*(\d+)", self._sc("query", SERVICE)[1])
        self.last_state = int(m.group(1)) if m else None
        return self.last_state

    def running(self) -> bool:
        return self._state() in (2, 3, 4)

    def stop(self, wait_s: float = 120.0) -> bool:
        """True once the service is stopped, with code set to sc's exit code.  A stop sc did not take gives False
        without waiting for the service; code in NOT_SENT means it was never sent, so the service is as it was,
        or as whoever else is starting or stopping it leaves it.  1061 also reads the state once more (one more sc
        query, into last_state), only to say what is going on.  Other codes may still stop it later: 1053 (the
        service did not answer in time), SC_HUNG, any code not listed, and 0 when the service had not stopped
        when the wait ran out (last_state is then the wait's last reading; None: that query got no state).
        1062 (it was not running) gives True.  code is SC_INTERRUPTED until sc answers, so a stop interrupted
        before that counts as one that may take effect, and that sc did not confirm."""
        self.code = self.SC_INTERRUPTED
        code, _ = self._sc("stop", SERVICE)
        self.code = code
        if code == self.BUSY:
            self._state()
        if code != 0:
            return code == self.NOT_STARTED
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if self._state() == 1:
                return True
            time.sleep(1.0)
        return False

    def start(self, wait_s: float = 120.0) -> bool:
        """Start it again; True once it is starting or running.  A service still stopping (3) is waited for
        first: starting it then would fail, and it would stay stopped.  That wait and the one for the start share
        wait_s, but a start sc took is always looked at once more.  A start sc refuses at once (start_code in
        START_FAILED) is not waited for: it gives what the reading just before said (True when that was starting
        or running).  That reading is kept in state_before_start.  On False, last_state is the last reading
        (None: that query got no state)."""
        deadline = time.monotonic() + wait_s
        while self._state() == 3 and time.monotonic() < deadline:
            time.sleep(1.0)
        self.state_before_start = self.last_state
        self.start_code, _ = self._sc("start", SERVICE)
        if self.start_code in self.START_FAILED:
            return self.last_state in (2, 4)
        while True:
            if self._state() in (2, 4):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(1.0)


def take_serve_lock(state: Path, what: str = "sayguard reset-pin"):
    """The file lock of sayguard/chiplock.py on <state>/serve.lock (docs/INTERFACES.md section 2, Start-up),
    taken directly: SAYGUARD_CHIP_HELD does not skip it, and a lock file that cannot be opened refuses
    (OSError).  serve holds it for its whole run and reset-pin while it writes.  The open file while held
    (pass it to release_serve_lock; the operating system drops the lock when the process ends), None when
    another process holds it."""
    from . import chiplock
    f = chiplock._open_file(state / "serve.lock")
    for _ in range(5):              # chiplock.holder() takes the lock for an instant to look at it
        if chiplock._try_lock(f):
            break
        time.sleep(0.02)
    else:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(json.dumps({"who": chiplock.who_am_i(), "what": what, "pid": os.getpid(),
                        "since": time.time()}).encode("utf-8"))
    f.flush()
    return f


def release_serve_lock(f) -> None:
    from . import chiplock
    try:
        chiplock._unlock(f)
    finally:
        f.close()


def _lan_off(d: dict) -> None:
    if not isinstance(d.get("lan"), dict):
        d["lan"] = {}
    d["lan"]["enabled"] = False


def _ask_new_pin(ask: Callable[[str], str], out: Callable[[str], None]) -> str | None:
    for _ in range(3):
        try:
            pin = ask(f"New PIN ({PIN_DIGITS[0]}-{PIN_DIGITS[1]} digits; leave empty to give up): ").strip()
            if not pin:
                return None
            again = ask("The new PIN again: ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if not valid_pin(pin):
            out(pin_rule_text())
        elif pin != again:
            out("The two PINs differ.")
        else:
            return pin
    return None


def _present(p: Path) -> bool:
    """The file is there, also when it cannot be read (only "not found" counts as absent)."""
    try:
        p.stat()
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _why_not_stopped(c: int, state: int | None) -> tuple[str, str]:
    """reset-pin's words for a stop that failed or was not tried, from sc's code and the state last read (as
    ServiceControl.stop sets them; reset-pin passes (BUSY, 3) itself for a service found stopping at the first
    check, when no stop is sent): why, and what to do ("" when there is nothing to say).  The state is used for
    1061 (read just after) and 0 (the wait's last reading).  Only exit code 5 asks for reset-pin to be run from
    an administrator prompt."""
    sc = ServiceControl
    if c == sc.ACCESS_DENIED:
        return "Windows did not let this stop the SayGuard service", "Run this from an administrator prompt."
    if c == sc.DEPENDENTS_RUNNING:
        return ("The SayGuard service was not stopped, since other running services depend on it",
                "Stop those first (`sc.exe enumdepend sayguard` lists them).")
    if c == sc.CANNOT_STOP:
        return "The SayGuard service does not take a stop request (error 1052)", ""
    if c == sc.NOT_INSTALLED:
        return "The SayGuard service is no longer installed (it was removed after this checked it)", \
            "Run this again."
    again = "Run this again in a minute; a service that is stopped then is left stopped."
    if c == sc.BUSY:
        if state == 2:
            return "The SayGuard service is still starting and cannot be stopped yet", "Run this again once it runs."
        if state == 3:
            # someone stopping it, or SayGuard's own exit (a crash, or a restart it asked for: exit code 3), after
            # which the service's restart settings (INTERFACES section 1) start it again
            return ("The SayGuard service is stopping just now (someone is stopping it, or SayGuard is restarting "
                    "itself)", again)
        if state == 1:
            return ("The SayGuard service stopped just now (someone stopped it, or it exited and Windows may start "
                    "it again)", again)
        return "The SayGuard service cannot take a stop request just now (error 1061)", "Run this again in a moment."
    if c == sc.SC_CANNOT_RUN:
        return "sc.exe could not be run, so the SayGuard service was not stopped", "Run this again."
    if c == sc.SC_HUNG:
        return f"sc.exe gave no answer to the stop request in {sc.SC_WAIT_S['stop']} s", ""
    if c == sc.NO_ANSWER:
        return "The SayGuard service did not answer the stop request in time (error 1053)", ""
    if c == 0 and state is None:
        return ("sc took the stop request, but when the wait for it ran out, the last query got no state of the "
                "SayGuard service", "")
    if c == 0:
        return "The SayGuard service did not stop within 2 minutes", ""
    return f"The SayGuard service did not stop (sc.exe exit code {c})", ""


def reset_pin_cli(config: str, work: str, *, ask: Callable[[str], str] | None = None,
                  out: Callable[[str], None] = print, service: ServiceControl | None = None) -> int:
    """`python -m sayguard reset-pin --config <config> --work <SAYGUARD_WORK>`, run from an administrator
    prompt on the host (docs/INTERFACES.md section 4).  Exit code 0 when the PIN was reset.
      1. asks for the new PIN twice; giving up changes nothing;
      2. stops the sayguard service if --config is the installed product.yaml and the service runs or starts
         (one that is stopping already is left to stop: nothing is changed), then takes serve.lock in the state
         folder; a SayGuard that holds it (started by hand, the service started again in between, or the
         service itself when sc.exe gave no state at the first check) has to be stopped first.  A stop that
         fails changes nothing and says why (_why_not_stopped);
      3. ends every session, sets lan.enabled to false and writes the new PIN, in that order, and says which of
         these were done if one fails;
      4. releases serve.lock and starts the service again if it stopped it, even when step 3 failed or the stop
         was interrupted.  A stop that failed is followed by a start too when it may still take effect (sc's
         exit code not in ServiceControl.NOT_SENT); when the stop was not seen to finish and the service did not
         read as stopped just before the start, the stop may still arrive after that start, and once the service
         runs again it says to check it later.  A stop
         that was never sent left the service as it was.  A Ctrl+C before sc answers counts as a stop that may
         have been sent and that sc did not confirm, so the service is started again (with that note), also if
         someone else stopped it at that moment.  A start sc refuses at once (removed, disabled, access denied,
         sc.exe not run) is said without waiting after it, and so is a Ctrl+C during the start.  A service that
         had stopped before this could stop it (1062: someone stopped it, or SayGuard exited and the service's
         restart settings may start it again) is not started by this, and it says so; when serve.lock is held
         (it refuses as in step 2), it only says that the service had stopped and was not started."""
    os.environ["SAYGUARD_WORK"] = work      # the state folder the running SayGuard uses
    try:
        base = read_base({"_path": str(config)})
    except Exception as e:          # missing, unreadable, not YAML, not a mapping
        out(f"Cannot read the configuration {config}: {type(e).__name__}: {e}")
        return 2
    base["_path"] = str(config)
    if not saves_settings(base):
        out("This configuration has no login (no local_file), so there is no PIN to reset.")
        return 2
    state = state_dir(base)
    # a mistyped --work would make a new, empty state folder and reset a PIN that no SayGuard uses (and stop
    # the service around it): refuse before asking anything or stopping anything
    if not (_present(state / "pin.json") or _present(local_path(base))):
        out(f"There is no SayGuard data in {state} (no pin.json, no local.yaml): check --work, the SAYGUARD_WORK "
            "folder the running SayGuard uses.  If this SayGuard never had a PIN, set the first one in the "
            "dashboard at this PC.  Nothing was changed.")
        return 2
    pin = _ask_new_pin(ask or getpass.getpass, out)
    if pin is None:
        out("Nothing was changed.")
        return 1
    svc = service or ServiceControl()
    asked = False                   # a stop was asked for: the finally decides from sc's code whether to start
    stop_seen = False               # stop() saw the service stopped (else a stop sc took may still arrive)
    lock_refused = False            # a SayGuard holds serve.lock: the note after 1062 is the short one
    try:
        if _is_installed_product(config) and svc.running():
            if svc.last_state == 3:
                # someone is stopping it, or SayGuard is restarting itself: a stop would only get 1061, and a
                # Ctrl+C before sc answered would count as a stop that may take effect and start it again
                why, todo = _why_not_stopped(ServiceControl.BUSY, 3)
                out(f"{why}; nothing was changed. {todo}")
                return 1
            out("Stopping the SayGuard service ...")
            # set before the stop, and whether to start the service again is decided only in the finally, from
            # sc's code: whatever happens from here on (Ctrl+C, sc.exe hanging), a stop that may have been sent
            # is followed by a start (also when someone else stopped the service just before sc answered), and
            # one that was never sent, or found the service stopped already (1062), is not
            asked = True
            stop_seen = svc.stop()
            if not stop_seen:
                why, todo = _why_not_stopped(svc.code, svc.last_state)
                out(f"{why}; nothing was changed.{' ' + todo if todo else ''}")
                return 1
        try:
            lock = take_serve_lock(state)
        except OSError as e:
            out(f"Cannot open {state / 'serve.lock'} ({e}); nothing was changed.")
            return 1
        if lock is None:
            from . import chiplock
            h = chiplock.holder(state / "serve.lock") or {}
            out(f"SayGuard is running on this state folder ({chiplock.describe(h)}). Stop it first; "
                "nothing was changed.")
            lock_refused = True         # a SayGuard runs (the service again, or one by hand): a shorter note
            return 2
        # a damaged local.yaml is set aside by this read (B4's config.py), before turning LAN off writes a new
        # one; the note is kept here, since the write clears it
        try:
            read_local(base)
        except Exception:
            pass                    # held open: the LAN step below fails and says so
        aside = local_error(base)
        # sessions and LAN first, the PIN last: if a step fails, the old PIN is still the PIN, and whatever
        # was done (everyone logged out, LAN off) is on the safe side
        steps = [("end every session", lambda: end_all_sessions(base)),
                 ("turn LAN access off", lambda: update_local(base, _lan_off)),
                 ("write the new PIN", lambda: write_pin(base, pin))]
        done = []
        try:
            for name, step in steps:
                step()
                done.append(name)
        except Exception as e:
            left = [name for name, _ in steps if name not in done]
            out(f"The PIN could not be reset completely: {type(e).__name__}: {e}.  Done: "
                f"{', '.join(done) or 'nothing'}.  Not done: {', '.join(left)}"
                f"{' (the old PIN is still the PIN)' if 'write the new PIN' in left else ''}.  Run it again.")
            return 1
        finally:
            release_serve_lock(lock)
        out("The PIN was reset. Every device has to log in again, and LAN access is off until it is turned on "
            "again in the dashboard.")
        if aside:
            out(f"Note: {aside}.  The settings in it (the camera list among them) are not in use now; restore "
                "them from that file before starting SayGuard again, or add the cameras again in the dashboard.")
        try:
            names = [str(k.get("name", "")) or str(k.get("id", "")) for k in _key_list(read_local(base))]
        except Exception:
            names = []
        if names:
            out(f"{len(names)} API key{'s' if len(names) > 1 else ''} stay valid ({', '.join(names)}): revoke any "
                "that may be known in the dashboard, under PIN & access.")
        return 0
    finally:
        # a stop that was never sent left the service as it was (or as whoever else is starting or stopping it
        # leaves it); 1062: it stopped after running() saw it run, because someone stopped it (starting it would
        # undo that) or SayGuard exited and the service's restart settings start it again.  Neither is started.
        if asked and svc.code not in ServiceControl.NOT_SENT and svc.code != ServiceControl.NOT_STARTED:
            out("Starting the SayGuard service again ...")
            try:
                started = svc.start()
            except KeyboardInterrupt:
                out("The start was interrupted, so the SayGuard service may not run: check in services.msc that it "
                    "runs, and start it if it does not (or `sc.exe start sayguard` from an administrator prompt); "
                    "while it is stopped nothing is watched.")
                raise
            failed_at_once = {ServiceControl.SC_CANNOT_RUN: "sc.exe could not be run",
                              ServiceControl.DISABLED: "the service is disabled, error 1058",
                              ServiceControl.ACCESS_DENIED: "Windows did not let this start it, error 5"}
            if not started and svc.start_code == ServiceControl.NOT_INSTALLED:
                out("The SayGuard service is no longer installed, so it was not started again; nothing is watched "
                    "until it is installed again.")
            elif not started and svc.start_code in failed_at_once:
                out(f"The SayGuard service did not start again ({failed_at_once[svc.start_code]}): start it now "
                    "(services.msc, or `sc.exe start sayguard` from an administrator prompt); until then nothing is "
                    "watched.")
            elif not started and svc.last_state is None:
                out("Whether the SayGuard service started again could not be read (no state from sc.exe): check in "
                    "services.msc that it runs, and start it if it does not (or `sc.exe start sayguard` from an "
                    "administrator prompt); while it is stopped nothing is watched.")
            elif not started:
                out("The SayGuard service did not start again: start it now (services.msc, or `sc.exe start sayguard` "
                    "from an administrator prompt); until then nothing is watched.")
            elif not stop_seen and svc.state_before_start != 1:
                # 1053, sc.exe killed, a code not listed, a stop interrupted before sc answered, or a wait that
                # ran out while the service still ran or stopped: the stop was not seen to finish, and the service
                # did not read as stopped before this start, so the stop may still arrive after it
                out("The stop asked for before may still arrive and stop the service: check in services.msc in a "
                    "few minutes that SayGuard runs, and start it if it does not.")
        elif asked and svc.code == ServiceControl.NOT_STARTED and lock_refused:
            # the SayGuard holding serve.lock may be the service started again, or one started by hand while the
            # service stays stopped: say only what is known
            out("The SayGuard service itself had stopped before this could stop it, and reset-pin did not start "
                "it: check in services.msc whether it runs.")
        elif asked and svc.code == ServiceControl.NOT_STARTED:
            out("The SayGuard service had stopped before this could stop it (someone stopped it, or it exited and "
                "Windows may start it again on its own), so reset-pin did not start it: check in services.msc that "
                "it runs, and start it if it should (or `sc.exe start sayguard` from an administrator prompt); while "
                "it is stopped nothing is watched.")

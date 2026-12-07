"""Alerts leave the PC: webhook outputs and "who receives which zone" (C6, #41).

A background thread takes the events of the store (EventStore.subscribe, docs/INTERFACES.md section 10) and sends each
one as an HTTP POST with a JSON body (section 11, version 1) to every output whose zones include the camera's zone.
Delivery never waits on the detection loop: the store hands the event to a queue and returns.

Scope for the demo (lead, 11/18): outputs are routed by zone only (no severity, camera or shift); an output that is down
loses what it missed (no outbox, nothing is sent again after a restart); a send is tried 3 times with back-off and then given up.
Not done from section 11: the signing secret and its headers, and host.url / snapshot_url (always null).

GET    /api/notify                 the outputs (never their URL) and the last result of each
POST   /api/notify/outputs         {name, url, zones?}   -> 201, the output
PATCH  /api/notify/outputs/{id}    {name?, url?, zones?}
DELETE /api/notify/outputs/{id}
POST   /api/notify/test            {output: id}          -> sends a type "test" body now; the answer says what the receiver said
Writing needs the PIN login like every other write of a config that saves settings (auth.AuthGuard).  The URL is a
stored secret (dpapi, INTERFACES section 3): it can hold a token, so it is never returned, logged or shown.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from . import __version__, dpapi
from .config import effective, saves_settings, update_local
from .runtime import current

log = logging.getLogger("sayguard.notify")
# httpx logs every request at INFO with the full URL; a webhook URL carries its token (INTERFACES section 11: no URLs in logs)
logging.getLogger("httpx").setLevel(logging.WARNING)

TIMEOUT_S = 5.0                  # section 11: time out after 5 s; redirects are not followed
BACKOFF_S = (1.0, 2.0, 4.0)      # waits between the tries (the first send plus three more; then it is dropped)
VERDICT_WAIT_S = 30.0            # a hard-hat alert waits this long for the double-check (section 11)
QUEUE_MAX = 1000
OUT_QUEUE_MAX = 200             # sends one output may be behind by before the oldest is dropped
MAX_OUTPUTS = 8
URL_MAX = 2000
NAME_MAX = 40
_ID = re.compile(r"[a-z0-9]{1,16}")
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f  ]")
CHECKED_TYPE = "no_helmet"       # the one rule type the verifier double-checks (events.CHECKED_TYPE)

router = APIRouter(prefix="/api/notify")


# ---------------------------------------------------------------------------------------------- outputs
class OutputError(ValueError):
    """A field of an output that cannot be saved; the message says which."""


def check_url(url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        raise OutputError("The address (url) is required.")
    url = url.strip()
    if len(url) > URL_MAX or _CONTROL.search(url):
        raise OutputError("The address is too long or holds a control character.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port                                        # ValueError for a port that is not a number
    except ValueError:
        raise OutputError("The address is not a valid URL.") from None
    if parts.scheme not in ("http", "https") or not host:
        raise OutputError("The address must be an http:// or https:// URL with a host name.")
    return url


def check_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise OutputError("A name is required.")
    name = name.strip()
    if len(name) > NAME_MAX or _CONTROL.search(name):
        raise OutputError(f"The name is at most {NAME_MAX} characters, with no control character.")
    return name


def check_zones(zones: Any, known: Mapping[str, Any] | None) -> list[str]:
    """[] = every zone.  Zone keys the config does not have are refused."""
    if zones is None:
        return []
    if not isinstance(zones, list) or not all(isinstance(z, str) for z in zones):
        raise OutputError("zones is a list of zone keys.")
    out = list(dict.fromkeys(z.strip() for z in zones if z.strip()))
    if known is not None:
        bad = [z for z in out if z not in known]
        if bad:
            raise OutputError(f"Unknown zone: {', '.join(bad)}.")
    return out


def stored_outputs(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The saved outputs: [{id, name, url_enc, zones}], the shape local.yaml has under notify.outputs."""
    items = (effective(cfg).get("notify") or {}).get("outputs") or []
    return [o for o in items if isinstance(o, dict) and isinstance(o.get("id"), str)]


def url_of(output: Mapping[str, Any]) -> str | None:
    """The output's URL, or None when it cannot be read on this PC (the output is then paused: needs_secret)."""
    try:
        return dpapi.unprotect(output.get("url_enc") or "")
    except (ValueError, RuntimeError):
        return None


def origin_of(url: str | None) -> str | None:
    if not url:
        return None
    p = urlsplit(url)
    host = p.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{p.scheme}://{host}" + (f":{p.port}" if p.port else "")


def routes(output: Mapping[str, Any], zone: str | None) -> bool:
    zones = output.get("zones") or []
    return not zones or zone in zones


# ---------------------------------------------------------------------------------------------- the body
def body_of(event: Mapping[str, Any], kind_of_send: str, cfg: Mapping[str, Any], verified: bool | None) -> dict:
    """Section 11, version 1.  kind_of_send: alert, system or test."""
    ts = float(event.get("ts") or time.time())
    zones = effective(cfg).get("zones") or {}
    zone = event.get("zone")
    names = zones.get(zone) if isinstance(zones.get(zone), Mapping) else {}
    return {
        "version": 1,
        "type": kind_of_send,
        "id": str(event.get("id")),
        "time": datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds"),
        "ts": ts,
        "kind": event.get("kind") or "violation",
        "severity": event.get("severity"),
        "camera": {"id": event.get("cam_id"), "name": event.get("cam_name"), "zone": zone,
                   "zone_name": {"zh": names.get("zh"), "en": names.get("en")}},
        "rule": {"id": event.get("rule_id"), "name": event.get("rule_name"), "type": event.get("rule_type")},
        "message": event.get("message"),
        "verified": verified,
        "host": {"name": cfg.get("site_name"), "url": None},
        "snapshot_url": None,
        "extra": event.get("extra") or {},
    }


def sample_event(cfg: Mapping[str, Any]) -> dict:
    zones = list((effective(cfg).get("zones") or {}).keys())
    return {"id": "test_" + uuid.uuid4().hex[:8], "ts": time.time(), "cam_id": "cam01", "cam_name": "Test camera",
            "zone": zones[0] if zones else "zone_a", "rule_id": "test", "rule_name": "SayGuard test",
            "rule_type": "no_helmet", "severity": "low", "message": "This is a test from SayGuard.", "extra": {},
            "kind": "violation", "verified": None}


def send_once(url: str, body: dict, send_type: str, delivery: str) -> tuple[bool, str | None]:
    """One POST.  (True, None) on any 2xx, else (False, a short reason with no URL in it)."""
    import httpx
    headers = {"User-Agent": f"SayGuard/{__version__}", "X-SayGuard-Event": send_type, "X-SayGuard-Delivery": delivery,
               "X-SayGuard-Timestamp": str(int(time.time()))}
    try:
        r = httpx.post(url, json=body, headers=headers, timeout=TIMEOUT_S, follow_redirects=False)
    except httpx.TimeoutException:
        return False, "timeout"
    except httpx.HTTPError as e:
        return False, type(e).__name__
    except Exception as e:                # anything else is a failed send, never a crashed worker
        return False, type(e).__name__
    if 200 <= r.status_code < 300:
        return True, None
    return False, f"HTTP {r.status_code}"


# ---------------------------------------------------------------------------------------------- the worker
class Notifier:
    """One per app.  start() subscribes to the store and starts the worker thread; stop() ends both."""

    def __init__(self, app, send=send_once, sleep=time.sleep) -> None:
        self.app = app
        self._send = send
        self._sleep = sleep
        self._q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._thread: threading.Thread | None = None
        self._unsub = None
        self._stop = threading.Event()
        self._pending: dict[str, tuple[dict, float]] = {}        # hard-hat alerts waiting for a verdict
        self._sent_early: set[str] = set()                       # ids already sent without a verdict
        self._lock = threading.Lock()
        self._outq: dict[str, queue.Queue] = {}
        self.results: dict[str, dict[str, Any]] = {}            # output id -> last result

    # -- lifecycle
    def start(self) -> None:
        rt = current(self.app)
        store = getattr(getattr(rt, "pipe", None), "store", None)
        subscribe = getattr(store, "subscribe", None)
        if callable(subscribe):
            self._unsub = subscribe(self._on_change)
        self._thread = threading.Thread(target=self._run, name="notify", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._unsub:
            self._unsub()
        for q in list(self._outq.values()):
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass
        if self._thread:
            self._thread.join(timeout=2)

    # -- the store's callback: pass the work on and return (it must not wait)
    def _on_change(self, event: dict, change: str) -> None:
        try:
            self._q.put_nowait((event, change))
        except queue.Full:
            log.warning("notify queue is full: an alert for %s was not sent", event.get("id"))

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=1.0)
            except queue.Empty:
                item = "tick"
            try:
                if item is None:
                    break
                if item != "tick":
                    self._handle(*item)
                self._expire()
            except Exception:
                log.exception("notify worker: an event could not be handled")

    # -- when to send (section 11)
    def _handle(self, event: dict, change: str) -> None:
        eid = str(event.get("id"))
        is_system = (event.get("kind") or "violation") == "system"
        if change == "added":
            if not is_system and event.get("rule_type") == CHECKED_TYPE:
                with self._lock:
                    self._pending[eid] = (event, time.monotonic() + VERDICT_WAIT_S)
                return
            self._deliver(event, "system" if is_system else "alert", None)
        elif change == "verified":
            with self._lock:
                held = self._pending.pop(eid, None)
                early = eid in self._sent_early
                self._sent_early.discard(eid)
            verdict = event.get("verified")
            if held is not None:
                if verdict is False:
                    return                              # a false alarm: not sent
                self._deliver({**held[0], **event}, "alert", verdict)
            elif early and verdict is not False:
                self._deliver(event, "alert", verdict)    # a verdict after the 30 s: sent again with the final answer

    def _expire(self) -> None:
        now = time.monotonic()
        with self._lock:
            due = [(k, v[0]) for k, v in self._pending.items() if v[1] <= now]
            for k, _ in due:
                self._pending.pop(k, None)
                self._sent_early.add(k)
                if len(self._sent_early) > 5000:
                    self._sent_early.pop()
        for _, event in due:
            self._deliver(event, "alert", None)

    # -- sending
    def _deliver(self, event: dict, send_type: str, verified: bool | None) -> None:
        rt = current(self.app)
        if rt is None:
            return
        cfg = rt.cfg
        for out in stored_outputs(cfg):
            if not routes(out, event.get("zone")):
                continue
            url = url_of(out)
            if url is None:
                self._record(out["id"], False, "needs_secret")
                continue
            self._enqueue(out["id"], url, body_of(event, send_type, cfg, verified), send_type)

    def _enqueue(self, out_id: str, url: str, body: dict, send_type: str) -> None:
        """Each output has its own queue and thread: an output that is down (a refused connection takes Windows ~2 s,
        a silent one 5 s, each tried 4 times) must not hold up the alerts of the others.  A full queue drops its oldest
        send: an output that stays down loses what it missed."""
        with self._lock:
            q = self._outq.get(out_id)
            if q is None:
                q = self._outq[out_id] = queue.Queue(maxsize=OUT_QUEUE_MAX)
                threading.Thread(target=self._out_run, args=(out_id, q), name=f"notify-{out_id}", daemon=True).start()
        item = (url, body, send_type)
        while True:
            try:
                q.put_nowait(item)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                    log.warning("notify: output %s is %d sends behind; dropped the oldest", out_id, OUT_QUEUE_MAX)
                except queue.Empty:
                    pass

    def _out_run(self, out_id: str, q: queue.Queue) -> None:
        while not self._stop.is_set():
            try:
                item = q.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                ok, _ = self._send_with_retries(out_id, *item)
            except Exception:
                log.exception("notify: output %s: a send failed unexpectedly", out_id)
                continue
            if not ok:
                # the output is down: what piled up behind this send is not sent later either (no catch-up), so a new
                # alert after it is back is not made to wait behind a queue of sends that would each time out
                dropped = 0
                while True:
                    try:
                        q.get_nowait()
                        dropped += 1
                    except queue.Empty:
                        break
                if dropped:
                    log.warning("notify: output %s is down; %d queued alerts were dropped, not sent later", out_id, dropped)

    def _send_with_retries(self, out_id: str, url: str, body: dict, send_type: str) -> tuple[bool, str | None]:
        delivery = str(uuid.uuid4())                  # the same on every try of this send, so a receiver can drop duplicates
        ok, why = self._send(url, body, send_type, delivery)
        for wait in BACKOFF_S:
            if ok or self._stop.is_set():
                break
            self._sleep(wait)
            ok, why = self._send(url, body, send_type, delivery)
        self._record(out_id, ok, why)
        if not ok:
            log.warning("notify: output %s did not take %s %s (%s); not sent again", out_id, send_type, body.get("id"), why)
        return ok, why

    def _record(self, out_id: str, ok: bool, why: str | None) -> None:
        with self._lock:
            r = self.results.setdefault(out_id, {"sent": 0, "failed": 0, "last_ok": None, "last_error": None,
                                                 "last_ok_at": None, "last_error_at": None})
            r["sent" if ok else "failed"] += 1
            if ok:
                r["last_ok"], r["last_ok_at"] = True, time.time()
            else:
                r["last_error"], r["last_error_at"] = why, time.time()
            r["ok"] = ok                                # the outcome of the latest send

    def test(self, out_id: str) -> dict:
        """The test button: one real send of a type "test" body, with no retries, so the answer is quick."""
        rt = current(self.app)
        cfg = rt.cfg
        out = next((o for o in stored_outputs(cfg) if o["id"] == out_id), None)
        if out is None:
            raise KeyError(out_id)
        url = url_of(out)
        if url is None:
            self._record(out_id, False, "needs_secret")
            return {"ok": False, "error": "needs_secret"}
        ev = sample_event(cfg)
        ok, why = self._send(url, body_of(ev, "test", cfg, None), "test", str(uuid.uuid4()))
        self._record(out_id, ok, why)
        return {"ok": ok, "error": why}

    # -- what the API and the status page show
    def status(self) -> list[dict]:
        rt = current(self.app)
        out = []
        for o in stored_outputs(rt.cfg) if rt else []:
            url = url_of(o)
            with self._lock:
                r = dict(self.results.get(o["id"]) or {})
            out.append({"id": o["id"], "name": o.get("name"), "zones": list(o.get("zones") or []),
                        "url_origin": origin_of(url), "has_url": url is not None, "needs_secret": url is None,
                        "sent": r.get("sent", 0), "failed": r.get("failed", 0),
                        "last_result": None if "ok" not in r else ("ok" if r["ok"] else "failed"),
                        "last_error": r.get("last_error") if r.get("ok") is False else None,
                        "last_ok_at": r.get("last_ok_at"), "last_error_at": r.get("last_error_at")})
        return out


# ---------------------------------------------------------------------------------------------- endpoints
class OutputIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    url: str | None = None
    zones: list[str] | None = None


class TestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output: str


def _runtime(request: Request):
    rt = current(request.app)
    if rt is None:
        raise HTTPException(503, {"code": "starting", "message": "SayGuard is starting."}, headers={"Retry-After": "2"})
    return rt


def _notifier(request: Request) -> Notifier:
    n = getattr(request.app.state, "notifier", None)
    if n is None:
        raise HTTPException(503, {"code": "starting", "message": "SayGuard is starting."}, headers={"Retry-After": "2"})
    return n


def _bad(e: OutputError):
    return HTTPException(422, {"code": "invalid_output", "message": str(e)})


@router.get("")
def get_notify(request: Request) -> dict:
    rt = _runtime(request)
    return {"outputs": _notifier(request).status(), "saves_settings": saves_settings(rt.cfg)}


@router.post("/outputs", status_code=201)
def add_output(body: OutputIn, request: Request) -> dict:
    cfg = _runtime(request).cfg
    try:
        name, url = check_name(body.name), check_url(body.url)
        zones = check_zones(body.zones, effective(cfg).get("zones"))
    except OutputError as e:
        raise _bad(e) from None
    if not dpapi.available():
        raise HTTPException(503, {"code": "secrets_unavailable", "message": "Stored secrets need Windows."})
    if len(stored_outputs(cfg)) >= MAX_OUTPUTS:
        raise HTTPException(422, {"code": "too_many_outputs", "message": f"At most {MAX_OUTPUTS} outputs."})
    new = {"id": uuid.uuid4().hex[:8], "name": name, "url_enc": dpapi.protect(url), "zones": zones}

    def put(d: dict) -> None:
        notify = d.setdefault("notify", {})
        notify["outputs"] = [*(notify.get("outputs") or []), new]

    update_local(cfg, put)                                 # SettingsOff -> 409 settings_off (create_app)
    log.info("notify output %s (%s) added", new["id"], name)
    return next(o for o in _notifier(request).status() if o["id"] == new["id"])


@router.patch("/outputs/{out_id}")
def change_output(out_id: str, body: OutputIn, request: Request) -> dict:
    cfg = _runtime(request).cfg
    if not _ID.fullmatch(out_id) or not any(o["id"] == out_id for o in stored_outputs(cfg)):
        raise HTTPException(404, {"code": "no_such_output", "message": "No such output."})
    try:
        name = check_name(body.name) if body.name is not None else None
        url = check_url(body.url) if body.url is not None else None
        zones = check_zones(body.zones, effective(cfg).get("zones")) if body.zones is not None else None
    except OutputError as e:
        raise _bad(e) from None
    if url is not None and not dpapi.available():
        raise HTTPException(503, {"code": "secrets_unavailable", "message": "Stored secrets need Windows."})

    def put(d: dict) -> None:
        for o in (d.get("notify") or {}).get("outputs") or []:
            if o.get("id") == out_id:
                if name is not None:
                    o["name"] = name
                if url is not None:
                    o["url_enc"] = dpapi.protect(url)
                if zones is not None:
                    o["zones"] = zones

    update_local(cfg, put)
    return next(o for o in _notifier(request).status() if o["id"] == out_id)


@router.delete("/outputs/{out_id}", status_code=204)
def delete_output(out_id: str, request: Request) -> None:
    cfg = _runtime(request).cfg
    if not _ID.fullmatch(out_id) or not any(o["id"] == out_id for o in stored_outputs(cfg)):
        raise HTTPException(404, {"code": "no_such_output", "message": "No such output."})

    def drop(d: dict) -> None:
        n = d.get("notify") or {}
        n["outputs"] = [o for o in n.get("outputs") or [] if o.get("id") != out_id]

    update_local(cfg, drop)
    _notifier(request).results.pop(out_id, None)


@router.post("/test")
def test_output(body: TestIn, request: Request) -> dict:
    n = _notifier(request)
    try:
        return n.test(body.output)
    except KeyError:
        raise HTTPException(404, {"code": "no_such_output", "message": "No such output."}) from None


def state_part(app) -> list[dict]:
    """The `notify` part of /api/state: each output's last result (state.build_state)."""
    n = getattr(app.state, "notifier", None)
    return n.status() if n is not None else []


def status_items(outputs: list[dict]) -> list[dict]:
    """Outputs whose latest send failed, as codes for the plain status page (status.py)."""
    return [o for o in outputs if o.get("last_result") == "failed" or o.get("needs_secret")]


__all__ = ["router", "Notifier", "state_part", "status_items"]

"""Cameras: the saved list, its endpoints, and rebuilding the pipeline (docs/INTERFACES.md, section 3).

GET    /api/cameras                the saved list: local.yaml, or the base config's first-run list while
                                   local.yaml has none.  Never a password: has_password / needs_password.
POST   /api/cameras                add one ({name, zone, brand, ip, port, channel, stream, user, password}
                                   or, for brand custom, {name, zone, brand, source, user, password}).
                                   The server assigns the id (sending one is a 422).  Rebuilds.  201.
POST   /api/cameras/batch          add several ({"cameras": [...]}, B9): each checked as POST checks one, all
                                   or none saved, one rebuild.  201 {"cameras": [...]}.
PATCH  /api/cameras/{id}           change fields.  Without "password" the stored one is kept, "" clears it;
                                   a new ip, port, brand or source without the password drops it.  Rebuilds.
DELETE /api/cameras/{id}           remove it.  Rebuilds.
POST   /api/cameras/local-copy     B16: every camera with a local copy whose stream is down reads the copy until
                                   its stream is back (no body; no rebuild, no setting changed)
PATCH  /api/zones/{id}             rename a zone ({zh?, en?}, B12).  Rebuilds.
GET    /api/cameras/templates      brand presets
POST   /api/cameras/test           probe what the request sends; never fills in a stored password
POST   /api/cameras/{id}/test      probe a saved camera's stored address (no body)
POST   /api/cameras/nvr-channels   list NVR channels 1..max_channels: the login checked once first (B9)
POST   /api/cameras/onvif-discover the ONVIF devices on the LAN (WS-Discovery, B15; sayguard/onvif.py)
POST   /api/cameras/onvif-stream   one picked device's lowest-resolution ONVIF stream ({xaddr, user, password})

The probes (the tests, the NVR scan and both ONVIF requests) run one at a time for the whole process (409
probe_busy otherwise).  A test answers 200 with
{"ok": true, ...thumbnail} or {"ok": false, "code": "unreachable" | "bad_credentials" | "no_video"}, and 422
{code, message} for fields that make no URL (a file: URL among them).  The thumbnail is pixelated as a whole
while the dashboard blurs faces (B6, #33).

Writes answer 409 settings_off on a config without local_file, and 409 site_mode in warehouse mode
(calibrated cameras are managed in the config file).  A change that does not build is not saved (422
not_applied).  Owner-facing errors are {"detail": {"code", "message"}}.

How a change takes effect: rebuild(app, change) applies `change` to local.yaml, stops the running
Pipeline (its sources and its chip handles), loads the config again, builds a new Pipeline and puts a new
Runtime on app.state.  config_id changes when the camera list, names or zones change, and open dashboards
then fetch /api/config again and redraw (no page reload, which would silence the alarm sound until a click).
A write gate keeps every other write out while that happens (503, Retry-After 2).

Passwords are kept with sayguard.dpapi; in memory, load_config fills each camera's playable URL in with
source_for().  That URL is never written to disk, logs or responses: logs show URLs through redact().
"""
from __future__ import annotations

import contextvars
import copy
import logging
import re
import sqlite3
import sys
import threading
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import codes, dpapi, onvif
from .cctv import (CAMERA_TEMPLATES, CONTROL_CHARS, NVR_MAX_CHANNELS, FieldError, build_rtsp_url, check_stream_url,
                   host_port, probe_camera_connection, scan_nvr)
from .config import (SettingsBusy, SettingsOff, effective, load_and_build, local_path, merge_local, read_base, read_local,
                     resolve, saves_settings, undo_local, update_local)
from .runtime import current
from .sources import CRED_NAMES, CRED_PARAM, STREAM_TIMEOUT_MS, USER_PARAMS, is_network, redact

log = logging.getLogger("sayguard.cameras")

BRANDS = tuple(CAMERA_TEMPLATES)          # hikvision, dahua, uniview, hanwha, vivotek, xmeye, custom
CAMERA_FIELD_MAX = 2048                   # characters per text field: more than any camera URL needs
GATE_WAIT_S = 30.0                        # how long rebuild() waits for running writes to finish
# FFmpeg's open (and read) timeout for the dialog's test.  An H.264 stream joined between key frames opens only
# once a key frame came (2.1-3.9 s on B2's fake cameras, which have a 2 s GOP: 3.5 s could time out).  Most wrong
# addresses and passwords are found before FFmpeg opens anything (cctv.check_access); what that check leaves to FFmpeg
# (cctv.probe_camera_connection lists it) waits here too.
PROBE_TIMEOUT_S = 8.0
USER_PH, PASSWORD_PH = "{user}", "{password}"

# A bare host name or IP address (no scheme, no '/', no '@'), or [IPv6], optionally with ':port'
_HOST_AND_PORT = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(?::([0-9]{1,5}))?")
_CAM_NUM = re.compile(r"cam(\d+)")

router = APIRouter(prefix="/api/cameras")


def _err(status: int, code: str, message: str, headers: dict | None = None) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message}, headers=headers)


# ============================================================================ URLs and secrets
_NESTED_CRED = re.compile(rf"(?:^|[^A-Za-z0-9])-?(?:{CRED_NAMES})=", re.IGNORECASE)


def split_credentials(url: str) -> tuple[str, str | None, str | None]:
    """(template, user, password) from a typed stream URL.

    Credentials are recognised as user info (user:pass@) in the address part, which runs from '://' to the
    first '/', '?' or '#' (the host starts after the last '@' in it, because a password can contain one),
    and as parameters after it from the list in sources.py (XMEye's /user=..&password=.., ?loginuse=..&
    loginpas=.., ?token=.., and any name with pass/pwd/psw/secret/token in it).  Their values are taken out,
    percent-decoded, and {user} / {password} are left in their place.  user / password are None when the URL
    has none.

    ValueError, so nothing is saved, whenever a password could be left in the URL or go to the wrong host:
    two user names or two secrets; a parameter value that runs into another credential (only '&' separates
    parameters SayGuard can take apart: XMEye's underscore form, ';' or '/' are refused) or holds a raw '/',
    '?' or '#' (the rest of the path would become part of the password); an '@' after the address part (a
    raw '/', '?' or '#' in a password); an address part that is not a host name or IP address with an
    optional ':port'; {user} or {password} anywhere else than in a place for credentials (it would be
    logged, or become the host name)."""
    i = url.find("://")
    if i < 0:
        return url, None, None          # not a URL (a file, a camera index): nothing to take out
    a0 = i + 3
    end = re.search(r"[/?#]", url[a0:])
    a1 = a0 + end.start() if end else len(url)
    authority, rest = url[a0:a1], url[a1:]
    user = secret = None
    at = authority.rfind("@")
    if at >= 0:
        u, sep, p = authority[:at].partition(":")
        info = ""
        if u:
            if u != USER_PH:
                user = unquote(u)
            info += USER_PH
        if sep:
            if p and p != PASSWORD_PH:
                secret = unquote(p)
            info += ":" + (PASSWORD_PH if p else "")
        authority = info + authority[at:]
    out, last = [], 0
    for m in CRED_PARAM.finditer(rest):
        value = m.group(0)[len(m.group(1)):]
        if value in (USER_PH, PASSWORD_PH):
            continue
        if _NESTED_CRED.search(value):
            raise ValueError("a credential parameter runs into another one (SayGuard separates parameters "
                             "only at '&'); use the XMEye brand, or type the user name and password in their fields")
        if re.search(r"[/?#]", value):      # the rest of the path would become part of the password
            raise ValueError("a credential parameter's value must end at '&' or at the end of the URL; a '/', "
                             "'?' or '#' in a password must be typed in the password field instead")
        name = m.group(1).lstrip("/?&;").lstrip("-")[:-1].lower()
        if name in USER_PARAMS:
            if user is not None:
                raise ValueError("the URL has two user names")
            user, ph = unquote(value), USER_PH
        else:
            if secret is not None:
                raise ValueError("the URL has two passwords or keys")
            secret, ph = unquote(value), PASSWORD_PH
        out += (rest[last:m.end(1)], ph)
        last = m.end()
    out.append(rest[last:])
    rest = "".join(out)
    if "#" in rest:
        raise ValueError("a stream URL has no '#' part; a '#' in a password must be typed in the password field")
    if "@" in rest:
        raise ValueError("the URL has an '@' after the camera's address, so where the address ends is unclear; "
                         "if a password contains '@', '/', '?' or '#', type it in the password field instead")
    host = authority[authority.rfind("@") + 1:]
    if not _HOST_AND_PORT.fullmatch(host) and not (USER_PH in host or PASSWORD_PH in host):
        raise ValueError("the camera's address must be a host name or IP address, optionally with ':port'")
    outside = host + CRED_PARAM.sub(lambda m: m.group(1), rest)
    if USER_PH in outside or PASSWORD_PH in outside:
        raise ValueError("{user} and {password} can only stand before the host (user:password@) or as the value "
                         "of a user name or password parameter")
    return url[:a0] + authority + rest, user, secret


def _has_credentials(text: str) -> bool:
    try:
        _, u, p = split_credentials(text)
    except ValueError:
        return True
    return u is not None or p is not None


def fill_template(template: str, user: str, password: str) -> str:
    """{user} and {password} percent-encoded with nothing kept safe, so '/', '@' or ':' in them can never
    change which host the URL points to."""
    return template.replace(USER_PH, quote(user, safe="")).replace(PASSWORD_PH, quote(password, safe=""))


def _decrypt(cam: dict) -> str | None:
    """The stored password ("" when there is none), or None when it cannot be decrypted on this PC."""
    token = cam.get("password_enc")
    if not token:
        return ""
    try:
        return dpapi.unprotect(token)
    except ValueError:
        return None


def source_for(cam: dict) -> str | int | None:
    """The playable source of a saved camera: a branded camera's URL from its template, a custom template
    filled in, or (cameras of a config file without brand) the source as written.  None when the stored
    password cannot be decrypted here.  ValueError for fields that make no URL (an unknown brand, Hanwha
    with channel 2)."""
    password = _decrypt(cam)
    if password is None:
        return None
    user = str(cam.get("user") or "")
    brand = str(cam.get("brand") or "custom").strip().lower()
    if brand == "custom":
        src = cam.get("source")
        if isinstance(src, str) and (USER_PH in src or PASSWORD_PH in src):
            return fill_template(src, user, password)
        return src          # a file, a camera index or a URL without credentials, as written
    return build_rtsp_url(brand, str(cam.get("ip") or ""), int(cam.get("port") or 554), user, password,
                          int(cam.get("channel") or 1), str(cam.get("stream") or "sub"))


def fill_sources(cfg: dict) -> None:
    """In memory only: every camera's `source` becomes what the pipeline opens (load_config calls this)."""
    for cam in cfg.get("cameras") or []:
        if not isinstance(cam, dict):
            continue
        cam.pop("needs_password", None)
        if cam.get("password_enc") and _decrypt(cam) is None:
            cam["source"], cam["needs_password"] = None, True
            continue
        try:
            cam["source"] = source_for(cam)
        except (ValueError, TypeError) as e:
            cam["source"], cam["_source_error"] = None, str(e)


def check_camera_list(cfg: dict) -> None:
    """Before building: every camera has an id (unique), a name and a zone, so the pipeline, the rules and the
    dashboard can tell the cameras apart.  ValueError otherwise, naming the camera (never its URL).

    A camera whose saved fields make no URL (a hand-edited local.yaml) or whose password cannot be decrypted
    here is not refused: the pipeline does not start it and /api/state says why (cannot_open,
    needs_password), the same at start-up and on a rebuild, so one such camera never blocks other changes."""
    seen = set()
    cams = cfg.get("cameras") or []
    if not isinstance(cams, list):
        raise ValueError("cameras is not a list")
    for cam in cams:
        if not isinstance(cam, dict) or not cam.get("id"):
            raise ValueError("a camera has no id")
        cid = str(cam["id"])
        if cid in seen:
            raise ValueError(f"camera id {cid} is used twice")
        seen.add(cid)
        if not str(cam.get("name") or "").strip():
            raise ValueError(f"camera {cid} has no name")
        if not cam.get("zone"):
            raise ValueError(f"camera {cid} has no zone")


# ============================================================================ the saved list
def site_mode(cfg: dict) -> bool:
    return bool(read_base(cfg).get("site"))


def saved_cameras(cfg: dict) -> list[dict]:
    """The camera list as saved: local.yaml's once it has one, else the base config's first-run list.
    In warehouse mode always the config file's.  Never rt.cfg, which holds playable URLs."""
    base = read_base(cfg)
    if not base.get("site"):
        local = read_local(cfg)
        if "cameras" in local:
            return [c for c in (local.get("cameras") or []) if isinstance(c, dict)]
    return [c for c in (base.get("cameras") or []) if isinstance(c, dict)]


def public_camera(cam: dict) -> dict:
    """What the browser may see of a saved camera."""
    brand = str(cam.get("brand") or "custom").strip().lower()
    src = cam.get("source")
    if brand == "custom" and src is not None:
        src = str(src)
        src = redact(src) if _has_credentials(src) else src    # a config file may still hold user:pass@
    else:
        src = None
    has_pw = bool(cam.get("password_enc"))
    return {"id": cam.get("id"), "name": cam.get("name"), "zone": cam.get("zone", ""), "brand": brand,
            "ip": "" if brand == "custom" else str(cam.get("ip") or ""),
            "port": _int(cam.get("port"), 554), "channel": _int(cam.get("channel"), 1),
            "stream": str(cam.get("stream") or "sub"), "user": str(cam.get("user") or ""),
            "source": src, "has_password": has_pw, "needs_password": has_pw and _decrypt(cam) is None}


def _seed_camera(cam: dict) -> dict:
    """A base-config camera as it is written to local.yaml: credentials typed into its URL move into user
    and password_enc first, so local.yaml never holds a password in plain text."""
    cam = copy.deepcopy(cam)
    src = cam.get("source")
    if str(cam.get("brand") or "custom").lower() == "custom" and isinstance(src, str) and _has_credentials(src):
        try:
            t, u, p = split_credentials(src)
        except ValueError:
            raise _err(409, "base_camera_credentials",
                       f"Camera {cam.get('id')} in the configuration file has credentials SayGuard cannot "
                       "separate from its URL. Fix that camera in the configuration file first.") from None
        cam["source"] = t
        if u is not None:
            cam["user"] = u
        if p:
            cam["password_enc"] = _protect(p)
    return cam


def _editable_list(data: dict, cfg: dict) -> list[dict]:
    if "cameras" in data and not isinstance(data["cameras"], (list, type(None))):
        raise _err(409, "invalid_local", "The saved camera list in local.yaml is not a list; fix or remove it.")
    if "cameras" in data:
        return [copy.deepcopy(c) for c in (data.get("cameras") or []) if isinstance(c, dict)]
    return [_seed_camera(c) for c in (read_base(cfg).get("cameras") or []) if isinstance(c, dict)]


def _ids_in_rules(cfg: dict) -> list[int]:
    try:
        text = resolve(cfg["rules_file"]).read_text(encoding="utf-8", errors="replace")
    except (KeyError, OSError):
        return []
    return [int(n) for n in re.findall(r"\bcam(\d+)\b", text)]


def _ids_in_events(cfg: dict) -> list[int]:
    try:
        path = resolve(cfg["events_db"])
    except KeyError:
        return []
    if not path.is_file():
        return []
    try:
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = con.execute("SELECT DISTINCT cam_id FROM events").fetchall()
        finally:
            con.close()
    except sqlite3.OperationalError as e:
        if "locked" in str(e) or "busy" in str(e):     # past the timeout: an id seen only there could be reused
            raise SettingsBusy("the events database is busy") from e
        log.warning("could not read camera ids from %s: %s", path.name, e)    # no table yet, cannot open
        return []
    except sqlite3.DatabaseError:               # damaged: its events cannot be shown either; ids elsewhere stay
        log.warning("could not read camera ids from %s", path.name)
        return []
    return [int(m.group(1)) for (cid,) in rows if (m := _CAM_NUM.fullmatch(str(cid)))]


def _ids_set_aside(cfg: dict) -> list[int]:
    """camNN in local.yaml files that could not be read and were set aside (local.yaml.bad-<time>)."""
    path = local_path(cfg)
    if path is None:
        return []
    nums = []
    for bad in path.parent.glob(f"{path.name}.bad-*"):
        try:
            nums += [int(n) for n in re.findall(r"\bcam(\d+)\b", bad.read_text(encoding="utf-8", errors="replace"))]
        except OSError:
            pass
    return nums


def _next_number(data: dict, cfg: dict, cams: list[dict]) -> int:
    """More than every camNN in local.yaml, the base config, the rules and the events, and in a local.yaml that
    was set aside: an id is never reused, because rules and events refer to it."""
    try:
        nums = [int(data.get("camera_next") or 1) - 1]
    except (TypeError, ValueError):     # hand-edited nonsense: the scans below still keep ids unique
        nums = [0]
    for c in cams + [c for c in (read_base(cfg).get("cameras") or []) if isinstance(c, dict)]:
        m = _CAM_NUM.fullmatch(str(c.get("id") or ""))
        if m:
            nums.append(int(m.group(1)))
    nums += _ids_in_rules(cfg) + _ids_in_events(cfg) + _ids_set_aside(cfg)
    return max(nums) + 1


# ============================================================================ validation
class CameraIn(BaseModel):
    model_config = ConfigDict(extra="forbid")      # an "id" (the server assigns it) is a 422
    name: str
    zone: str
    brand: str
    ip: str = ""
    port: int = 554
    channel: int = 1
    stream: str = "sub"
    user: str = ""
    password: str | None = None
    source: str = ""


class CameraPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    zone: str | None = None
    brand: str | None = None
    ip: str | None = None
    port: int | None = None
    channel: int | None = None
    stream: str | None = None
    user: str | None = None
    password: str | None = None
    source: str | None = None


def _bad(message: str, code: str = "invalid_camera") -> HTTPException:
    return _err(422, code, message)


def _protect(secret: str) -> str:
    try:
        return dpapi.protect(secret)
    except RuntimeError as e:      # not Windows, outside tests
        raise _err(503, "secrets_unavailable", f"Passwords cannot be stored on this system: {e}") from None


def _int(value, default: int) -> int:
    """A number from local.yaml, which may have been edited by hand: anything that is not one gives `default`."""
    try:
        return int(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _address(cam: dict) -> tuple:
    """Where a camera's password is sent: a change here drops the stored password."""
    brand = str(cam.get("brand") or "custom").strip().lower()
    if brand == "custom":
        return brand, str(cam.get("source") or "")
    return brand, str(cam.get("ip") or ""), _int(cam.get("port"), 554)


def _normalise(fields: dict, zones: dict, keep_source: bool = False) -> tuple[dict, str | None, bool]:
    """(camera without id and password_enc, password from a typed URL or None, url had credentials).

    Checks every field.  For brand custom the typed source is split into a template plus user and
    password; for the other brands the URL is built from the template.  422 with a message otherwise.
    keep_source: a PATCH that does not retype a custom camera's stored source keeps it as it is (a camera
    from the config file may play a video file, which the API itself never accepts)."""
    for k in ("name", "zone", "brand", "ip", "user", "password", "source", "stream"):
        v = fields.get(k)
        if isinstance(v, str) and len(v) > CAMERA_FIELD_MAX:
            raise _bad(f"The field {k} is too long (at most {CAMERA_FIELD_MAX} characters).", "field_too_long")
    name = str(fields.get("name") or "").strip()
    if not name:
        raise _bad("A camera needs a name.")
    zone = str(fields.get("zone") or "").strip()
    if zone not in zones:
        raise _bad(f"Unknown zone {zone!r}. Use one of: {', '.join(zones) or '(none configured)'}.", "unknown_zone")
    try:
        target, url_password, had_creds = camera_target(fields, keep_source=keep_source)
    except FieldError as e:
        raise _bad(e.english, e.code) from None
    return {"name": name, "zone": zone, **target}, url_password, had_creds


def _field(code: str, english: str) -> FieldError:
    return FieldError(code, english, english)


def camera_target(fields: dict, keep_source: bool = False) -> tuple[dict, str | None, bool]:
    """Where a camera's stream is, from its fields: ({brand, user, and ip, port, channel, stream, or for brand custom
    source as a template}, the password a typed URL holds or None, whether the URL held credentials).

    The connection test (POST /api/cameras/test) and the save (POST and PATCH /api/cameras, through _normalise) both
    read the fields here, in this order, so the same fields get the same answer from both (docs/INTERFACES.md
    section 3): unknown_brand, invalid_stream, invalid_port, invalid_channel; then for custom single_channel,
    invalid_url, invalid_credentials (a control character in the URL's user info, %0D%0A included),
    credentials_twice, invalid_url, invalid_port (the URL's port is ':0'); for the other brands invalid_ip,
    invalid_port (a ':port' in the address, ':0' among them), and single_channel (Hanwha, VIVOTEK).  FieldError
    otherwise.  The typed user name and password are checked before, by each endpoint (_check_credentials), and a
    text field's length by each.
    keep_source: a PATCH that sends no source, user or password (a null source or password, or the source GET shows,
    sent back, is not sent) keeps a custom camera's stored source unchecked (a camera from the config file may play
    a video file, which the API itself never accepts)."""
    brand = str(fields.get("brand") or "").strip().lower()
    if brand not in BRANDS:
        raise _field("unknown_brand", f"Unknown brand. Use one of: {', '.join(BRANDS)}.")
    stream = fields.get("stream")
    stream = "sub" if stream is None else str(stream)       # "" is no stream, as the URL builder says
    if stream not in ("sub", "main"):
        raise _field("invalid_stream", "stream must be sub or main.")
    port, channel = fields.get("port", 554), fields.get("channel", 1)
    if not isinstance(port, int) or not 1 <= port <= 65535:     # also when the address carries ':port' itself
        raise _field("invalid_port", "port must be between 1 and 65535.")
    if not isinstance(channel, int) or channel < 1:
        raise _field("invalid_channel", "channel starts at 1.")
    user = str(fields.get("user") or "")
    # one stream, no channel: dropping a channel the owner chose would hide a mistake.  Checked before keep_source,
    # like the port and the stream, so a PATCH that sends only {"channel": 2} to a custom camera is refused too
    if brand == "custom" and channel != 1:
        raise _field("single_channel", "A custom URL is a single stream with no channel to choose; enter each NVR "
                                       "channel's own URL.")
    if brand == "custom" and keep_source:
        return {"brand": brand, "source": fields.get("source"), "user": user}, None, False
    if brand == "custom":
        src = str(fields.get("source") or "").strip()
        if not src:
            raise _field("invalid_url", "A custom camera needs its stream URL.")
        try:
            template, url_user, url_password = split_credentials(src)
        except ValueError as e:
            try:        # not a stream URL at all (a file, ftp:): say which ones are
                check_stream_url(src)
            except FieldError as not_stream:
                raise _field("invalid_url", not_stream.english) from None
            raise _field("invalid_url", f"The stream URL cannot be saved: {e}.") from None
        for v in (url_user, url_password):      # %0D%0A in the URL's user info decodes to a line break
            if v is not None and CONTROL_CHARS.search(v):
                raise _field("invalid_credentials", "A user name or password cannot hold line breaks, tabs or other "
                                                    "control characters.")
        had_creds = url_user is not None or url_password is not None
        if had_creds and (fields.get("user") or fields.get("password")):
            raise _field("credentials_twice", "The URL already holds a user name or password: leave the user and "
                                              "password fields empty, or take them out of the URL.")
        try:
            filled = check_stream_url(fill_template(template, "u", "p"))
            url_port = urlsplit(filled).port    # ValueError for a port that is not a number: user:pass taken for a host
        except ValueError:
            raise _field("invalid_url", "source must be an rtsp://, rtsps://, http:// or https:// URL with the "
                                        "camera's address.") from None
        if url_port == 0:       # as a brand's ':0' is: the check before FFmpeg would take it for no port at all
            raise _field("invalid_port", "port must be between 1 and 65535.")
        return ({"brand": brand, "source": template, "user": url_user if url_user is not None else user},
                url_password, had_creds)
    ip, port = host_port(str(fields.get("ip") or ""), port)        # FieldError invalid_ip, invalid_port
    build_rtsp_url(brand, ip, port, user, "x", channel, stream)     # single_channel (Hanwha, VIVOTEK)
    return {"brand": brand, "ip": ip, "port": port, "channel": channel, "stream": stream, "user": user}, None, False


def with_slots(template: str, user: bool, password: bool) -> str:
    """The template with a place for every credential the camera keeps: a stored user name or password the
    URL has no {user} / {password} for would never be sent.  The missing ones go into the user info before
    the host (rtsp://{user}:{password}@host/...), next to any already there."""
    if (not user or USER_PH in template) and (not password or PASSWORD_PH in template):
        return template
    i = template.find("://")
    if i < 0:
        return template
    a0 = i + 3
    end = re.search(r"[/?#]", template[a0:])
    a1 = a0 + end.start() if end else len(template)
    authority = template[a0:a1]
    at = authority.rfind("@")
    info, host = (authority[:at], authority[at + 1:]) if at >= 0 else ("", authority)
    u, sep, p = info.partition(":")
    if user and USER_PH not in template:
        u = USER_PH
    if password and PASSWORD_PH not in template:
        sep, p = ":", PASSWORD_PH
    info = u + sep + p
    return template[:a0] + (info + "@" if info else "") + host + template[a1:]


def _zones(cfg: dict) -> dict:
    z = effective(cfg).get("zones") or {}
    return z if isinstance(z, dict) else {}


def _writable_cfg(request: Request) -> dict:
    rt = current(request.app)
    if rt is None:
        raise _err(503, "starting", "SayGuard is starting.", {"Retry-After": "2"})
    if site_mode(rt.cfg):
        raise _err(409, "site_mode", "In warehouse mode the cameras are calibrated on the floor plan, so they "
                   "are managed in the configuration file, not here.")
    if not saves_settings(rt.cfg):
        raise SettingsOff()
    return rt.cfg


def _apply(request: Request, change) -> None:
    """rebuild(), with its reason (already without folders of this PC) turned into the HTTP answer."""
    reason = rebuild(request.app, change)
    if reason is None:
        return
    text = str(reason)
    if isinstance(reason, RebuildRefused):
        raise _err(503, "rebuilding", text, {"Retry-After": "2"})
    if isinstance(reason, BuildBroken):
        raise _err(503, "rebuild_failed", f"The change was not applied, and SayGuard cannot build its pipeline "
                                          f"even from the base configuration: {text}")
    raise _err(422, "not_applied", f"The change was not applied: {text}")


# ============================================================================ endpoints
@router.get("")
def list_cameras(request: Request) -> list[dict]:
    rt = current(request.app)
    if rt is None:
        raise _err(503, "starting", "SayGuard is starting.", {"Retry-After": "2"})
    return [public_camera(c) for c in saved_cameras(rt.cfg)]


def _new_camera(fields: dict, cfg: dict, zones: dict) -> dict:
    """A camera to add, from POST /api/cameras' fields: every field checked (422 with its code otherwise), the password
    protected, no id yet.  The one check of POST /api/cameras and of POST /api/cameras/batch (B9)."""
    _check_credentials(fields.get("user"), fields.get("password"))
    if fields["brand"].strip().lower() != "custom" and fields["source"].strip():
        raise _bad("source is only for brand custom; the other brands build the URL from ip, port and channel.")
    cam, url_password, had_creds = _normalise(fields, zones)
    _check_camera_name(cam["name"], cfg)
    password = url_password if had_creds else fields.get("password")
    if cam["brand"] == "custom":
        cam["source"] = with_slots(cam["source"], bool(cam["user"]), bool(password))
    if password:
        cam["password_enc"] = _protect(password)
    return cam


def _add(request: Request, cfg: dict, new: list[dict]) -> list[dict]:
    """Append the cameras with the next ids, in one rebuild; the cameras as saved."""
    added: list[dict] = []

    def change(data: dict) -> None:
        cams = _editable_list(data, cfg)
        n = _next_number(data, cfg, cams)
        added[:] = [{"id": f"cam{n + i:02d}", **cam} for i, cam in enumerate(new)]
        cams += added
        data["cameras"], data["camera_next"] = cams, n + len(new)

    _apply(request, change)
    for cam in added:
        log.info("camera %s added (%s)", cam["id"], redact(source_for(cam) or ""))
    return added


@router.post("", status_code=201)
def add_camera(body: CameraIn, request: Request) -> dict:
    cfg = _writable_cfg(request)
    return public_camera(_add(request, cfg, [_new_camera(body.model_dump(), cfg, _zones(cfg))])[0])


BATCH_MAX = 64      # cameras one POST /api/cameras/batch adds: an NVR scan lists at most 64 channels


class CameraBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cameras: list[CameraIn] = Field(min_length=1, max_length=BATCH_MAX)


@router.post("/batch", status_code=201)
def add_cameras(body: CameraBatchIn, request: Request) -> dict:
    """Several cameras at once (B9, #36: the NVR channels the owner ticked): each checked as POST /api/cameras checks
    one, all saved or none (422 with the first refused camera's code, its message saying which one), one rebuild."""
    cfg = _writable_cfg(request)
    zones = _zones(cfg)
    new = []
    for i, cam in enumerate(body.cameras, start=1):
        try:
            new.append(_new_camera(cam.model_dump(), cfg, zones))
        except HTTPException as e:
            if isinstance(e.detail, dict) and "message" in e.detail:
                e.detail = {**e.detail, "message": f"Camera {i}: {e.detail['message']}"}
            raise
    return {"cameras": [public_camera(c) for c in _add(request, cfg, new)]}


@router.patch("/{cam_id}")
def patch_camera(cam_id: str, body: CameraPatch, request: Request) -> dict:
    cfg = _writable_cfg(request)
    patch = body.model_dump(exclude_unset=True)
    for k in ("password", "source"):
        if k in patch and patch[k] is None:
            del patch[k]            # null is "not given": the stored value stays (only "" clears a password)
    for k in ("name", "zone", "brand", "ip", "port", "channel", "stream", "user", "source"):
        if k in patch and patch[k] is None:
            raise _bad(f"{k} cannot be null.")
    # what this request types; a user name stored before B6 is not checked again, so a rename still works
    _check_credentials(patch.get("user"), patch.get("password"))
    if "name" in patch:
        # only a new name: the dashboard's row sends the name back with every move or password, and a camera saved
        # before B12 must stay editable.  An unknown camera is left to change() below (404 unknown_camera)
        stored = next((str(c.get("name") or "") for c in saved_cameras(cfg) if c.get("id") == cam_id), None)
        if stored is not None and str(patch["name"]).strip() != stored.strip():
            _check_camera_name(str(patch["name"]).strip(), cfg)
    zones = _zones(cfg)
    result: dict = {}
    # the source GET /api/cameras shows for this camera now (a config-file URL is shown masked), so a client
    # that sends it back unchanged is not taken to have retyped it
    shown = next((public_camera(c)["source"] for c in saved_cameras(cfg) if c.get("id") == cam_id), None)

    def change(data: dict) -> None:
        cams = _editable_list(data, cfg)
        idx = next((i for i, c in enumerate(cams) if c.get("id") == cam_id), None)
        if idx is None:
            raise _err(404, "unknown_camera", f"There is no camera {cam_id}.")
        old = cams[idx]
        fields = {k: v for k, v in public_camera(old).items() if k in CameraPatch.model_fields}
        old_brand = fields["brand"]
        if old_brand == "custom":
            fields["source"] = old.get("source")
        if "source" in patch:
            if str(patch.get("brand", old_brand)).strip().lower() != "custom":
                raise _bad("source is only for brand custom; the other brands build the URL from ip, port and "
                           "channel.")
            sent = str(patch["source"]).strip()
            # what GET returned (the template, or a config-file URL with its credentials masked) sent back as is
            if sent and sent in (str(old.get("source") or ""), public_camera(old)["source"] or "", shown or ""):
                del patch["source"]         # GET's own template sent back: nothing retyped, the user name stays
                fields["source"] = old.get("source")
            else:
                fields["user"] = ""         # a retyped URL brings its own user name, or takes it from the patch
        fields.update({k: v for k, v in patch.items() if k != "password"})
        if str(fields["brand"]).strip().lower() == "custom":
            # a custom camera's URL has no channel, port field or stream: what is stored for them (a brand's, for a
            # camera becoming custom, or a hand-edited local.yaml) is not checked, so it never blocks a rename; only
            # what the patch itself sends is (camera_target refuses a channel other than 1)
            for k, default in (("channel", 1), ("port", 554), ("stream", "sub")):
                if k not in patch:
                    fields[k] = default
        typed_pw = patch.get("password")
        # a custom camera's stored source is only checked again when it, or what goes into it, changes
        keep = (str(fields["brand"]).strip().lower() == "custom" == old_brand and fields["source"] is not None
                and not {"source", "user", "password"} & patch.keys())
        cam, url_password, had_creds = _normalise({**fields, "password": typed_pw}, zones, keep_source=keep)
        moved = _address(cam) != _address(old)
        new = {"id": cam_id, **cam}
        if had_creds and url_password is not None:
            new_pw = url_password       # the retyped URL brings its own password
        elif had_creds and moved:
            new_pw = ""                 # a user name only, for a new address: the old password never goes there
        elif "password" in patch:
            new_pw = typed_pw or ""
        elif moved:
            new_pw = ""             # a new address never gets the old password
        else:
            new_pw = None           # keep the stored one
        if new_pw is None:
            if old.get("password_enc"):
                new["password_enc"] = old["password_enc"]
        elif new_pw:
            new["password_enc"] = _protect(new_pw)
        if new["brand"] == "custom" and not keep:
            new["source"] = with_slots(new["source"], bool(new.get("user")), bool(new.get("password_enc")))
        for k, v in old.items():    # keys this version does not know (a later task's) are kept
            if k not in new and k not in CameraPatch.model_fields and k not in ("password_enc", "id"):
                new[k] = v
        cams[idx] = new
        data["cameras"] = cams
        data["camera_next"] = _next_number(data, cfg, cams)
        result.update(new)

    _apply(request, change)
    log.info("camera %s changed (%s)", cam_id, redact(source_for(result) or ""))
    return public_camera(result)


@router.delete("/{cam_id}")
def delete_camera(cam_id: str, request: Request) -> dict:
    cfg = _writable_cfg(request)

    def change(data: dict) -> None:
        cams = _editable_list(data, cfg)
        keep = [c for c in cams if c.get("id") != cam_id]
        if len(keep) == len(cams):
            raise _err(404, "unknown_camera", f"There is no camera {cam_id}.")
        data["camera_next"] = _next_number(data, cfg, cams)
        data["cameras"] = keep

    _apply(request, change)
    log.info("camera %s deleted", cam_id)
    return {"ok": True, "id": cam_id}


@router.post("/local-copy")
def use_local_copies(request: Request) -> dict:
    """B16 (#53): the owner's one click when the cable to the cameras is down.  Every camera with a local copy (the
    camera field `local_copy`, a video file on this PC with the same footage) whose stream delivers nothing reads that
    file instead, until its stream delivers again (sources.VideoSource.use_local_copy).  Changes no setting, so it
    works on any config; a write all the same (a session or a write key).  Answers camera ids only, never a path:
    {"local": [reading the copy now], "delivering": [stream still delivering, left alone], "missing": [copy not
    found on this PC]}."""
    rt = current(request.app)
    if rt is None:
        raise _err(503, "starting", "SayGuard is starting.", {"Retry-After": "2"})
    out: dict[str, list[str]] = {"local": [], "delivering": [], "missing": []}
    for cam_id, st in (getattr(rt.pipe, "states", None) or {}).items():
        src = getattr(st, "source", None)
        path = getattr(src, "local_copy", None)
        if not path or not callable(getattr(src, "use_local_copy", None)):
            continue
        if not Path(path).is_file():
            out["missing"].append(cam_id)
        elif src.use_local_copy():
            out["local"].append(cam_id)
        else:
            out["delivering"].append(cam_id)
    if out["local"]:
        log.info("local copies in use: %s", ", ".join(out["local"]))
    return out


# ---------------------------------------------------------------- zone names (B12, #39)
# PATCH /api/zones/{id} {zh?, en?} renames a zone: the names go to local.yaml's `zones`, merged over the base config's,
# and the pipeline is rebuilt (a rebuilding write), so the rule parser and the speech model's words take the new names
# and config_id changes, which makes open dashboards redraw.  Zones are not added or removed here: a camera is pointed
# at a zone with PATCH /api/cameras/{id} {zone}.  Warehouse mode answers 409 site_mode (its zones are floor-plan
# polygons, kept in the configuration file like its cameras).
zones_router = APIRouter(prefix="/api/zones")
ZONE_NAME_MIN, ZONE_NAME_MAX = 2, 40      # one character ("A", "門") would match far too many spoken sentences


class ZonePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    zh: str | None = None
    en: str | None = None


def _zone_clash(zone_id: str, zones: dict, new_names: list[str]) -> str | None:
    """Another zone that the rule parser would mix up with `zone_id` because of one of its new names: one whose id or
    name the parser finds in the new name, or one in whose id or name it finds the new name.  The parser's own matching
    decides (traditional and simplified, full-width, spaces, a trailing 區 left out, a name inside a longer one: 大門 in
    大門區), so a spoken rule about one zone never quietly covers both.  Only the new names are checked: the zone's id
    and a name that is not changed stay as they are (aisle_1 next to aisle_10 must still be renamable)."""
    from .rules.parser import extract, name_in

    for n in new_names:
        found = set(extract(n, [], zones).zones) - {zone_id}
        if found:
            return sorted(found)[0]
        for zid, z in zones.items():
            if zid == zone_id or not isinstance(z, dict):
                continue
            if any(o and name_in(n, str(o)) for o in (zid, z.get("zh"), z.get("en"))):
                return str(zid)
    return None


def _plain_word(new_names: list[str]) -> str | None:
    """The first plain rule sentence (sayguard.shifts.PLAIN_RULES: no place in it) in which the parser would find one of
    these new zone names, or None.  A zone name found there ("in" in "within", "hat" in "hard hat", 安全 in 安全帽) would
    put that zone into nearly every spoken rule."""
    from .rules.parser import name_in
    from .shifts import PLAIN_RULES

    return next((s for s in PLAIN_RULES for n in new_names if name_in(n, s)), None)


def _rule_words(name: str, zones: dict) -> str:
    """What the rule parser reads out of a zone name besides the zone itself, as "type no_helmet, severity low", or ""
    (B12).  It reads the rule's kind, a count, a duration and the severity from the whole sentence, zone names included:
    「安全帽倉庫」 would make every rule about the zone a hard-hat rule and 「記錄室」 would only log its alarms.  Objects
    are looked for outside zone names, so 「堆高機停放區」 says nothing here.  A name that only raises the severity
    (「危險區」, 「緊急出口」, "Danger Zone": high) is let through (review round 11): its alarms only get louder, the card
    shows the severity, and such names are common."""
    from .rules.parser import extract

    ev = extract(name, [], zones)
    found = (("type", ev.type), ("count", ev.threshold), ("duration", ev.min_duration_s),
             ("severity", ev.severity if ev.severity != "high" else None))
    return ", ".join(f"{k} {v}" for k, v in found if v is not None)


def _check_camera_name(name: str, cfg: dict) -> None:
    """B12: the rule parser blanks camera names out before it looks for shift names, so a camera whose name is found
    inside a shift's name ("Night" next to "Night shift", 夜班) would swallow every spoken shift: 422."""
    from .rules.parser import name_in
    from .shifts import shifts_of

    for s in shifts_of(cfg):
        sname = next((str(n) for n in s["name"].values() if name and name_in(name, str(n))), None)
        if sname is not None:
            raise _bad(f"This name is found in the shift name {sname!r}: a spoken 「{sname}」 would name this camera "
                       f"instead of the shift.", "camera_name_is_shift")


def _zone_name(lang: str, value: str) -> str:
    v = value.strip()
    if CONTROL_CHARS.search(v):
        raise _bad(f"The {lang} name has a control character.", "invalid_zone_name")
    if re.search("[\ud800-\udfff]", v):          # a lone UTF-16 half (review round 14): 422, not a 500
        raise _bad(f"The {lang} name has a broken character.", "invalid_zone_name")
    if not ZONE_NAME_MIN <= len(v) <= ZONE_NAME_MAX:
        raise _bad(f"A zone name is {ZONE_NAME_MIN} to {ZONE_NAME_MAX} characters.", "invalid_zone_name")
    return v


@zones_router.patch("/{zone_id}")
def patch_zone(zone_id: str, body: ZonePatch, request: Request) -> dict:
    rt = current(request.app)
    if rt is None:
        raise _err(503, "starting", "SayGuard is starting.", {"Retry-After": "2"})
    if site_mode(rt.cfg):
        raise _err(409, "site_mode", "In warehouse mode the zones are drawn on the floor plan, so they are managed "
                                     "in the configuration file, not here.")
    if not saves_settings(rt.cfg):
        raise SettingsOff()
    cfg = rt.cfg
    names = {k: _zone_name(k, v) for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if not names:
        raise _bad("Send a new zh or en name.", "invalid_zone_name")
    current_names = _zones(cfg).get(zone_id)
    if isinstance(current_names, dict) and all(current_names.get(k) == v for k, v in names.items()):
        # the names it already has: nothing to save, and no rebuild (every camera would reconnect)
        return {"id": zone_id, **{k: v for k, v in current_names.items() if k in ("zh", "en")}}
    result: dict = {}

    def change(data: dict) -> None:
        local = data.get("zones") if isinstance(data.get("zones"), dict) else {}
        base = read_base(cfg).get("zones")
        # a hand-edited entry that is not a mapping ({yard: "Yard2"}) is not taken over the base zone; the rename below
        # replaces it
        usable = {k: v for k, v in local.items() if isinstance(v, dict)}
        zones = merge_local({"zones": base if isinstance(base, dict) else {}}, {"zones": usable})["zones"]
        if zone_id not in zones or not isinstance(zones[zone_id], dict):
            raise _err(404, "unknown_zone", f"There is no zone {zone_id}.")
        renamed = {**zones, zone_id: {**zones[zone_id], **names}}
        # only what changes is checked: a name sent back as it is stays, whatever it is (and the id never changes)
        new_names = [v for k, v in names.items() if zones[zone_id].get(k) != v]
        clash = _zone_clash(zone_id, renamed, new_names)
        if clash is not None:
            other = renamed[clash]
            called = " / ".join(str(other.get(k)) for k in ("zh", "en") if other.get(k)) or clash
            raise _bad(f"A spoken rule could not tell this name from zone {clash} ({called}).", "duplicate_zone_name")
        plain = _plain_word(new_names)
        if plain is not None:
            raise _bad(f"This name is found in ordinary rule sentences such as {plain!r}, so nearly every spoken rule "
                       f"would cover this zone.", "invalid_zone_name")
        from .rules.parser import name_in, names_a_time, names_overlap
        from .shifts import shifts_of
        # the parser reads clock times and words such as 夜間 or "after hours" from the whole sentence, zone names
        # included: 「夜間停車場」 would give every rule about this zone a night window
        # (also as said after "at": "at Night Store" holds "at night", review round 12)
        timed = next((z for z in new_names if names_a_time(z) or names_a_time(f"at {z}")), None)
        if timed is not None:
            raise _bad(f"The name {timed!r} carries a time ({timed}) that every spoken rule about this zone would take "
                       f"as its time window.", "invalid_zone_name")
        worded = next(((z, w) for z in new_names if (w := _rule_words(z, renamed))), None)
        if worded is not None:
            raise _bad(f"The name {worded[0]!r} holds words a spoken rule reads as what to watch for ({worded[1]}), so "
                       f"every spoken rule about this zone would change.", "invalid_zone_name")
        # a camera's name and a zone's name in one sentence: the rule would scope to that camera AND this zone, which
        # cover nothing together when the camera sits in another zone
        cam = next((c for c in saved_cameras(cfg) for z in new_names
                    if c.get("name") and c.get("zone") != zone_id and names_overlap(z, str(c["name"]))), None)
        if cam is not None:
            raise _bad(f"A spoken rule could not tell this name from camera {cam.get('id')} ({cam.get('name')}).",
                       "duplicate_zone_name")
        # shift names are looked for only outside zone names: a zone called 夜班區 would take every spoken 夜班
        # (only this direction: a zone 夜班休息區 next to the shift 夜班 is fine, 夜班區 is not, as its trailing 區 is optional)
        for s in shifts_of(cfg):
            sname = next((str(n) for n in s["name"].values() for z in new_names if name_in(z, str(n))), None)
            if sname is not None:
                raise _bad(f"This name overlaps the shift {sname!r}: a spoken 「{sname}」 would name this zone instead "
                           f"of the shift.", "zone_name_is_shift")
        entry = dict(local.get(zone_id)) if isinstance(local.get(zone_id), dict) else {}
        entry.update(names)
        local[zone_id] = entry
        data["zones"] = local
        result.update({"id": zone_id, **{k: v for k, v in renamed[zone_id].items() if k in ("zh", "en")}})

    _apply(request, change)
    log.info("zone %s renamed", zone_id)
    return result


# ---------------------------------------------------------------- probes (moved here from server.py)
# One camera test or NVR scan at a time, for the whole process: OpenCV opens one FFmpeg stream at a time, so a
# second probe would queue behind the first and both would hold up the cameras that are reconnecting.  A probe
# that finds the lock taken answers 409 probe_busy at once.
_probe_lock = threading.Lock()


class _ProbeBusy(Exception):
    pass


def _probing(fn, *args, **kwargs):
    """fn(*args, **kwargs) holding the probe lock, or _ProbeBusy at once.  Runs in a worker thread."""
    if not _probe_lock.acquire(blocking=False):
        raise _ProbeBusy
    try:
        return fn(*args, **kwargs)
    finally:
        _probe_lock.release()


def _busy() -> HTTPException:
    return _err(409, "probe_busy", "Another camera test or NVR scan is running; try again when it has finished.")


def _field_error(e: ValueError) -> HTTPException:
    """422 {code, message} for camera fields that make no URL (cctv.FieldError), as the dialog shows them."""
    return _err(422, getattr(e, "code", "invalid_camera"), getattr(e, "english", None) or str(e))


def _blur(request: Request) -> bool:
    """Whether the dashboard blurs faces now: then a test's thumbnail is pixelated too."""
    rt = current(request.app)
    return bool(getattr(getattr(rt, "pipe", None), "blur", True))


class CameraTestIn(BaseModel):
    brand: str = "hikvision"
    ip: str
    port: int = 554
    user: str = ""
    password: str = ""
    channel: int = 1
    stream: str = "sub"
    custom_url: str = ""


class NvrScanIn(BaseModel):
    brand: str = "hikvision"
    ip: str
    port: int = 554
    user: str = ""
    password: str = ""
    max_channels: int = Field(NVR_MAX_CHANNELS, ge=1, le=64)


def _check_camera_fields(*values: str) -> None:
    """422 field_too_long for an over-long text field.  Checked before anything parses the value, and the
    answer never repeats it (it may be a password)."""
    if any(len(v) > CAMERA_FIELD_MAX for v in values):
        raise _err(422, "field_too_long", f"A field is too long (at most {CAMERA_FIELD_MAX} characters).")


def _check_credentials(user, password) -> None:
    """422 invalid_credentials for a line break, Tab or other control character in a user name or password: no
    camera uses one, and in the connection check's Digest header (or FFmpeg's) it would start a header of the
    caller's choosing on whatever host the test is pointed at."""
    for v in (user, password):
        if isinstance(v, str) and CONTROL_CHARS.search(v):
            raise _err(422, "invalid_credentials", "A user name or password cannot hold line breaks, tabs or other "
                                                   "control characters.")


def _probe_redacted(url: str, blur: bool = True) -> dict:
    """Probe one camera; everything returned goes to the browser, so no text in it carries
    credentials (rtsp://user:pass@ or XMEye's /user=..&password=..), and the thumbnail is pixelated while the
    dashboard blurs faces.  Runs in the threadpool, so neither the probe nor the redaction holds up the event
    loop."""
    res = probe_camera_connection(url, PROBE_TIMEOUT_S, blur=blur)
    res = {k: redact(v) if isinstance(v, str) and k != "snapshot_jpeg_b64" else v
           for k, v in res.items()}
    res["rtsp_url"] = redact(url)
    return res


@router.get("/templates")
async def camera_templates():
    return list(CAMERA_TEMPLATES.values())


@router.post("/test")
async def camera_test(body: CameraTestIn, request: Request):
    # the same checks, in the same order, as POST /api/cameras (add_camera, _normalise): a test that works is a
    # save that works, and a field a save refuses is refused here with the same code
    _check_credentials(body.user, body.password)
    _check_camera_fields(body.brand, body.ip, body.user, body.password, body.stream, body.custom_url)
    try:
        url = _probe_url(body)
    except ValueError as e:      # FieldError: e.g. Hanwha channel != 1, a file: URL
        raise _field_error(e) from None
    try:
        return await run_in_threadpool(_probing, _probe_redacted, url, _blur(request))
    except _ProbeBusy:
        raise _busy() from None


def _probe_url(body: CameraTestIn) -> str:
    """Exactly the URL a camera saved from these fields opens (source_for of what add_camera stores).  Custom (or
    any custom_url): one whole URL, from custom_url or the address field, rtsp(s)/http(s) only (FFmpeg would also
    open local files and file:/concat:); credentials split out of it, or the typed ones, filled in percent-encoded.
    FieldError for anything POST /api/cameras refuses, with its code (camera_target)."""
    custom = body.brand.strip().lower() == "custom" or bool(body.custom_url.strip())
    fields = {"brand": "custom" if custom else body.brand, "ip": body.ip, "port": body.port,
              "channel": body.channel, "stream": body.stream, "user": body.user, "password": body.password,
              "source": (body.custom_url.strip() or body.ip) if custom else ""}
    target, url_password, had_creds = camera_target(fields)
    user = target["user"]
    password = url_password if had_creds else body.password
    if custom:
        return fill_template(with_slots(target["source"], bool(user), bool(password)), user, password or "")
    return build_rtsp_url(target["brand"], target["ip"], target["port"], user, password, target["channel"],
                          target["stream"])


@router.post("/nvr-channels")
async def nvr_channels(body: NvrScanIn, request: Request):
    """B9 (#36): the login checked once, then the channels and their thumbnails (cctv.scan_nvr).  200 with
    {"ok": false, code} when the scan stopped (a wrong password among them), {"ok": true, channels} otherwise."""
    _check_camera_fields(body.brand, body.ip, body.user, body.password)
    _check_credentials(body.user, body.password)
    try:
        # each "url" is redacted by scan_nvr, and its other texts are fixed English
        return await run_in_threadpool(_probing, scan_nvr, body.brand, body.ip, body.port, body.user,
                                       body.password, body.max_channels, blur=_blur(request))
    except ValueError as e:
        raise _field_error(e) from None
    except _ProbeBusy:
        raise _busy() from None


class OnvifStreamIn(BaseModel):
    xaddr: str
    user: str = ""
    password: str = ""


@router.post("/onvif-discover")
async def onvif_discover():
    """B15 (#43): one WS-Discovery Probe, answers collected for a few seconds (onvif.discover).  Sends no
    credentials; holds the probe lock, so it never runs alongside a camera test or an NVR scan."""
    try:
        return await run_in_threadpool(_probing, onvif.discover)
    except _ProbeBusy:
        raise _busy() from None


@router.post("/onvif-stream")
async def onvif_stream(body: OnvifStreamIn):
    """B15 (#43): the lowest-resolution ONVIF stream of the device at `xaddr` (an IP address the owner picked from
    the discovery list); the credentials go to that device only, and at most once before they are known to be right
    (onvif.stream_uri).  200 {"ok": true, uri, ...} or {"ok": false, code}; 422 invalid_xaddr and the field codes."""
    _check_camera_fields(body.xaddr, body.user, body.password)
    _check_credentials(body.user, body.password)
    try:
        onvif.check_xaddr(body.xaddr)
        return await run_in_threadpool(_probing, onvif.stream_uri, body.xaddr, body.user, body.password)
    except ValueError as e:      # FieldError invalid_xaddr
        raise _field_error(e) from None
    except _ProbeBusy:
        raise _busy() from None


@router.post("/{cam_id}/test")
def saved_camera_test(cam_id: str, request: Request) -> dict:
    """Probe exactly the stored address of a saved camera, with its stored password."""
    rt = current(request.app)
    if rt is None:
        raise _err(503, "starting", "SayGuard is starting.", {"Retry-After": "2"})
    cam = next((c for c in saved_cameras(rt.cfg) if c.get("id") == cam_id), None)
    if cam is None:
        raise _err(404, "unknown_camera", f"There is no camera {cam_id}.")
    if cam.get("password_enc") and _decrypt(cam) is None:
        raise _err(409, "needs_password", "The stored password cannot be read on this PC: enter it again.")
    try:
        url = source_for(cam)
    except ValueError as e:     # FieldError: its code and English message, as the other camera endpoints answer
        raise _field_error(e) from None
    if not isinstance(url, str) or not is_network(url):
        raise _bad("Only network cameras (rtsp://, http://) can be tested.", "not_network")
    try:
        check_stream_url(url)
    except ValueError:
        raise _bad("Only rtsp://, rtsps://, http:// and https:// addresses are opened.", "invalid_url") from None
    try:
        return _probing(_probe_redacted, url, _blur(request))
    except _ProbeBusy:
        raise _busy() from None


# ============================================================================ write gate
# Every write that calls rebuild(), and only those: they take no shared hold, rebuild() takes the gate
# exclusively.  A package that adds a write calling rebuild() adds its (method, path) here in the same PR.
REBUILDING_WRITES = [
    ("POST", re.compile(r"/api/cameras/?")),
    ("POST", re.compile(r"/api/cameras/batch/?")),         # B9: the NVR channels ticked, in one rebuild
    ("PATCH", re.compile(r"/api/cameras/[^/]+/?")),
    ("DELETE", re.compile(r"/api/cameras/[^/]+/?")),
    ("PATCH", re.compile(r"/api/zones/[^/]+/?")),          # B12: zone names
]
# writes that change no state: no hold at all, so they keep working during a rebuild
NO_HOLD_WRITES = [re.compile(p) for p in (
    r"/api/rules/parse", r"/api/report", r"/api/asr",
    r"/api/cameras/test", r"/api/cameras/[^/]+/test", r"/api/cameras/nvr-channels",
    r"/api/cameras/onvif-discover", r"/api/cameras/onvif-stream",
    r"/api/notify/test",
)]
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_shared_hold: contextvars.ContextVar[bool] = contextvars.ContextVar("sayguard_write_hold", default=False)


def takes_shared_hold(method: str, path: str) -> bool:
    if method.upper() not in WRITE_METHODS or not path.startswith("/api/"):
        return False
    if any(m == method.upper() and p.fullmatch(path) for m, p in REBUILDING_WRITES):
        return False
    return not any(p.fullmatch(path) for p in NO_HOLD_WRITES)


class WriteGate:
    """Shared holds for ordinary writes, an exclusive one for rebuild().  Once a rebuild wants the gate, new
    shared holds are refused at once (503), so a stream of writes cannot starve it."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._shared = 0
        self._exclusive = False

    def try_shared(self) -> bool:
        with self._cond:
            if self._exclusive:
                return False
            self._shared += 1
            return True

    def release_shared(self) -> None:
        with self._cond:
            self._shared -= 1
            self._cond.notify_all()

    def acquire_exclusive(self, timeout: float) -> bool:
        with self._cond:
            self._exclusive = True
            if self._cond.wait_for(lambda: self._shared == 0, timeout):
                return True
            self._exclusive = False
            return False

    def release_exclusive(self) -> None:
        with self._cond:
            self._exclusive = False
            self._cond.notify_all()

    @property
    def busy(self) -> bool:
        return self._exclusive


class WriteGateMiddleware:
    """Plain ASGI: every state-changing write under /api/ holds the gate shared while it runs."""

    def __init__(self, app, gate: WriteGate):
        self.app, self.gate = app, gate

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not takes_shared_hold(scope.get("method", "GET"), scope.get("path", "")):
            return await self.app(scope, receive, send)
        if not self.gate.try_shared():
            resp = JSONResponse({"detail": {"code": "rebuilding", "message": "The camera list is being applied; "
                                            "try again in a moment."}}, status_code=503, headers={"Retry-After": "2"})
            return await resp(scope, receive, send)
        token = _shared_hold.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            _shared_hold.reset(token)
            self.gate.release_shared()


# ============================================================================ rebuild
class RebuildRefused(str):
    """A reason rebuild() did not start at all (shutting down, or other writes did not finish): the request
    may be tried again.  Still a str, so rebuild() keeps returning "the reason" or None."""


def _why(e: BaseException) -> str:
    """The reason a build failed, without URL credentials and not cut: this is what the log gets, paths
    included, for the owner at this PC.  What rebuild() returns and keeps in config_error is _public(_why(e))."""
    return redact(f"{type(e).__name__}: {e}")


REASON_CHARS = 300      # the most of one error a reason shows; the fixed words around it are not cut


def _public(text: str) -> str:
    """One error, as rebuild() returns it and config_state shows it: both can be read over the LAN, so files
    are named but no folders of this PC (docs/INTERFACES.md, section 6).  Scrubbed before it is cut, so a cut
    never leaves part of a folder name looking like a file name (codes.scrub_paths).  Each error is cut on its
    own, before the words that join them ("; running on the base configuration"), so those always show."""
    return codes.scrub_paths(text)[:REASON_CHARS]


def _stop_quietly(pipe) -> None:
    try:
        pipe.stop()
    except Exception:
        log.exception("stopping a pipeline failed")


def rebuild(app, change) -> str | None:
    """Apply change (a function editing the saved settings, passed to update_local) and replace the running
    pipeline.  None on success, or the reason the change was not applied, ready to answer with: no URL
    credentials and no folders of this PC (_public; the log has the whole text).  Blocks: call it from a
    plain def endpoint or run_in_threadpool.  Exceptions raised by change() (404, 422 ...) come through unchanged,
    before anything was stopped."""
    if _shared_hold.get():
        raise RuntimeError("rebuild() called by a write that holds the write gate: add its path to "
                           "REBUILDING_WRITES in sayguard/cameras.py")
    state = app.state
    if getattr(state, "stopping", False):
        return RebuildRefused("SayGuard is shutting down.")
    # a second camera write waits for the rebuild in progress, but not for ever: a hung build must not
    # hold a worker thread per request until the threadpool (and with it /api/state) runs dry
    if not state.rebuild_lock.acquire(timeout=GATE_WAIT_S):
        return RebuildRefused("Another change is still being applied; try again in a moment.")
    try:
        if getattr(state, "stopping", False):
            return RebuildRefused("SayGuard is shutting down.")
        if not state.write_gate.acquire_exclusive(GATE_WAIT_S):
            return RebuildRefused("Other changes are still being saved; try again in a moment.")
        try:
            if getattr(state, "stopping", False):         # shutdown began while running writes finished
                return RebuildRefused("SayGuard is shutting down.")
            return _rebuild_locked(app, change)
        finally:
            state.write_gate.release_exclusive()
    finally:
        state.rebuild_lock.release()


class BuildBroken(str):
    """Not even the base configuration builds (a missing weights file, a broken install): not the owner's
    change, so 503 rather than 422."""


class _Stopping(Exception):
    """Shutdown began while a pipeline was being built."""


class _Lent:
    """Stands in, in the old pipeline, for a camera reader the rebuild took out of it: the old pipeline can
    still read from it until it is stopped, but its stop() no longer stops the reader."""

    def __init__(self, src):
        self._src = src

    def __getattr__(self, name):
        return getattr(self._src, name)

    def stop(self) -> None:
        pass


def _lend_readers(old_pipe) -> dict:
    """Take the camera readers out of the old pipeline before it is stopped.  A camera whose source (address and
    password) did not change keeps its reader in the new pipeline: no reconnect gap, no second open queued
    behind OpenCV's FFmpeg open lock (a camera that cannot be opened holds it for the open timeout), and its
    outage state stays with it.  Synced file groups (warehouse mode) are never rebuilt and stay where they are."""
    pool = {}
    for cam_id, st in (getattr(old_pipe, "states", None) or {}).items():
        src = st.source
        if callable(getattr(src, "rebind", None)):
            pool[cam_id] = src
            st.source = _Lent(src)
    return pool


def _take_readers(pool: dict, pipe) -> dict:
    """Put pooled readers into the new pipeline where the camera has the same id and opens the same source; the
    new pipeline's own reader for it was never started and is dropped.  Returns the readers taken."""
    taken = {}
    report = getattr(pipe, "_on_source_status_change", None)
    for cam_id, st in (getattr(pipe, "states", None) or {}).items():
        src = pool.get(cam_id)
        # a reader whose thread died is not handed on: the new pipeline's own reader starts afresh
        if src is not None and src.source == st.source.source and not getattr(src, "dead", False):
            del pool[cam_id]
            src.rebind(report)
            st.source = src
            taken[cam_id] = src
    return taken


def _give_back(pipe, taken: dict, pool: dict) -> None:
    """A pipeline that took readers did not start: they go back to the pool before it is stopped."""
    for cam_id, src in taken.items():
        st = pipe.states.get(cam_id)
        if st is not None and st.source is src:
            st.source = _Lent(src)
        pool[cam_id] = src


def _stop_readers(pool: dict) -> None:
    for src in pool.values():
        try:
            src.stop()
        except Exception:
            log.exception("stopping a camera reader failed")
    pool.clear()


def _build_and_start(app, rt, use_local: bool, error: str | None, pool: dict) -> None:
    """Build, start and install one pipeline, keeping the pooled readers of unchanged cameras; a pipeline that was
    built is never left running unowned, and a reader it took goes back to the pool if it does not start."""
    cfg, pipe = load_and_build(rt.config_path, rt.overrides, use_local=use_local)
    if getattr(app.state, "stopping", False):     # shutdown began while building: never leave it running
        _stop_quietly(pipe)
        raise _Stopping()
    taken = _take_readers(pool, pipe)
    _stop_readers(pool)             # the cameras this pipeline does not keep: let go before its new readers open
    _carry_outages(rt.pipe, pipe, taken)
    try:
        pipe.start()
        if getattr(app.state, "stopping", False):
            raise _Stopping()
        _install(app, rt, cfg, pipe, error or cfg.get("_local_error"))
    except BaseException:
        _give_back(pipe, taken, pool)
        _stop_quietly(pipe)
        raise


def _carry_outages(old_pipe, new_pipe, taken: dict) -> None:
    """A camera with a new reader whose outage the old pipeline's reader reported stays "reported", so the new
    reader's next report is the recovery.  (A camera that kept its reader keeps its state anyway.)  Since B7 that
    only paces the readers' reports, which wake the offline watch: whether an outage is recorded, and its recovery,
    is decided by the events table, within a process and across a restart (docs/INTERFACES.md section 10)."""
    old_states = getattr(old_pipe, "states", None) or {}
    for cam_id, st in (getattr(new_pipe, "states", None) or {}).items():
        old = old_states.get(cam_id)
        if cam_id in taken or old is None:
            continue
        if getattr(old.source, "reported_off", False) and hasattr(st.source, "carry_offline"):
            st.source.carry_offline()


def _rebuild_locked(app, change) -> str | None:
    """Every answer other than None leaves local.yaml as it was before the change (only the keys the change
    touched are put back), unless putting it back failed, which the answer then says."""
    state = app.state
    rt = current(app)
    if rt is None:
        return RebuildRefused("SayGuard is starting.")
    if not rt.config_path:      # built from a cfg in memory: loading again would load another file
        return BuildBroken("this pipeline was not built from a configuration file, so it cannot be rebuilt")
    before = read_local(rt.cfg)             # SettingsBusy (503) before anything changed
    after = update_local(rt.cfg, change)    # raises before anything changed: SettingsOff, 404, 422 ...
    if after == before:
        return None                         # nothing changed (an empty PATCH): nothing to rebuild
    state.rebuilding = True                 # /api/state: config_state.code "loading"
    undo_error = None
    pool: dict = {}

    def undo() -> None:
        nonlocal undo_error
        try:
            undo_local(rt.cfg, before, after)
        except OSError as e:                # held open past the retries: the change stays on disk
            what = "the change could not be taken back out of the saved settings"
            log.error("%s (%s)", what, _why(e))
            undo_error = f"{what} ({_public(_why(e))})"

    try:
        pool = _lend_readers(rt.pipe)
        _stop_quietly(rt.pipe)              # verifier, the pipeline thread and the chip handles; not the lent readers
        try:
            _build_and_start(app, rt, True, None, pool)
            return None
        except _Stopping:
            undo()
            return RebuildRefused("SayGuard is shutting down; the change was not saved.")
        except Exception as e:
            log.warning("change not applied, putting the previous settings back: %s", _why(e))
            reason = _public(_why(e))
        undo()
        if undo_error:
            reason, fallback = f"{reason}; {undo_error}", undo_error
        else:
            try:
                _build_and_start(app, rt, True, None, pool)     # the settings from before the change
                return reason
            except _Stopping:
                return RebuildRefused("SayGuard is shutting down; the change was not saved.")
            except Exception as e2:
                log.error("the previous settings do not build either, using the base config: %s", _why(e2))
                fallback = _public(_why(e2))
        try:
            _build_and_start(app, rt, False, f"saved settings do not build ({fallback}); "
                                             "running on the base configuration", pool)
            return reason
        except _Stopping:
            return RebuildRefused("SayGuard is shutting down; the change was not saved.")
        except Exception as e3:
            log.error("the base configuration does not build: %s", _why(e3))
            state.runtime = replace(rt, config_error=f"the configuration does not build: {_public(_why(e3))}")
            return BuildBroken(reason)
    finally:
        _stop_readers(pool)                 # readers no installed pipeline took
        state.rebuilding = False


def _install(app, old, cfg: dict, pipe, config_error: str | None) -> None:
    from .runtime import Runtime
    from .server import config_id_for, site_vocabulary
    new = Runtime(pipe=pipe, cfg=cfg, config_id=config_id_for(pipe, cfg), boot_id=old.boot_id,
                  config_path=old.config_path, overrides=old.overrides, config_error=config_error)
    if site_vocabulary(cfg) != site_vocabulary(old.cfg):
        app.state.asr = None      # built again with the new words on its next use (until A9 takes them per call)
    app.state.runtime = new
    # The old Pipeline is held in a reference cycle (each VideoSource calls back into it), so only the cycle
    # collector frees it, and with it a PC backend's model and its GPU memory.  Its stopped readers end within
    # the stream open/read timeout, after which nothing else holds it.  Only a PC backend (torch) holds memory
    # worth a full collection; the release is put off until that long after the latest rebuild.
    global _release_timer
    if "torch" in sys.modules:
        with _release_lock:
            if _release_timer is not None:
                _release_timer.cancel()
            _release_timer = threading.Timer(STREAM_TIMEOUT_MS / 1000 + 2.0, _release_memory)
            _release_timer.daemon = True
            _release_timer.start()


_release_lock = threading.Lock()
_release_timer: threading.Timer | None = None


def _release_memory() -> None:
    from .pipeline import _release_partial
    _release_partial()           # gc.collect(), and torch.cuda.empty_cache()


def install(app) -> None:
    """What create_app adds for this module: state for the gate and the rebuild lock, the gate middleware,
    and the router.  Call it before LocalGuard is added, so LocalGuard stays the outermost check."""
    app.state.write_gate = WriteGate()
    app.state.rebuild_lock = threading.Lock()
    app.state.rebuilding = False
    app.state.stopping = False
    app.add_middleware(WriteGateMiddleware, gate=app.state.write_gate)
    app.include_router(router)
    app.include_router(zones_router)


def stop_current(app, wait_s: float = 30.0) -> None:
    """Shutdown: no rebuild starts after this; wait for one in progress, then stop the running pipeline."""
    app.state.stopping = True
    lock = getattr(app.state, "rebuild_lock", None)
    got = lock.acquire(timeout=wait_s) if lock is not None else False
    try:
        rt = current(app)
        if rt is not None:
            _stop_quietly(rt.pipe)
    finally:
        if got:
            lock.release()

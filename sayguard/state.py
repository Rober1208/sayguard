"""Everything /api/state returns, built in one place (docs/INTERFACES.md, "What /api/state holds").

/api/state returns build_state(app), and the plain status page (C4) calls the same function, so the two
never disagree. Each owner adds its own part here and tells b1. It blocks (pipe.status(), an HTTP check
of the language model), so call it from a worker thread: run_in_threadpool(build_state, app).
"""
from __future__ import annotations

import os
import time

from . import codes
from .auth import network_state
from .chip_session import get_session
from .config import local_error
from .runtime import current

ERROR_CHARS = 1000      # the most of config_state.error shown


def _reason(src, stale_s: float) -> str | None:
    """Why a camera the pipeline shows as not online has no picture (docs/INTERFACES.md section 7).  The
    reader's own reason, if it has one.  A reader with no reason has either never delivered (connecting), or
    delivered but is stuck inside a read (lost: no frame for stale_s), or is delivering while the pipeline
    does not process its frames (None: the camera is fine; detector_state says what is wrong)."""
    reason = getattr(src, "reason", None)
    if reason is not None:
        return reason
    last = getattr(src, "last_frame_at", None)
    if not isinstance(last, (int, float)):
        return "connecting"
    return "lost" if time.monotonic() - last > stale_s else None


def _idle_asr(cfg: dict) -> dict:
    """The speech model before its first request. On the chip (asr.backend hailo) a HEF that is not there is said now,
    not after someone first speaks: a look at the file, never at the chip."""
    idle = {"state": "idle", "ok": True, "code": codes.IDLE, "error": None, "retry_in_s": None}
    a = (cfg or {}).get("asr") or {}
    if str(a.get("backend") or "").strip():
        # the dashboard names the speech model on the spoken-rule card from this, before anyone has spoken
        idle["backend"] = str(a.get("backend")).strip().lower()
    if str(a.get("backend") or "").strip().lower() == "hailo":
        try:
            from .asr import DEFAULT_HEF
            from .config import resolve
            if not os.path.isfile(str(resolve(a.get("hef") or DEFAULT_HEF))):
                return {**idle, "state": "error", "ok": False, "code": codes.NO_MODEL, "backend": "hailo",
                        "error": "speech model HEF not found"}
        except Exception:                       # a value resolve() cannot take: the first request says so
            pass
    if str(a.get("backend") or "").strip().lower() == "hailo_sensevoice":
        try:
            from .asr import missing_files
            from .config import resolve
            from .sensevoice import DEFAULT_DIR, FILES
            if missing_files(str(resolve(a.get("sensevoice_dir") or DEFAULT_DIR)), FILES):
                return {**idle, "state": "error", "ok": False, "code": codes.NO_MODEL, "backend": "hailo_sensevoice",
                        "error": "speech model files not found"}
        except Exception:
            pass
    return idle


def build_state(app) -> dict:
    rt = current(app)
    if rt is None:
        raise RuntimeError("SayGuard is starting")
    s = rt.pipe.status()
    asr = getattr(app.state, "asr", None)       # the speech model, made on its first request
    s["asr"] = asr.status() if asr is not None else _idle_asr(rt.cfg)
    s["llm"] = rt.pipe.llm.status()             # one check of the server, up to 3 s
    s["llm_online"] = s["llm"]["online"]        # the dashboard reads this one
    # B4: a camera whose stored password cannot be decrypted on this PC is listed but never started
    cams = s.setdefault("cameras", {})
    # (and one whose saved fields make no URL, which is not started either)
    for c in rt.cfg.get("cameras") or []:
        if isinstance(c, dict) and c.get("source") is None and c.get("id") not in cams:
            reason = "needs_password" if c.get("needs_password") else "cannot_open"
            cams[c["id"]] = {"fps": 0.0, "online": False, "people": 0, "no_helmet": 0, "reason": reason}
    # B7: why a camera has no picture, and since when it is offline (its open offline event, from the events
    # table, so it survives a rebuild and a restart); both null while the camera is online.  A stand-in
    # pipeline whose store lacks these calls (tests of other parts) gets no offline times and a system_24h of 0.
    store = getattr(rt.pipe, "store", None)
    offline_since = getattr(store, "offline_since", None)
    system_count = getattr(store, "system_count", None)
    offline = offline_since() if callable(offline_since) else {}
    states = getattr(rt.pipe, "states", None) or {}
    stale_s = float(getattr(rt.pipe, "stale_s", 2.0))
    for cam_id, cam in cams.items():
        online = bool(cam.get("online"))
        src = getattr(states.get(cam_id), "source", None)
        # B16: reading its local copy while its stream is down (the camera stays offline: the stream is)
        cam["local_copy"] = getattr(src, "local_copy_active", False) is True
        if "reason" not in cam:
            cam["reason"] = None if online else _reason(src, stale_s)
        cam["offline_since"] = None if online else offline.get(cam_id)
        if cam["offline_since"] is not None and cam["reason"] == "connecting":
            # offline since an event (before a restart, say) and not delivering yet: it cannot be opened so far;
            # section 7 keeps "connecting" for a camera with no offline event
            cam["reason"] = "cannot_open"
    now = time.time()
    # alerts_24h (Pipeline.status, EventStore.counts) counts violations only
    s["system_24h"] = system_count(now - 24 * 3600, now + 1) if callable(system_count) else 0
    # B4: while the pipeline is being rebuilt the old one is stopped; "loading" keeps it from showing as broken.
    # A local.yaml found damaged (and set aside) while running shows too, until the settings are saved again.
    # /api/state is read over the LAN, so the text names files, not the folders of this PC, whatever made it
    # (a rebuild already hands it over scrubbed). Scrubbed, then cut, never the other way round (scrub_paths);
    # ERROR_CHARS is far above what a rebuild writes, so its closing words are never cut off.
    error = rt.config_error or local_error(rt.cfg)
    error = codes.scrub_paths(error)[:ERROR_CHARS] if error else None
    code = codes.LOADING if getattr(app.state, "rebuilding", False) else codes.ERROR if error else codes.OK
    s["config_state"] = {"code": code, "error": error}
    # B5: LAN access is on (bound to a non-loopback address), and whether a Public network profile blocks it
    s["network"] = network_state(app)
    # A5: who uses the chip (docs/INTERFACES.md section 7); a read of the session, which never opens the chip
    s["chip"] = get_session().status()
    # C6: the alert outputs and the last result of each (sayguard/notify.py); the plain status page reads it
    from .notify import state_part
    s["notify"] = state_part(app)
    s["time"] = time.time()
    s["boot"] = rt.boot_id          # a new id: the server restarted (rule and event versions start over)
    s["config_id"] = rt.config_id   # a new id: another site configuration (cameras, zones, examples)
    return s

"""HTTP API + dashboard.  JSON unless noted.  serve binds 127.0.0.1 unless LAN access is on (a PIN is needed
for that, sayguard/auth.py bind_host).

GET  /                          dashboard (web/index.html)
GET  /stream/{cam_id}           MJPEG tile stream (multipart/x-mixed-replace); follows a pipeline rebuild
                                frame by frame, and ends when the camera is deleted
GET  /stream/map                site mode: live floor plan (workers by global id, zones, vehicles), same
                                MJPEG format; 404 without a site
GET  /api/config                site, cameras, zones, model names; "site" {name, zones, cameras} or null;
                                saves_settings: false when the config has no local_file; hide_chip_numbers
                                (config.hide_chip_numbers, B16): the dashboard leaves the chip's numbers out
GET  /api/state                 live stats, per-camera status, Hailo load estimate, verifier/ASR status;
                                site mode adds "site" {unique_people, camera_sum, zones, vehicles}
GET  /api/events?limit=&since=&kind=  recent events (newest first), 1 <= limit <= 500; every row has kind
                                     (violation | system), and kind= keeps one of them
GET  /api/events/{id}/snapshot  anonymised JPEG
GET  /api/rules                 active rules
POST /api/rules/parse  {text}   natural language -> rule draft (not activated); "problems" lists what is wrong,
                                including an object this device cannot detect; "time_problems" those of them that
                                only concern the time (B12: a time picked on the card settles them)
POST /api/rules        {rule}   activate a (confirmed) rule; 422 if incomplete, if the rule type or its object is
                                not supported on this device, or if no camera is in scope
PATCH /api/rules/{id}  {enabled?, sensitivity?}  switching a rule back on is checked as POST is: 422 if its type or
                                object is not supported on this device.  sensitivity low | medium | high (B12) rescales
                                min_duration_s from the medium value (x2 / x1 / x0.5) and saves the rule
DELETE /api/rules/{id}
POST /api/asr  multipart 'audio' [+ 'lang' zh|en|auto]  speech -> text
POST /api/report {lang, hours}  daily safety report (markdown)
/api/cameras/...                the camera list, its tests and NVR scan: sayguard/cameras.py
PATCH /api/zones/{id} {zh?, en?}  rename a zone (rebuilds): sayguard/cameras.py
GET|PUT /api/shifts             the shifts (早班 / 中班 / 夜班) in local.yaml: sayguard/shifts.py
/api/auth/...                   PIN login, sessions, API keys and LAN access: sayguard/auth.py.  On a config
                                that saves settings every write needs a session or a write API key, and
                                LAN reads need a session too, or a write key, or a read key for five GET
                                endpoints (401 without any, 403 for a read key elsewhere); see auth.py for
                                who may do what
422 bodies keep only where and why a field was rejected, never the value (a password or PIN)
409 settings_off for a write of saved settings on a config without local_file
GET|PUT /api/setup              the setup wizard's progress and whether it opens by itself: sayguard/wizard.py
GET  /api/status/plain          plain-language status for the site owner
GET  /api/health                memory headroom
GET  /api/compute               where the work runs, measured inside SayGuard: the share of time the UGen300 had a
                                job (per model), SayGuard's CPU by kind of thread, host AI runtimes loaded
                                (sayguard/compute_stats.py; read-only); ?chip=1 adds the chip's own numbers from
                                HailoRT (sayguard/chip_perf.py), which costs the chip a little, so only on request

Every endpoint reads the pipeline and config of the current Runtime (sayguard.runtime.current) on each
request: changing the cameras builds a new Pipeline and puts a new Runtime on app.state (cameras.rebuild).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from . import auth, cameras, codes, resources, shifts
from .chip_session import ChipUnavailable
from .config import ROOT, SettingsBusy, SettingsOff, hide_chip_numbers, saves_settings
from .events import SYSTEM_PREFIX
from .netguard import LocalGuard
from .pipeline import Pipeline
from .rules import Rule
from .rules import parser as rule_parser
from .runtime import Runtime, current
from .state import build_state
from . import notify, status, wizard
from .status import build_plain_status  # noqa: F401  (moved to status.py in C4; kept importable here)

log = logging.getLogger("sayguard.server")

WEB = ROOT / "web"


class ParseIn(BaseModel):
    text: str


class RuleIn(BaseModel):
    rule: dict


class RulePatchIn(BaseModel):
    """PATCH /api/rules/{id}: switch a rule on or off, and/or (B12) change its sensitivity."""
    enabled: bool | None = None
    sensitivity: Literal["low", "medium", "high"] | None = None


class ReportIn(BaseModel):
    lang: str = "zh"
    hours: float = 24.0


def site_vocabulary(cfg: dict) -> dict[str, str]:
    """Words a safety officer will say, from the configured zones/cameras plus fixed PPE terms,
    used as Whisper's decoder prompt (configurable with asr.vocabulary)."""
    custom = cfg.get("asr", {}).get("vocabulary")
    if custom:
        return custom
    zones = cfg.get("zones", {}).values()
    zh = "、".join([z.get("zh", "") for z in zones if z.get("zh")] +
                  ["安全帽", "堆高機", "挖土機", "梯子", "公尺", "秒", "超過", "警告"])
    en = ", ".join([z.get("en", "") for z in zones if z.get("en")] +
                   [c["name"] for c in cfg.get("cameras", [])] + ["hard hat", "forklift", "excavator", "metres"])
    return {"zh": zh + "。", "en": en + "."}


def mjpeg(frame: Callable[[], tuple[object, bytes | None] | None],
          allowed: Callable[[], bool] | None = None) -> StreamingResponse:
    """Stream frame() -> (seq, jpeg) as MJPEG, a part only when seq moves on; frame() returning None ends
    the stream.  Polled instead of waiting on pipe.cond: a threading.Condition cannot be awaited without a
    thread per viewer.  allowed() (auth.access_check, blocking) is asked every auth.STREAM_RECHECK_S; False
    ends the stream, so logging out or a revoked key also stops a tile that is already open."""
    async def gen():
        seq = None
        recheck = time.monotonic() + auth.STREAM_RECHECK_S
        while True:
            if allowed is not None and time.monotonic() >= recheck:
                recheck = time.monotonic() + auth.STREAM_RECHECK_S
                if not await run_in_threadpool(allowed):
                    return
            got = frame()
            if got is None:
                return
            s, data = got
            if data is not None and s != seq:
                seq = s
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode()
                       + b"\r\n\r\n" + data + b"\r\n")
            await asyncio.sleep(0.04)
    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")


def camera_frame(app, cam_id: str) -> tuple[object, bytes | None] | None:
    """The newest tile of a camera in the current pipeline, looked up again for every frame: a tile keeps
    streaming across a rebuild, and ends (None) once the camera is gone."""
    rt = current(app)
    st = rt.pipe.states.get(cam_id) if rt is not None else None
    if st is None:
        return None
    return (id(st), st.jpeg_seq), st.jpeg


def map_frame(app) -> tuple[object, bytes | None] | None:
    rt = current(app)
    pipe = rt.pipe if rt is not None else None
    if getattr(pipe, "site", None) is None:
        return None
    return (id(pipe), pipe.map_seq), pipe.map_jpeg


MAX_AUDIO_BYTES = 8_000_000


def dashboard_cameras(cfg: dict) -> list[dict]:
    """The cameras as the dashboard lists them.  Site mode adds "zones": the floor-plan zones a camera sees
    (set by SitePipeline), without which the parser's scope check and the dashboard's coverage preview
    reject "in aisle 3"."""
    return [{"id": c["id"], "name": c["name"], "zone": c.get("zone", ""),
             **({"zones": list(c["zones"])} if c.get("zones") else {}),
             **({"has_local_copy": True} if c.get("local_copy") else {})}      # B16: never the path
            for c in cfg.get("cameras") or []]


def site_config(pipe, cfg: dict) -> dict | None:
    """What the dashboard needs to label the floor plan; None outside site mode.  Zones are the
    loaded Site's: the top-level `zones:` entries that carry a polygon or plan_polygon."""
    site = getattr(pipe, "site", None)
    if site is None:
        return None
    return {"name": (cfg.get("site") or {}).get("name") or cfg.get("site_name", ""),
            "zones": [{"id": z.id, "name": z.name} for z in site.zones],
            "cameras": [c["id"] for c in dashboard_cameras(cfg)]}


def config_id_for(pipe, cfg: dict) -> str:
    """Changes when the camera list, names, zones or examples change: the dashboard then fetches /api/config
    again and redraws (no page reload).  A change
    that only touches a password or an address keeps it, and open tiles keep streaming."""
    return hashlib.sha1(json.dumps(
        {"site_name": cfg.get("site_name", ""), "site": site_config(pipe, cfg), "cameras": dashboard_cameras(cfg),
         "zones": cfg.get("zones", {}), "examples": cfg.get("examples") or []},
        sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]


def unsupported_msg(rtype: str) -> str:
    return f"rule type {rtype} is not available in this mode (site mode tracks whole people, not hard hats)"


def create_app(pipe: Pipeline, overrides: dict | None = None, config_error: str | None = None) -> FastAPI:
    """overrides: command-line settings applied after load_config, as dotted keys (e.g.
    {"detector.backend": "hailo"}), kept on the Runtime so a rebuild applies them again.
    config_error: why the pipeline was built from a fallback, shown as config_state on /api/state
    (a local.yaml that had to be set aside is reported the same way)."""
    app = FastAPI(title="SayGuard", docs_url="/api/docs")
    # the write gate first, then the login check, so LocalGuard (added last) is the outermost check:
    # LocalGuard -> auth.AuthGuard -> the camera write gate -> the endpoints
    cameras.install(app)
    auth.install(app, pipe.cfg)
    app.include_router(wizard.router)       # B8: the setup wizard's progress, /api/setup
    # only the dashboard may use the API: no other site's page, no DNS-rebound name (netguard.py)
    app.add_middleware(LocalGuard, allowed_hosts=pipe.cfg.get("server", {}).get("allowed_hosts", []))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # FastAPI's default 422 echoes what it rejected ("input": for a body with a field
        # missing, the whole body), which may be a camera password or a PIN.  Keep where and why.
        errors = [{k: e[k] for k in ("type", "loc", "msg") if k in e} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})

    @app.exception_handler(SettingsOff)
    async def settings_off(request, exc):
        # every package's write of a saved setting answers the same way on a config without local_file
        return JSONResponse(status_code=409, content={"detail": {
            "code": "settings_off",
            "message": "This configuration does not save settings: start SayGuard with a configuration "
                       "that sets local_file to change this from the dashboard."}})

    @app.exception_handler(SettingsBusy)
    async def settings_busy(request, exc):
        # local.yaml stayed locked by another program (a scanner, an editor): nothing was read or changed
        return JSONResponse(status_code=503, headers={"Retry-After": "2"}, content={"detail": {
            "code": "settings_busy",
            "message": "The saved settings are held open by another program; try again in a moment."}})

    app.mount("/static", StaticFiles(directory=str(WEB)), name="static")
    app.include_router(shifts.router)
    app.include_router(status.router)       # C4: /api/status/plain (sayguard/status.py)
    app.include_router(notify.router)       # C6: /api/notify, the alert outputs (sayguard/notify.py)
    cfg = pipe.cfg
    app.state.asr = None    # the speech model, made on its first request; build_state reports it
    # routers of the other modules read the pipeline from here per request (runtime.py); rebuilding the
    # pipeline puts a new Runtime here
    app.state.runtime = Runtime(pipe=pipe, cfg=cfg, config_id=config_id_for(pipe, cfg), boot_id=uuid.uuid4().hex[:12],
                                config_path=cfg.get("_path"), overrides=dict(overrides or {}),
                                config_error=config_error or cfg.get("_local_error"))

    def rt() -> Runtime:
        return current(app)

    def asr():
        # asr.backend picks transformers, hailo or cpu (docs/INTERFACES.md, section 9). make_asr keeps one object
        # per process for the same settings, so setting this to None (a rebuild) never reloads the model.
        if app.state.asr is None:
            from .asr import make_asr
            app.state.asr = make_asr(rt().cfg)
        return app.state.asr

    @app.on_event("startup")
    async def _start() -> None:
        rt().pipe.start()
        app.state.notifier = notify.Notifier(app)       # C6: it subscribes to the event store, which outlives a rebuild
        app.state.notifier.start()

    @app.on_event("shutdown")
    async def _stop() -> None:
        n = getattr(app.state, "notifier", None)
        if n is not None:
            await run_in_threadpool(n.stop)
        # no rebuild starts after this; one in progress finishes (up to 30 s), then the running pipeline stops
        await run_in_threadpool(cameras.stop_current, app)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse((WEB / "index.html").read_text(encoding="utf-8"))

    # registered before /stream/{cam_id}, which would otherwise take "map" for a camera id
    @app.get("/stream/map")
    async def stream_map(request: Request):
        if map_frame(app) is None:
            raise HTTPException(404, "not in site mode")
        return mjpeg(lambda: map_frame(app), auth.access_check(request))

    @app.get("/stream/{cam_id}")
    async def stream(cam_id: str, request: Request):
        if camera_frame(app, cam_id) is None:
            raise HTTPException(404, "unknown camera")
        return mjpeg(lambda: camera_frame(app, cam_id), auth.access_check(request))

    @app.get("/api/config")
    async def config():
        r = rt()
        c, p = r.cfg, r.pipe
        return {"site_name": c.get("site_name", ""), "site": site_config(p, c), "cameras": dashboard_cameras(c),
                "zones": c.get("zones", {}),
                "models": {"detector": p.detector.name, "llm": c["llm"]["model"],
                           "asr": c.get("asr", {}).get("model"), "verifier": p.verifier.label,
                           "open_vocab": c.get("open_vocab", {}).get("weights")},
                "hailo_reference": c.get("hailo_reference", {}), "fps_target": p.fps_target,
                "privacy": {"blur_faces": p.blur},
                "examples": [str(x) for x in (c.get("examples") or [])][:6], "config_id": r.config_id,
                "saves_settings": saves_settings(c), "hide_chip_numbers": hide_chip_numbers(c)}

    @app.get("/api/state")
    async def state():
        return await run_in_threadpool(build_state, app)   # state.py: the plain status page uses it too

    @app.get("/api/events")
    async def events(limit: int = Query(50, ge=1, le=500), since: float | None = None,
                     kind: Literal["violation", "system"] | None = None):
        # bounded both ways: SQLite reads LIMIT -1 as "no limit", i.e. the whole table under the store lock
        return await run_in_threadpool(rt().pipe.store.recent, limit, since, kind)

    @app.get("/api/events/{event_id}/snapshot")
    async def snapshot(event_id: str):
        ev = rt().pipe.store.get(event_id)
        if not ev or not ev.get("snapshot") or not Path(ev["snapshot"]).exists():
            raise HTTPException(404, "no snapshot")
        return FileResponse(ev["snapshot"], media_type="image/jpeg")

    @app.get("/api/gate")
    async def gate_status():
        """The door check (sayguard/gate.py): who is registered, whether its models are up, the last decision."""
        g = getattr(rt().pipe, "gate", None)
        return g.status() if g is not None else {"enabled": False}

    @app.get("/api/gate/photo/{person_id}")
    async def gate_photo(person_id: str):
        """A registered person's card photo (they agreed to be on it); there is none for anyone else."""
        g = getattr(rt().pipe, "gate", None)
        path = g.photo_path(person_id) if g is not None else None
        if path is None:
            raise HTTPException(404, "no photo")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/rules")
    async def rules():
        return [r.model_dump() for r in rt().pipe.engine.list()]

    # rule types the current pipeline cannot evaluate (site mode has no hard-hat detector): refused, so
    # a rule is never listed as active while it can never fire
    def unsupported(pipe) -> set[str]:
        return set(getattr(pipe, "unsupported_rule_types", ()))

    def supported_detector_objects(pipe) -> set[str] | None:
        """Objects supported by the active detector when open-vocabulary detection is unavailable.
        Returns None when open-vocabulary detection is enabled and available."""
        if _ov_usable(pipe):
            return None
        return _native_objects(pipe)

    def device_problems(pipe, rule: Rule) -> list[str]:
        """What stops this rule from working on this device: its type (site mode has no hard-hat detector) or its
        object (no open vocabulary and the detector does not find it). Asked when a rule is activated."""
        problems = [unsupported_msg(rule.type)] if rule.type in unsupported(pipe) else []
        lang_text = rule.source_text or rule.message or rule.name or rule.object or ""
        return problems + rule_parser.object_problems(rule, lang_text,
                                                      supported_objects=supported_detector_objects(pipe))

    @app.post("/api/rules/parse")
    async def parse(body: ParseIn):
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "empty text")
        r = rt()
        llm = r.pipe.llm if await run_in_threadpool(r.pipe.llm.available) else None
        supp_objs = supported_detector_objects(r.pipe)
        # B12: a spoken 「夜班」 is that shift's window.  Parsing must not depend on the settings files: one that cannot
        # be read just now (held by another program, the base config moved away or hand-edited into invalid YAML)
        # gives the default shifts
        try:
            site_shifts = await run_in_threadpool(shifts.shifts_of, r.cfg)
        except Exception as e:        # OSError (SettingsBusy too), yaml.YAMLError, ValueError
            log.warning("shifts could not be read (%s); parsing with the default shifts", type(e).__name__)
            site_shifts = shifts.default_shifts()
        t0 = time.perf_counter()
        res = await run_in_threadpool(rule_parser.parse, text, dashboard_cameras(r.cfg), r.cfg.get("zones", {}), llm,
                                      supported_objects=supp_objs, shifts=site_shifts)
        if res.rule is not None and res.rule.type in unsupported(r.pipe):
            res.problems.append(unsupported_msg(res.rule.type))
        return {"ok": res.rule is not None and not res.problems, "rule": res.rule.model_dump() if res.rule else None,
                "parser": res.parser, "notes": res.notes, "problems": res.problems,
                "time_problems": res.time_problems,      # B12: picking a time on the card settles these
                "ms": int((time.perf_counter() - t0) * 1000)}

    @app.post("/api/rules")
    async def add_rule(body: RuleIn):
        try:
            rule = Rule(**body.rule)
        except Exception as e:
            raise HTTPException(422, f"invalid rule: {e}")
        if str(rule.id).startswith(SYSTEM_PREFIX):   # reserved: its alerts would be taken for system events (B7)
            raise HTTPException(422, f"invalid rule: an id starting with {SYSTEM_PREFIX!r} is reserved for system events")
        pipe = rt().pipe        # one read: a camera change swaps the pipeline, and the checks and the add must agree
        problems = rule.check_complete() + device_problems(pipe, rule)
        if problems:
            raise HTTPException(422, "; ".join(problems))
        engine = pipe.engine
        if not engine.scope_cameras(rule):   # e.g. cam01 + zone_b while cam01 is at the entrance
            raise HTTPException(422, "no camera matches this scope")
        return engine.add(rule).model_dump()

    @app.patch("/api/rules/{rule_id}")
    async def patch_rule(rule_id: str, body: RulePatchIn):
        if body.enabled is None and body.sensitivity is None:
            raise HTTPException(422, "send enabled and/or sensitivity")
        pipe = rt().pipe
        if body.enabled:
            # switching a rule back on is activating it: the same device checks as POST, or a rule turned off
            # (or saved) on another device would come back active while it can never fire
            cur = next((x for x in pipe.engine.list() if x.id == rule_id), None)
            if cur is not None and not cur.enabled:
                problems = device_problems(pipe, cur)
                if problems:
                    raise HTTPException(422, "; ".join(problems))
        if body.sensitivity is not None:     # B12: rescales min_duration_s and saves the rule (no rebuild)
            try:                             # with `enabled` too, in one save: never half applied
                r = pipe.engine.set_sensitivity(rule_id, body.sensitivity, enabled=body.enabled)
            except ValueError as e:          # a duration so long that doubling it is no number any more
                raise HTTPException(422, str(e)) from None
        else:
            r = pipe.engine.set_enabled(rule_id, body.enabled)
        if r is None:
            raise HTTPException(404, "unknown rule")
        return r.model_dump()

    @app.delete("/api/rules/{rule_id}")
    async def delete_rule(rule_id: str):
        if not rt().pipe.engine.remove(rule_id):
            raise HTTPException(404, "unknown rule")
        return {"ok": True}

    @app.post("/api/asr")
    async def speech(audio: UploadFile = File(...), lang: str | None = Form(None)):
        data = await audio.read(MAX_AUDIO_BYTES + 1)
        if not data:
            raise HTTPException(400, "empty audio")
        if len(data) > MAX_AUDIO_BYTES:     # a 30 s browser recording is well under 1 MB
            raise HTTPException(413, f"audio larger than {MAX_AUDIO_BYTES // 1_000_000} MB")
        # The text goes to a browser, maybe on the LAN: file names stay, the folders of this PC do not (the
        # model's full path was in the 503); the log keeps the whole text.
        # the site's words of the current config go with every request: a rebuild that renames zones or cameras
        # takes effect on the next recording
        try:
            return await run_in_threadpool(asr().transcribe, data, audio.filename or "audio.webm", lang or None,
                                           vocabulary=site_vocabulary(rt().cfg))
        except ChipUnavailable as e:        # asr.backend: hailo, and the chip cannot take it now (section 4)
            log.warning("speech model on the UGen300 unavailable: %s %s", e.code, e.message)
            retry = 30 if e.retry_in_s is None else max(1, int(e.retry_in_s + 0.999))
            raise HTTPException(503, {"code": e.code, "message": codes.scrub_paths(e.message)[:300]},
                                headers={"Retry-After": str(retry)})
        except resources.ResourceError as e:
            log.warning("speech model unavailable: %s", e)
            raise HTTPException(503, codes.scrub_paths(str(e)))
        except ValueError as e:  # undecodable or too-short recording, unsupported lang
            raise HTTPException(400, codes.scrub_paths(str(e)))

    @app.post("/api/report")
    async def report(body: ReportIn):
        from .report import build_report
        r = rt()
        llm = r.pipe.llm if await run_in_threadpool(r.pipe.llm.available) else None
        return await run_in_threadpool(build_report, r.pipe.store, llm, dashboard_cameras(r.cfg), body.lang, body.hours)

    @app.get("/api/health")
    async def health():
        return resources.snapshot()

    @app.get("/api/compute")
    async def compute(request: Request, chip: bool = False):
        # read-only: where SayGuard's work runs (compute_stats). Its chip numbers are measured ones, so the dashboard
        # does not show them; the compute-placement monitor does, as the captain decides (AGENTS.md section 8, item 9).
        # ?chip=1 also reads the chip's own numbers (chip_perf.py), which costs the chip a little: only on request
        from . import compute_stats
        server = request.scope.get("server") or (None, None)
        client = request.scope.get("client")
        return await run_in_threadpool(compute_stats.snapshot, server[1], tuple(client) if client else None, rt().cfg,
                                       chip)

    return app


def _ov_usable(pipe) -> bool:
    """Can the pipeline's open-vocabulary detector work on this device at all (pipeline.Pipeline.ov_usable)?
    A pipeline without that method (a stand-in) is judged by the configuration switch and the installed runtime."""
    fn = getattr(pipe, "ov_usable", None)
    if callable(fn):
        return bool(fn())
    from .detectors.open_vocab import is_available as is_ov_available
    return bool(getattr(pipe, "_ov_enabled", True)) and is_ov_available()


def _native_objects(pipe) -> set[str]:
    """The objects the pipeline's own detector finds, for the "not supported" check. A pipeline says so itself
    (native_objects); anything else is read from its detector's labels."""
    fn = getattr(pipe, "native_objects", None)
    if callable(fn):
        return set(fn())
    det = getattr(pipe, "detector", None)
    labels = getattr(det, "labels", None) or getattr(det, "classes", None) or ()
    if isinstance(labels, dict):
        labels = labels.values()
    return set(labels)

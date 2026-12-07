"""The first-run setup wizard's progress (B8, #35), saved in local.yaml under `setup` (docs/INTERFACES.md, section 2).

GET /api/setup   {saves_settings, has_pin, cameras, step, mode, done, open}
                 open: the dashboard opens the wizard by itself (wants_wizard): a config that saves settings, the
                 wizard not finished, and no PIN or no camera yet.  step: where the wizard opens again ("pin" when
                 nothing is saved); mode: the safety mode chosen in it, or null; done: "Finish" was pressed.
PUT /api/setup   {step?, mode?, done?}: saves what is sent (null: not sent) and keeps the format's other keys
                 (anything else under setup, or a value that does not follow the format, is dropped); answers as
                 GET.  422 for another key or value (strict: done is a JSON true or false); 409 settings_off on a
                 config without local_file (nothing to save to); a session or a write key like every write (B5).

The wizard's other steps save through what already exists: the PIN through /api/auth (B5), cameras through
/api/cameras (B4, B6), rules through /api/rules.  The alarm sound's switch is B3's mute, kept by each browser.
The chosen mode is recorded only: warehouse mode needs a floor plan calibrated by the installer in the config file
(site:), so choosing it here never changes the running pipeline.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Literal

import yaml
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from . import auth
from .config import SettingsBusy, read_local, saves_settings
from .runtime import current

log = logging.getLogger("sayguard.wizard")

STEPS = ("pin", "cameras", "mode", "rules", "alarm")      # in the wizard's order
MODES = ("helmet", "warehouse")

router = APIRouter(prefix="/api/setup")


def saved_setup(local: Mapping[str, Any]) -> dict[str, Any]:
    """local.yaml's `setup`, with anything that does not follow the format read as not saved (a hand edit): an unknown
    step is "pin", an unknown mode None, and only `done: true` is done."""
    s = local.get("setup")
    if not isinstance(s, Mapping):
        s = {}
    step, mode = s.get("step"), s.get("mode")
    return {"step": step if isinstance(step, str) and step in STEPS else "pin",
            "mode": mode if isinstance(mode, str) and mode in MODES else None,
            "done": s.get("done") is True}


def wants_wizard(saves: bool, has_pin: bool, cameras: int, done: bool) -> bool:
    """Whether the dashboard opens the wizard by itself.  #35: while there is no PIN or no camera; never again once
    it is finished.  A wizard closed half-way after both were set does not cover the dashboard (a guard's screen)
    at every load: the ⚡ button opens it at the saved step, and the dashboard marks the button while it is not
    finished.  Never on a config without local_file: there every step would answer 409 and the progress could not
    be saved (docs/INTERFACES.md, section 2)."""
    return saves and not done and (not has_pin or cameras <= 0)


def setup_status(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """What GET /api/setup answers for the config the pipeline runs on.  Reads local.yaml (fresh: `setup` changes
    without a rebuild) and the PIN file; may raise what read_local and the PIN read raise."""
    saves = saves_settings(cfg)
    cams = len([c for c in (cfg.get("cameras") or []) if isinstance(c, Mapping)])
    if not saves:
        return {"saves_settings": False, "has_pin": False, "cameras": cams, "step": "pin", "mode": None,
                "done": False, "open": False}
    pin = auth.has_pin(cfg)              # a damaged PIN file counts as set (fail closed)
    s = saved_setup(read_local(cfg))
    return {"saves_settings": True, "has_pin": pin, "cameras": cams, **s,
            "open": wants_wizard(True, pin, cams, s["done"])}


class SetupIn(BaseModel):
    # strict: "yes", 1 or "true" for done is a 422, as only `done: true` counts in the file; null is not sent
    model_config = ConfigDict(extra="forbid", strict=True)
    step: Literal["pin", "cameras", "mode", "rules", "alarm"] | None = None
    mode: Literal["helmet", "warehouse"] | None = None
    done: bool | None = None


def _status_or_503(cfg: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return setup_status(cfg)
    except SettingsBusy:
        raise                            # create_app's 503 settings_busy
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as e:
        log.warning("the setup progress cannot be read: %s", type(e).__name__)
        raise HTTPException(503, {"code": "settings_busy", "message": "The saved settings cannot be read right "
                                  "now; try again in a moment."}, headers={"Retry-After": "2"}) from None


@router.get("")
async def get_setup(request: Request) -> dict[str, Any]:
    return await run_in_threadpool(_status_or_503, current(request.app).cfg)


@router.put("")
async def put_setup(body: SetupIn, request: Request) -> dict[str, Any]:
    cfg = current(request.app).cfg
    new = body.model_dump(exclude_none=True)

    def put(d: dict) -> None:
        # only what follows this format is kept: a hand-edited `setup` that is not a mapping is replaced, and a
        # value read as not saved (an unknown step, "yes" for done) is not written back
        old = d.get("setup")
        valid = {"step": lambda v: isinstance(v, str) and v in STEPS, "mode": lambda v: isinstance(v, str) and v in MODES,
                 "done": lambda v: isinstance(v, bool)}
        kept = {k: v for k, v in old.items() if k in valid and valid[k](v)} if isinstance(old, Mapping) else {}
        if kept or new:
            d["setup"] = {**kept, **new}
        else:                            # nothing that follows the format: no `setup: {}` left behind
            d.pop("setup", None)

    # SettingsOff (no local_file) -> 409 settings_off; a write that fails -> 503 state_unwritable (auth's mapping)
    await run_in_threadpool(auth._save_settings, cfg, put)
    return await run_in_threadpool(_status_or_503, cfg)

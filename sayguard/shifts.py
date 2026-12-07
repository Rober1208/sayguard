"""Shifts (B12, #39): the site's 早班 / 中班 / 夜班, saved in local.yaml under `shifts` in the format of
docs/INTERFACES.md, section 2.  C6 routes alerts by them (current_shift); the rule confirmation card offers them as
quick picks for a rule's time window, and a spoken 「夜班」 parses to that shift's window.

GET  /api/shifts   {shifts, saved, error, saves_settings}: the shifts in force (local.yaml's, the base config's, or
                   DEFAULT_SHIFTS when neither has any); saved: local.yaml has its own; error: why the configured
                   shifts were not used (a hand edit that does not follow the format), else null
PUT  /api/shifts   {shifts: [...]} replaces them all, checked first (422 invalid_shift); 409 settings_off on a config
                   without local_file.  No rebuild: every reader takes effective(cfg) when it needs the shifts.

A rule keeps the time window it was saved with: changing a shift later does not move the rules made from it.
"""
from __future__ import annotations

import copy
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from .config import effective, read_local, saves_settings, update_local
from .runtime import current

log = logging.getLogger("sayguard.shifts")

DEFAULT_SHIFTS: list[dict[str, Any]] = [
    {"id": "day", "name": {"zh": "早班", "en": "Day shift"}, "start": "06:00", "end": "14:00"},
    {"id": "evening", "name": {"zh": "中班", "en": "Evening shift"}, "start": "14:00", "end": "22:00"},
    {"id": "night", "name": {"zh": "夜班", "en": "Night shift"}, "start": "22:00", "end": "06:00"},
]
MAX_SHIFTS = 8
NAME_MIN, NAME_MAX = 2, 20     # one character ("夜") would match far too many sentences in the rule parser
_ID = re.compile(r"[a-z0-9_]{1,32}")
_HHMM = re.compile(r"([01]?[0-9]|2[0-4]):([0-5][0-9])")
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_BROKEN = re.compile("[\ud800-\udfff]")          # a lone UTF-16 surrogate: no text, and no UTF-8 for it

# Rule sentences that name no place and no shift.  A zone or shift name the parser finds in one of them ("in" in
# "within", "Alert", 安全 in 安全帽) would be found in nearly every spoken rule (sayguard.cameras._plain_word too).
PLAIN_RULES = (
    "Alert me if anyone is not wearing a hard hat for more than 5 seconds",
    "Tell me when more than 3 people are there at the same time",
    "Warn me immediately if a forklift is within 2 metres of a worker",
    "Notify me when someone enters after 10 pm",
    "Let me know if smoke or fire appears",
    "有人沒戴安全帽超過5秒就警告",
    "同時超過3個人就提醒我",
    "有人靠近堆高機2公尺內要立刻警告",
    "晚上10點以後有人進入就通知我",
    "看到煙霧或火焰要通知",
    # people and places in general words (round 4 of the review: 人員區, "Person", "Area")
    "Alert me if a person or a worker enters the area",
    "Tell me when staff, workers or anyone is in this place",
    "有人員或工人進入這個區域就通知",
    "員工在這裡沒戴安全帽要警告",
    "有人在這個地方就提醒我",
)

router = APIRouter(prefix="/api/shifts")


class ShiftError(ValueError):
    """A shift list that does not follow the format; the message says which shift and why."""


def _hhmm(value: Any, where: str, yaml_numbers: bool = False) -> str:
    """HH:MM, zero-padded; ShiftError otherwise.  yaml_numbers: the value comes from a hand-written YAML file, where
    YAML 1.1 reads an unquoted 22:00 as the base-60 number 1320 (06:00 stays text).  Such a number is at least 60 (an
    unquoted H:MM with H from 1 to 24), and is taken back as the time it was written as.  A smaller number (22, 6) is
    an hour written without its minutes, and a number from JSON is no time: both are refused, never read as minutes."""
    if isinstance(value, int) and not isinstance(value, bool):
        if not (yaml_numbers and 60 <= value <= 24 * 60):
            raise ShiftError(f"{where}: write a time as text \"HH:MM\" (in quotes), got the number {value!r}")
        value = f"{value // 60:02d}:{value % 60:02d}"
    m = _HHMM.fullmatch(str(value).strip()) if isinstance(value, str) else None
    if not m or (m[1] in ("24",) and m[2] != "00"):
        raise ShiftError(f"{where}: a time is HH:MM, 00:00 to 23:59, got {value!r}")
    return f"{int(m[1]) % 24:02d}:{m[2]}"          # 24:00 is midnight, as a rule's time window takes it


def check_shifts(items: Any, *, strict: bool = True, known: set[str] | frozenset = frozenset(),
                 yaml_numbers: bool = False) -> list[dict[str, Any]]:
    """The shift list in the INTERFACES format, cleaned (times zero-padded, names stripped); ShiftError otherwise.

    The format: 1 to 8 shifts; id [a-z0-9_]+ and unique; name {zh, en} with at least one of the two, each 2 to 20
    characters, no control characters; start and end HH:MM, not equal (end before start runs past midnight).

    strict (a write through the API) also refuses, for each name not in `known` (the names already in force, which the
    dashboard's editor sends back unchanged), what only the rule parser cares about: a name that overlaps another
    shift's as the parser matches shift names (夜班 next to 深夜班, 夜間班 next to 夜间班: a sentence could not tell
    them apart), and one the parser finds in ordinary rule sentences (PLAIN_RULES, such as "Alert").  A hand-written
    list (strict False) is only checked for the format, so C6's routing never loses a shift the parser would mix up."""
    if not isinstance(items, list):
        raise ShiftError("shifts must be a list")
    if not items:
        # no shift at all would leave C6 nothing to route by and a spoken 「夜班」 no window, with no way back to the
        # defaults from the dashboard
        raise ShiftError("at least one shift")
    if len(items) > MAX_SHIFTS:
        raise ShiftError(f"at most {MAX_SHIFTS} shifts")
    from .rules.parser import shift_name_in

    out: list[dict[str, Any]] = []
    ids: set[str] = set()
    names: list[tuple[str, str]] = []           # (name, shift id) so far
    for i, s in enumerate(items, 1):
        where = f"shift {i}"
        if not isinstance(s, Mapping):
            raise ShiftError(f"{where}: not a mapping")
        sid = s.get("id")
        if not isinstance(sid, str) or not _ID.fullmatch(sid):
            raise ShiftError(f"{where}: id must be lower-case letters, digits or _ (at most 32)")
        if sid in ids:
            raise ShiftError(f"{where}: the id {sid!r} is used twice")
        ids.add(sid)
        where = f"shift {sid!r}"
        raw = s.get("name")
        if not isinstance(raw, Mapping):
            raise ShiftError(f"{where}: name must be {{zh, en}}")
        name: dict[str, str] = {}
        for lang in ("zh", "en"):
            v = raw.get(lang)
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            if not isinstance(v, str):
                raise ShiftError(f"{where}: name.{lang} must be text")
            v = v.strip()
            if _CONTROL.search(v):
                raise ShiftError(f"{where}: name.{lang} has a control character")
            if _BROKEN.search(v):
                # a lone UTF-16 half (review round 14): it could be saved, but never sent again (GET 500 for good)
                raise ShiftError(f"{where}: name.{lang} has a broken character")
            if not NAME_MIN <= len(v) <= NAME_MAX:
                raise ShiftError(f"{where}: name.{lang} must be {NAME_MIN} to {NAME_MAX} characters")
            names.append((v, sid))
            name[lang] = v
        if not name:
            raise ShiftError(f"{where}: needs a name (zh or en)")
        start = _hhmm(s.get("start"), where, yaml_numbers)
        end = _hhmm(s.get("end"), where, yaml_numbers)
        if start == end:
            raise ShiftError(f"{where}: start and end are the same time")
        out.append({"id": sid, "name": name, "start": start, "end": end})
    if strict:
        # against every other shift, whatever the order (the later shift is named first in the message); the same name
        # twice is refused even when it is in force
        for v, sid in reversed(names):
            for o, osid in names:
                if osid == sid:
                    continue
                same = shift_name_in(v, o) and shift_name_in(o, v)
                if (same or v not in known) and (shift_name_in(v, o) or shift_name_in(o, v)):
                    raise ShiftError(f"shift {sid!r}: the name {v!r} overlaps shift {osid!r}'s name {o!r}")
            if v not in known:
                plain = next((p for p in PLAIN_RULES if shift_name_in(v, p)), None)
                if plain is not None:
                    raise ShiftError(f"shift {sid!r}: the name {v!r} is found in ordinary rule sentences such as {plain!r}")
    return out


def default_shifts() -> list[dict[str, Any]]:
    return copy.deepcopy(DEFAULT_SHIFTS)


def zone_overlap(items: list[dict[str, Any]], zones: Any) -> str | None:
    """Why a shift name cannot be used next to these zones, or None.  The rule parser looks for shift names only
    outside zone names, so a shift whose name holds a zone's id or name (大門 or 大門班 next to the zone 大門) could
    never be said.  A shift name inside a zone's name (夜班 next to the zone 夜班休息區) is fine: a sentence about the
    night shift does not name that zone.  The parser's own matching decides (traditional and simplified, full width,
    spaces, a trailing 區 left out)."""
    from .rules.parser import name_in

    for s in items:
        for n in (s["name"].get("zh"), s["name"].get("en")):
            for zid, z in (zones.items() if isinstance(zones, Mapping) else []):
                names = [zid] + ([z.get("zh"), z.get("en")] if isinstance(z, Mapping) else [])
                hit = next((str(z_n) for z_n in names if n and z_n and name_in(str(z_n), str(n))), None)
                if hit is not None:
                    return (f"shift {s['id']!r}: the name {n!r} holds zone {zid}'s name {hit!r}, so a spoken rule would "
                            f"take it for the zone")
    return None


def camera_overlap(items: list[dict[str, Any]], cameras: list[dict]) -> str | None:
    """As zone_overlap, for camera names: the parser blanks camera names out before it looks for shift names, so a shift
    name holding a camera's name ("Night shift" next to a camera called "Night") could never be said."""
    from .rules.parser import name_in

    for s in items:
        for n in (s["name"].get("zh"), s["name"].get("en")):
            cam = next((c for c in cameras if n and c.get("name") and name_in(str(c["name"]), str(n))), None)
            if cam is not None:
                return (f"shift {s['id']!r}: the name {n!r} holds camera {cam.get('id')}'s name {cam.get('name')!r}, "
                        f"so a spoken rule would take it for the camera")
    return None


def shifts_and_error(cfg: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """(the shifts in force, why the configured ones were not used).  local.yaml's list replaces the base config's
    whole; with neither, DEFAULT_SHIFTS.  A list that does not follow the format (a hand edit) is not used: the
    defaults are, and the error says why, so routing never runs on half a list.  Never raises: settings that cannot be
    read just now (local.yaml held by another program, a base config moved away or broken) give the defaults too, so
    C6's routing (current_shift), the quick picks and rule parsing keep working."""
    try:
        eff = effective(cfg)
    except Exception as e:           # OSError (SettingsBusy too), yaml.YAMLError, ValueError
        why = f"the settings could not be read ({type(e).__name__}); the default shifts are used"
        _warn_once(why)
        return default_shifts(), why
    if eff.get("shifts") is None:
        return default_shifts(), None
    try:
        return check_shifts(eff["shifts"], strict=False, yaml_numbers=True), None
    except ShiftError as e:
        _warn_once(f"the configured shifts are not used ({e}); using the default shifts")
        return default_shifts(), str(e)


_warned: set[str] = set()


def _warn_once(msg: str) -> None:
    """Every request reads the shifts again: one warning per distinct problem, not one per request."""
    if msg not in _warned:
        _warned.add(msg)
        log.warning("%s", msg)


def shifts_of(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    return shifts_and_error(cfg)[0]


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def contains(shift: Mapping[str, Any], minute_of_day: int) -> bool:
    """start included, end excluded; an end before the start runs past midnight."""
    s, e = _minutes(shift["start"]), _minutes(shift["end"])
    return s <= minute_of_day < e if s < e else (minute_of_day >= s or minute_of_day < e)


def current_shift(cfg: Mapping[str, Any], ts: float | None = None) -> str | None:
    """The id of the shift `ts` (local time; default now) falls in, or None.  Overlapping shifts: the first one
    in the list wins.  Reads effective(cfg) on every call, so a shift edit counts at once."""
    t = time.localtime(time.time() if ts is None else ts)
    now = t.tm_hour * 60 + t.tm_min
    return next((s["id"] for s in shifts_of(cfg) if contains(s, now)), None)


# ------------------------------------------------------------------------------------ endpoints
class ShiftsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shifts: list[Any]


def _cfg(request: Request) -> dict:
    rt = current(request.app)
    if rt is None:
        raise HTTPException(503, {"code": "starting", "message": "SayGuard is starting."}, headers={"Retry-After": "2"})
    return rt.cfg


def _answer(cfg: dict) -> dict:
    shifts, error = shifts_and_error(cfg)
    try:
        saved = isinstance(read_local(cfg).get("shifts"), list)
    except OSError:                  # held by another program: error above already says the defaults are in use
        saved = False
    return {"shifts": shifts, "saved": saved, "error": error, "saves_settings": saves_settings(cfg)}


@router.get("")
def get_shifts(request: Request) -> dict:
    return _answer(_cfg(request))


@router.put("")
def put_shifts(body: ShiftsIn, request: Request) -> dict:
    cfg = _cfg(request)
    from .cameras import saved_cameras
    try:
        zones, cams = effective(cfg).get("zones"), saved_cameras(cfg)
    except Exception as e:           # OSError (SettingsBusy too), yaml.YAMLError, ValueError: the names cannot be checked
        raise HTTPException(503, {"code": "config_unreadable", "message": f"The configuration could not be read "
                                  f"({type(e).__name__}); try again once it is fixed."}, headers={"Retry-After": "2"}) from None
    # the names already in force are not checked again: the dashboard's editor changes times only, and a camera or a
    # hand-written name from before must not lock the editor
    known = {str(n) for s in shifts_of(cfg) for n in s["name"].values()}
    try:
        clean = check_shifts(body.shifts, known=known)
        new_names = [{**s, "name": {k: v for k, v in s["name"].items() if v not in known}} for s in clean]
        overlap = zone_overlap(new_names, zones) or camera_overlap(new_names, cams)
        if overlap:
            raise ShiftError(overlap)
    except ShiftError as e:
        raise HTTPException(422, {"code": "invalid_shift", "message": str(e)}) from None
    update_local(cfg, lambda d: d.__setitem__("shifts", clean))     # SettingsOff -> 409 settings_off (create_app)
    log.info("shifts saved: %s", ", ".join(f"{s['id']} {s['start']}-{s['end']}" for s in clean) or "none")
    return _answer(cfg)

"""B12 (#39): shifts in local.yaml (docs/INTERFACES.md, section 2), current_shift, and GET/PUT /api/shifts.

The API tests run the real create_app with the stand-ins of tests/test_cameras.py (no model, no camera)."""
from __future__ import annotations

import json
import time

import pytest
import yaml

from sayguard import cameras, shifts
from sayguard.config import read_local
from sayguard.shifts import DEFAULT_SHIFTS, ShiftError, check_shifts, current_shift
from tests.test_cameras import env, local_file, make_app, owner_client, write_config  # noqa: F401 (fixture)


def at(hhmm: str) -> float:
    """A timestamp today at HH:MM local time."""
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, int(hhmm[:2]), int(hhmm[3:]), 0, 0, 0, -1))


def shift(sid="night", zh="夜班", en="Night shift", start="22:00", end="06:00"):
    return {"id": sid, "name": {"zh": zh, "en": en}, "start": start, "end": end}


# ---------------------------------------------------------------------------------- format
def test_defaults_are_day_evening_and_night():
    assert [(s["name"]["zh"], s["start"], s["end"]) for s in DEFAULT_SHIFTS] == [
        ("早班", "06:00", "14:00"), ("中班", "14:00", "22:00"), ("夜班", "22:00", "06:00")]
    assert check_shifts(DEFAULT_SHIFTS) == DEFAULT_SHIFTS


def test_check_cleans_times_and_names():
    out = check_shifts([{"id": "a1", "name": {"zh": " 早班 ", "en": ""}, "start": "6:00", "end": "24:00"}])
    assert out == [{"id": "a1", "name": {"zh": "早班"}, "start": "06:00", "end": "00:00"}]


@pytest.mark.parametrize("items, words", [
    ("night", "must be a list"),
    ([], "at least one shift"),
    ([shift(sid="Night")], "id must be"),
    ([shift(), shift(zh="大夜", en="Late")], "used twice"),
    ([shift(), shift(sid="late", zh="夜班", en="Late")], "overlaps shift 'night'"),
    ([shift(), shift(sid="late", zh="大夜", en="NIGHT SHIFT")], "overlaps shift 'night'"),
    ([shift(zh="夜", en="")], "2 to 20"),
    ([shift(zh="夜\n班")], "control character"),
    ([shift(zh="", en="")], "needs a name"),
    ([{"id": "x", "name": "夜班", "start": "22:00", "end": "06:00"}], "name must be"),
    ([shift(start="25:00")], "HH:MM"),
    ([shift(end="24:30")], "HH:MM"),
    ([shift(start="7")], "HH:MM"),
    ([shift(start=[7])], "HH:MM"),
    ([shift(start=1441)], "HH:MM"),               # more minutes than a day (an unquoted 24:01)
    ([shift(start="08:00", end="08:00")], "same time"),
    ([shift(start="00:00", end="24:00")], "same time"),
    ([shift(sid=f"s{i}", zh=f"班別{i}", en=f"Shift {i}") for i in range(9)], "at most 8"),
    # round 3: names the parser could not tell apart, and plain words
    ([shift(), shift(sid="late", zh="深夜班", en="Late")], "overlaps shift 'night'"),
    ([shift(), shift(sid="late", zh="大夜", en="Late night shift")], "overlaps shift 'night'"),
    ([shift(sid="a", zh="夜間班", en="Shift A"), shift(sid="b", zh="夜间班", en="Shift B")], "overlaps shift 'a'"),
    ([shift(zh="夜班", en="Alert")], "ordinary rule sentences"),
])
def test_bad_shift_lists_are_refused(items, words):
    with pytest.raises(ShiftError, match=words):
        check_shifts(items)


@pytest.mark.parametrize("hhmm, expected", [
    ("05:59", "night"), ("06:00", "day"), ("13:59", "day"), ("14:00", "evening"), ("21:59", "evening"),
    ("22:00", "night"), ("00:00", "night"),
])
def test_current_shift_follows_the_default_shifts(env, hhmm, expected):
    cfg = {"zones": {}}            # an in-memory config without local_file: no saved shifts, so the defaults
    assert current_shift(cfg, at(hhmm)) == expected


def test_current_shift_first_match_wins_and_gaps_are_none(env):
    cfg = {"shifts": [shift("a", "甲班", "Shift A", "08:00", "12:00"), shift("b", "乙班", "Shift B", "10:00", "13:00")]}
    assert current_shift(cfg, at("10:30")) == "a"
    assert current_shift(cfg, at("12:30")) == "b"
    assert current_shift(cfg, at("13:00")) is None


def test_unreadable_settings_give_the_defaults_and_never_raise(env, monkeypatch):
    """Round 4: GET /api/shifts and current_shift (which C6 calls) must not fail when the settings cannot be read."""
    from sayguard.config import SettingsBusy

    def busy(cfg):
        raise SettingsBusy()
    monkeypatch.setattr(shifts, "effective", busy)
    got, error = shifts.shifts_and_error({})
    assert got == DEFAULT_SHIFTS and "could not be read" in error
    assert current_shift({}, at("23:00")) == "night"


def test_a_hand_edited_bad_list_falls_back_to_the_defaults(env):
    cfg = {"shifts": [shift(start="99:00")]}
    got, error = shifts.shifts_and_error(cfg)
    assert got == DEFAULT_SHIFTS and "HH:MM" in error


# ---------------------------------------------------------------------------------- API
@pytest.fixture
def served(env):
    app, client = make_app(write_config(env))
    yield app, client
    cameras.stop_current(app, wait_s=1)


def test_get_shows_the_defaults_until_some_are_saved(served):
    _, client = served
    res = client.get("/api/shifts").json()
    assert res["shifts"] == DEFAULT_SHIFTS and res["saved"] is False and res["error"] is None
    assert res["saves_settings"] is True


def test_put_saves_to_local_yaml_and_current_shift_follows_at_once(served, env):
    app, client = served
    new = [shift("day", "早班", "Day shift", "07:00", "15:00"), shift("night", "夜班", "Night shift", "23:00", "07:00")]
    res = client.put("/api/shifts", json={"shifts": new})
    assert res.status_code == 200, res.text
    assert res.json()["shifts"] == new and res.json()["saved"] is True
    saved = yaml.safe_load(local_file(env).read_text(encoding="utf-8"))
    assert saved["shifts"] == new
    cfg = app.state.runtime.cfg                      # no rebuild: the same Runtime reads the new shifts
    assert current_shift(cfg, at("06:30")) == "night" and current_shift(cfg, at("07:00")) == "day"
    assert current_shift(cfg, at("16:00")) is None
    assert client.get("/api/shifts").json()["shifts"] == new


def test_put_keeps_the_other_saved_settings(served, env):
    _, client = served
    client.post("/api/cameras", json={"name": "Dock", "zone": "yard", "brand": "custom",
                                      "source": "rtsp://192.0.2.20:554/live"})
    client.put("/api/shifts", json={"shifts": DEFAULT_SHIFTS[:1]})
    saved = read_local({"local_file": "@work/state-t/local.yaml"})
    assert [c["id"] for c in saved["cameras"]] == ["cam01", "cam02"] and saved["shifts"] == DEFAULT_SHIFTS[:1]


def test_a_bad_put_is_a_422_with_a_code_and_saves_nothing(served, env):
    _, client = served
    res = client.put("/api/shifts", json={"shifts": [shift(start="08:00", end="08:00")]})
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_shift"
    assert not local_file(env).exists() or "shifts" not in yaml.safe_load(local_file(env).read_text(encoding="utf-8"))
    assert client.put("/api/shifts", json={"shifts": [], "extra": 1}).status_code == 422


def test_a_shift_named_like_a_zone_is_refused(served):
    """Round 2: shift names are looked for outside zone names, so a shift called 大門 (the gate's name) could never be
    said; 大門班 or "Gate shift" hold it."""
    _, client = served
    for name in ({"zh": "大門"}, {"zh": "大門班"}, {"en": "Gate shift"}, {"zh": "堆置场"}):
        res = client.put("/api/shifts", json={"shifts": [{"id": "x", "name": name, "start": "08:00", "end": "17:00"}]})
        assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_shift", (name, res.text)
        assert "zone" in res.json()["detail"]["message"]


def test_a_shift_name_inside_a_zone_name_is_fine(env):
    """Round 5: a zone 夜班休息區 in the base config made every PUT refuse the shift 夜班, so the editor could never save.
    Only a zone name inside a shift name breaks parsing (the zone is blanked out first)."""
    zones = {"gate": {"en": "Gate", "zh": "大門"}, "rest": {"en": "Night Rest Room", "zh": "夜班休息區"}}
    app, client = make_app(write_config(env, zones=zones))
    try:
        res = client.put("/api/shifts", json={"shifts": DEFAULT_SHIFTS})
        assert res.status_code == 200, res.text
        rule = client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"}).json()["rule"]
        assert rule["time_window"] == {"start": "22:00", "end": "06:00"} and rule["zones"] == ["gate"]
        rule = client.post("/api/rules/parse", json={"text": "夜班休息區有人就通知"}).json()["rule"]
        assert rule["time_window"] is None and rule["zones"] == ["rest"]
    finally:
        cameras.stop_current(app, wait_s=1)


def test_unquoted_times_in_a_hand_written_local_yaml_count(served, env):
    """Round 6: YAML 1.1 reads an unquoted 23:00 as the base-60 number 1380 (07:00 stays text); the whole list used to be
    refused and the defaults used instead."""
    app, client = served
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("shifts:\n  - id: night\n    name: {zh: 夜班, en: Night shift}\n    start: 23:00\n    end: 07:00\n",
                  encoding="utf-8")
    res = client.get("/api/shifts").json()
    assert res["error"] is None and res["shifts"][0]["start"] == "23:00" and res["shifts"][0]["end"] == "07:00"
    rule = client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"}).json()["rule"]
    assert rule["time_window"] == {"start": "23:00", "end": "07:00"}
    assert current_shift(app.state.runtime.cfg, at("23:30")) == "night"


def test_small_numbers_are_no_times(served, env):
    """Round 7: 0-59 were read as minutes (start: 22 became 00:22, a window of almost a day). Only an unquoted H:MM in
    YAML (a base-60 number of at least 60) is taken back; a JSON number is refused."""
    with pytest.raises(ShiftError, match="as text"):
        check_shifts([shift(start=22, end=6)], yaml_numbers=True)
    assert check_shifts([shift(start=1380, end="07:00")], yaml_numbers=True)[0]["start"] == "23:00"
    with pytest.raises(ShiftError, match="as text"):
        check_shifts([shift(start=1380, end="07:00")])                # from JSON: no number is a time
    _, client = served
    res = client.put("/api/shifts", json={"shifts": [shift(start=7, end="14:00")]})
    assert res.status_code == 422 and "as text" in res.json()["detail"]["message"]
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("shifts:\n  - {id: night, name: {zh: 夜班}, start: 22, end: 6}\n", encoding="utf-8")
    got = client.get("/api/shifts").json()
    assert got["shifts"] == DEFAULT_SHIFTS and "as text" in got["error"]


def test_a_hand_written_list_is_checked_for_the_format_only(served, env):
    """Round 7: names the parser could mix up (夜班 / 大夜班) or plain words (AM / PM) made the whole hand-written list
    fall back to the defaults, also for C6's routing."""
    app, client = served
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("shifts:\n"
                  "  - {id: day, name: {zh: 早班}, start: '06:00', end: '14:00'}\n"
                  "  - {id: night, name: {zh: 夜班}, start: '22:00', end: '02:00'}\n"
                  "  - {id: late, name: {zh: 大夜班}, start: '02:00', end: '06:00'}\n"
                  "  - {id: am, name: {en: AM}, start: '14:00', end: '18:00'}\n", encoding="utf-8")
    got = client.get("/api/shifts").json()
    assert got["error"] is None and [s["id"] for s in got["shifts"]] == ["day", "night", "late", "am"]
    assert current_shift(app.state.runtime.cfg, at("03:00")) == "late"
    # the editor sends the same names back with new times: accepted, although 夜班 / 大夜班 overlap
    sent = [dict(s) for s in got["shifts"]]
    sent[0]["end"] = "13:00"
    assert client.put("/api/shifts", json={"shifts": sent}).status_code == 200
    # a new name is still checked
    sent.append({"id": "deep", "name": {"zh": "深夜班"}, "start": "01:00", "end": "03:00"})
    assert client.put("/api/shifts", json={"shifts": sent}).status_code == 422


def test_a_camera_from_before_b12_named_inside_a_shift_name_stays_editable(env):
    """Round 7: a camera "Night" saved before B12 could neither be moved nor be renamed by the dashboard (it sends the
    name back), and the shift editor could never save."""
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("cameras:\n  - {id: cam01, name: Gate, zone: gate, source: 'rtsp://192.0.2.1:554/live'}\n"
                  "  - {id: cam02, name: Night, zone: gate, source: 'rtsp://192.0.2.2:554/live'}\ncamera_next: 3\n",
                  encoding="utf-8")
    app, client = make_app(write_config(env))
    try:
        assert client.patch("/api/cameras/cam02", json={"name": "Night", "zone": "yard"}).status_code == 200
        assert client.put("/api/shifts", json={"shifts": DEFAULT_SHIFTS}).status_code == 200
        res = client.patch("/api/cameras/cam01", json={"name": "Night"})           # a new name is checked
        assert res.status_code == 422 and res.json()["detail"]["code"] == "camera_name_is_shift"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_broken_character_in_a_name_is_refused_and_the_shifts_still_read(served):
    """Round 14: a lone UTF-16 half was saved, and every GET /api/shifts answered 500 from then on."""
    _, client = served
    bad = [dict(s) for s in DEFAULT_SHIFTS]
    bad[0] = {**bad[0], "name": {"zh": "早班\ud83d", "en": "Day shift"}}
    # sent as JSON text with the escape, as a client could: json= cannot encode the half
    res = client.put("/api/shifts", content=json.dumps({"shifts": bad}), headers={"content-type": "application/json"})
    assert res.status_code == 422 and "broken character" in res.json()["detail"]["message"], res.text
    assert client.get("/api/shifts").status_code == 200


def test_the_overlap_check_does_not_depend_on_the_order(served):
    """Round 8: a new name was only compared with the names before it, and the same name twice passed."""
    _, client = served
    night2 = {"id": "n2", "name": {"en": "Night shift 2"}, "start": "02:00", "end": "04:00"}
    for order in ([night2] + DEFAULT_SHIFTS, DEFAULT_SHIFTS + [night2]):
        res = client.put("/api/shifts", json={"shifts": order})
        assert res.status_code == 422 and "overlaps" in res.json()["detail"]["message"], res.text
    twice = DEFAULT_SHIFTS + [{"id": "n3", "name": {"zh": "夜班"}, "start": "02:00", "end": "04:00"}]
    assert client.put("/api/shifts", json={"shifts": twice}).status_code == 422


def test_put_answers_503_when_the_base_config_is_broken(served, env):
    """Round 7: PUT read the base config outside any error handling (500)."""
    _, client = served
    (env / "t.yaml").write_text("zones: [unclosed\n", encoding="utf-8")
    res = client.put("/api/shifts", json={"shifts": DEFAULT_SHIFTS})
    assert res.status_code == 503 and res.json()["detail"]["code"] == "config_unreadable"


def test_a_shift_name_holding_a_camera_name_is_refused(served):
    """Round 6: camera names are blanked out before shift names are looked for, so a shift "Dock shift" next to a camera
    called "Dock" could never be said."""
    _, client = served
    assert client.post("/api/cameras", json={"name": "Dock", "zone": "yard", "brand": "custom",
                                             "source": "rtsp://192.0.2.20:554/live"}).status_code == 201
    res = client.put("/api/shifts", json={"shifts": [{"id": "d", "name": {"en": "Dock shift"}, "start": "08:00",
                                                       "end": "17:00"}]})
    assert res.status_code == 422 and "camera cam02" in res.json()["detail"]["message"], res.text
    assert client.put("/api/shifts", json={"shifts": [{"id": "d", "name": {"en": "Yard crew"}, "start": "08:00",
                                                       "end": "17:00"}]}).status_code == 422     # zone yard / Yard


def test_saved_is_false_while_local_yaml_has_no_list(served, env):
    _, client = served
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("shifts: null\n", encoding="utf-8")
    res = client.get("/api/shifts").json()
    assert res["saved"] is False and res["shifts"] == DEFAULT_SHIFTS


def test_parsing_falls_back_to_the_default_shifts_when_the_settings_cannot_be_read(served, monkeypatch):
    """Round 2: a local.yaml held by another program (or a base config moved away) must not stop rule parsing."""
    from sayguard.config import SettingsBusy
    _, client = served

    def busy(cfg):
        raise SettingsBusy()
    monkeypatch.setattr(shifts, "shifts_of", busy)
    res = client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"})
    assert res.status_code == 200, res.text
    assert res.json()["rule"]["time_window"] == {"start": "22:00", "end": "06:00"}

    def gone(cfg):
        raise FileNotFoundError("t.yaml")
    monkeypatch.setattr(shifts, "shifts_of", gone)
    assert client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"}).status_code == 200


def test_parsing_survives_a_base_config_hand_edited_into_invalid_yaml(served, env):
    """Round 3: the base file broken while SayGuard runs (YAMLError, or a top level that is no mapping)."""
    app, client = served
    base = env / "t.yaml"
    for broken in ("zones: [unclosed\n", "- just\n- a list\n"):
        base.write_text(broken, encoding="utf-8")
        res = client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"})
        assert res.status_code == 200, (broken, res.text)
        assert res.json()["rule"]["time_window"] == {"start": "22:00", "end": "06:00"}
        got = client.get("/api/shifts")              # round 4: the quick picks still come
        assert got.status_code == 200 and got.json()["shifts"] == DEFAULT_SHIFTS and got.json()["error"]


def test_parse_answers_which_problems_are_only_about_the_time(served):
    _, client = served
    res = client.post("/api/rules/parse", json={"text": "夜班結束後大門不能有人"}).json()
    assert res["time_problems"] and set(res["time_problems"]) <= set(res["problems"])
    assert client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"}).json()["time_problems"] == []


def test_put_needs_a_login(served):
    app, _ = served
    from fastapi.testclient import TestClient
    anon = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50001))
    assert anon.put("/api/shifts", json={"shifts": DEFAULT_SHIFTS}).status_code == 401


def test_a_config_without_local_file_answers_settings_off(env):
    app, client = make_app(write_config(env, local_file=None))
    try:
        assert client.get("/api/shifts").json()["shifts"] == DEFAULT_SHIFTS
        res = client.put("/api/shifts", json={"shifts": DEFAULT_SHIFTS})
        assert res.status_code == 409 and res.json()["detail"]["code"] == "settings_off"
    finally:
        cameras.stop_current(app, wait_s=1)


# ---------------------------------------------------------------------------------- dashboard texts
def test_b12_texts_exist_in_english_and_chinese():
    """The shift picks and editor, the sensitivity switch and the zone names (web/app.js) build some keys from
    variables (t(`sens_${lv}`)), which the B6 check of used keys cannot see: every B12 key is in both languages."""
    from tests.test_camera_dialog import APP, EN, ZH
    b12 = {k for k in EN if k.startswith(("shift_", "sens_", "cam_zone"))}
    assert {"shift_edit", "shift_err_invalid", "sens_low", "sens_medium", "sens_high", "sens_low_tip",
            "cam_zones_title", "cam_zone_zh", "cam_zone_en"} <= b12
    assert b12 - ZH == set()
    for lv in ("low", "medium", "high"):
        assert f"sens_{lv}" in EN and f"sens_{lv}_tip" in EN
    for lang in ("zh", "en"):
        assert f"cam_zone_{lang}" in EN
    assert "t(`sens_${lv}`)" in APP and "t(`cam_zone_${lang}`)" in APP
    assert "sens_low_tip_site" in EN and "sens_low_tip_site" in ZH


def test_a_picked_time_settles_the_time_problems_on_the_card():
    """Round 2: a card showing 「夜班結束後」 stayed blocked after the owner picked a shift.  The card now drops the
    parse answer's time_problems once a time is picked (renderProposal), and lets the rule be activated."""
    from tests.test_camera_dialog import APP
    body = APP[APP.index("function renderProposal()"):APP.index("async function activateProposal()")]
    assert "res.time_problems" in body and "P.timePicked" in body
    picks = APP[APP.index("function shiftPicks(r)"):APP.index("function shiftErr(e)")]
    assert "S.proposal.timePicked = true" in picks
    # round 7: while the time is a problem, no pick shows as chosen ("any time" made an all-day rule look intended)
    assert "const on = !open &&" in picks

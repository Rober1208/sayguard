"""B12 (#39): renaming a zone (PATCH /api/zones/{id}) saves the names in local.yaml and rebuilds, so the dashboard
shows them (config_id changes) and the rule parser understands rules spoken with them.

Real create_app, local.yaml and rebuild, with the stand-ins of tests/test_cameras.py (no model, no camera); the
language model is reported unavailable there, so /api/rules/parse runs the rule extractor."""
from __future__ import annotations

import pytest
import yaml
from fastapi.testclient import TestClient

from sayguard import cameras
from sayguard.config import load_config
from sayguard.runtime import current
from sayguard.server import create_app
from tests.test_cameras import env, local_file, make_app, owner_client, write_config  # noqa: F401 (fixture)


@pytest.fixture
def served(env):
    app, client = make_app(write_config(env))
    yield app, client
    cameras.stop_current(app, wait_s=1)


def saved(env) -> dict:
    return yaml.safe_load(local_file(env).read_text(encoding="utf-8"))


def test_a_renamed_zone_is_saved_shown_and_understood(served, env):
    app, client = served
    before = client.get("/api/config").json()
    assert before["zones"]["yard"] == {"en": "Yard", "zh": "堆置場"}
    res = client.patch("/api/zones/yard", json={"zh": "卸貨區", "en": "Unloading Bay"})
    assert res.status_code == 200, res.text
    assert res.json() == {"id": "yard", "zh": "卸貨區", "en": "Unloading Bay"}
    assert saved(env)["zones"] == {"yard": {"zh": "卸貨區", "en": "Unloading Bay"}}
    after = client.get("/api/config").json()
    assert after["zones"]["yard"] == {"en": "Unloading Bay", "zh": "卸貨區"}
    assert after["zones"]["gate"] == {"en": "Gate", "zh": "大門"}       # the other zone is untouched
    assert after["config_id"] != before["config_id"]                    # open dashboards redraw
    assert client.get("/api/state").json()["config_id"] == after["config_id"]
    # spoken with the new name, in both languages
    zh = client.post("/api/rules/parse", json={"text": "夜間卸貨區有人沒戴安全帽超過5秒要警報"}).json()
    assert zh["rule"]["zones"] == ["yard"] and zh["rule"]["type"] == "no_helmet"
    assert zh["rule"]["min_duration_s"] == 5 and zh["rule"]["time_window"] == {"start": "22:00", "end": "06:00"}
    en = client.post("/api/rules/parse", json={"text": "Alert if anyone is in the unloading bay"}).json()
    assert en["rule"]["zones"] == ["yard"] and en["rule"]["type"] == "person_present"
    # still there after a restart (load_config reads local.yaml again)
    assert load_config(current(app).config_path)["zones"]["yard"]["zh"] == "卸貨區"


def test_one_name_only_keeps_the_other(served, env):
    _, client = served
    assert client.patch("/api/zones/yard", json={"zh": "卸貨區"}).json() == {"id": "yard", "zh": "卸貨區", "en": "Yard"}
    assert client.patch("/api/zones/yard", json={"en": "Bay"}).json() == {"id": "yard", "zh": "卸貨區", "en": "Bay"}
    assert saved(env)["zones"] == {"yard": {"zh": "卸貨區", "en": "Bay"}}


def test_a_camera_can_be_pointed_at_the_renamed_zone(served):
    _, client = served
    client.patch("/api/zones/yard", json={"zh": "卸貨區"})
    res = client.patch("/api/cameras/cam01", json={"zone": "yard"})
    assert res.status_code == 200 and res.json()["zone"] == "yard"
    cam = client.get("/api/config").json()["cameras"][0]
    assert cam["zone"] == "yard"
    # before, no camera was in the yard, so a rule for it covered nothing ("no camera matches this scope")
    res = client.post("/api/rules/parse", json={"text": "卸貨區有人就通知"}).json()
    assert res["rule"]["zones"] == ["yard"] and res["problems"] == []


def test_the_speech_model_takes_the_new_words(served):
    app, client = served
    app.state.asr = "loaded"
    client.patch("/api/zones/yard", json={"zh": "卸貨區"})
    assert app.state.asr is None            # site_vocabulary changed: Whisper's prompt is built again


@pytest.mark.parametrize("body, code", [
    ({}, "invalid_zone_name"),
    ({"zh": None}, "invalid_zone_name"),
    ({"zh": "  "}, "invalid_zone_name"),
    ({"zh": "區"}, "invalid_zone_name"),
    ({"en": "x" * 41}, "invalid_zone_name"),
    ({"zh": "卸貨\n區"}, "invalid_zone_name"),
    ({"zh": "大門"}, "duplicate_zone_name"),          # the other zone's zh name
    ({"en": "GATE"}, "duplicate_zone_name"),          # ... its en name, in any case
    ({"zh": "ｇａｔｅ"}, "duplicate_zone_name"),      # ... full-width, as a Taiwanese IME types it
    ({"en": "gate"}, "duplicate_zone_name"),          # ... its id
    # round 1 of the review: names the parser itself would mix up with the gate
    ({"zh": "大門區"}, "duplicate_zone_name"),        # a trailing 區 is optional, so 「大門」 finds this one too
    ({"zh": "大門外"}, "duplicate_zone_name"),        # 「大門外」 also holds 大門
    ({"zh": "大门"}, "duplicate_zone_name"),          # simplified
    ({"en": "Ga te"}, "duplicate_zone_name"),         # spaces match nothing
])
def test_bad_names_are_a_422_and_save_nothing(served, env, body, code):
    app, client = served
    first = current(app)
    res = client.patch("/api/zones/yard", json=body)
    assert res.status_code == 422, res.text
    assert res.json()["detail"]["code"] == code
    assert not local_file(env).exists()
    assert current(app) is first             # nothing was rebuilt


def test_a_clash_names_the_other_zone_and_unrelated_names_pass(served):
    _, client = served
    res = client.patch("/api/zones/yard", json={"zh": "大門區"})
    assert "gate" in res.json()["detail"]["message"] and "大門" in res.json()["detail"]["message"]
    # the parser finds a name anywhere in a sentence, so "Gate" inside "Gatehouse Yard" would cover the gate too
    assert client.patch("/api/zones/yard", json={"en": "Gatehouse Yard"}).status_code == 422
    assert client.patch("/api/zones/yard", json={"zh": "後院", "en": "Back Yard"}).status_code == 200


@pytest.mark.parametrize("body, code", [
    ({"zh": "夜班區"}, "zone_name_is_shift"),       # 「夜班」 alone would name this zone (trailing 區 optional)
    ({"zh": "早班"}, "zone_name_is_shift"),
    ({"en": "Day"}, "zone_name_is_shift"),        # found inside "Day shift"
    ({"en": "Night"}, "invalid_zone_name"),       # inside "Night shift" too, but first "at Night" is "at night" (round 12)
    ({"en": "in"}, "invalid_zone_name"),           # found in "within": nearly every English rule would cover it
    ({"en": "Hat"}, "invalid_zone_name"),          # "hard hat"
    ({"zh": "安全"}, "invalid_zone_name"),          # 安全帽
    # round 4: general words for people and places, and names that carry a time
    ({"zh": "人員區"}, "invalid_zone_name"),
    ({"en": "Person"}, "invalid_zone_name"),
    ({"en": "Area"}, "invalid_zone_name"),
    ({"zh": "夜間停車場"}, "invalid_zone_name"),
    ({"en": "After Hours Store"}, "invalid_zone_name"),
    ({"en": "Overnight Store"}, "invalid_zone_name"),
    ({"zh": "下班後休息室"}, "invalid_zone_name"),
    # round 9: words the parser reads as the rule's kind, count or severity (安全帽倉庫 → a hard-hat rule, 記錄室 → log only)
    ({"en": "Helmet Store"}, "invalid_zone_name"),
    ({"zh": "安全帽倉庫"}, "invalid_zone_name"),
    ({"zh": "記錄室"}, "invalid_zone_name"),
    ({"zh": "超過3人區"}, "invalid_zone_name"),
    ({"zh": "禁止進入區"}, "invalid_zone_name"),
    ({"en": "Night Store"}, "invalid_zone_name"),   # round 12: "at Night Store" holds "at night"
])
def test_names_that_would_take_over_spoken_rules_are_refused(served, env, body, code):
    """Round 2 of the review: a zone named after a shift, or after a word every rule sentence has."""
    app, client = served
    first = current(app)
    res = client.patch("/api/zones/yard", json=body)
    assert res.status_code == 422 and res.json()["detail"]["code"] == code, res.text
    assert current(app) is first and not local_file(env).exists()


@pytest.mark.parametrize("name", ["Night", "夜班", "Day shift"])
def test_a_camera_named_inside_a_shift_name_is_refused(served, name):
    """Round 6: a camera "Night" swallowed every spoken "night shift" (camera names are blanked out first)."""
    _, client = served
    body = {"name": name, "zone": "yard", "brand": "custom", "source": "rtsp://192.0.2.20:554/live"}
    res = client.post("/api/cameras", json=body)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "camera_name_is_shift", res.text
    res = client.patch("/api/cameras/cam01", json={"name": name})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "camera_name_is_shift"
    assert client.patch("/api/cameras/cam01", json={"name": "Night Gate Cam"}).status_code == 200   # holds no shift name
    # round 10: an unknown camera is a 404 whatever the name
    res = client.patch("/api/cameras/nope", json={"name": name})
    assert res.status_code == 404 and res.json()["detail"]["code"] == "unknown_camera", res.text


def test_numbered_zones_whose_names_hold_each_other_can_still_be_renamed(env):
    """Round 8: the zone's own id and its unchanged name were checked too, so aisle_10 (its id holds aisle_1) and a
    gate next to "Gate 2" could never be renamed."""
    zones = {"aisle_1": {"en": "Aisle 1", "zh": "1號走道"}, "aisle_10": {"en": "Aisle 10", "zh": "10號走道"},
             "gate": {"en": "Gate", "zh": "大門"}, "gate2": {"en": "Gate 2", "zh": "二號門"}}
    cams = [{"id": "cam01", "name": "Cam A", "zone": "aisle_1", "source": "rtsp://192.0.2.1:554/live"}]
    app, client = make_app(write_config(env, zones=zones, cameras=cams))
    try:
        assert client.patch("/api/zones/aisle_10", json={"zh": "十號通道"}).status_code == 200
        assert client.patch("/api/zones/aisle_1", json={"zh": "一號通道"}).status_code == 200
        assert client.patch("/api/zones/gate2", json={"zh": "側門區"}).status_code == 200
        assert client.patch("/api/zones/gate", json={"zh": "正門"}).status_code == 200
        # a new name is still checked: "Gate" would be found in "Gate 2"
        res = client.patch("/api/zones/aisle_1", json={"en": "Gate"})
        assert res.status_code == 422 and res.json()["detail"]["code"] == "duplicate_zone_name"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_broken_character_in_a_zone_name_is_a_422(served, env):
    """Round 14: a lone UTF-16 half (sent as JSON text with the escape) was a 500."""
    import json
    _, client = served
    res = client.patch("/api/zones/yard", content=json.dumps({"zh": "\ud83d卸貨"}),
                       headers={"content-type": "application/json"})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_zone_name", res.text
    assert not local_file(env).exists()


def test_an_object_in_a_zone_name_is_fine(served):
    """Round 9: objects are looked for outside zone names, so a forklift parking zone changes no spoken rule."""
    app, client = served
    res = client.patch("/api/zones/yard", json={"zh": "堆高機停放區", "en": "Forklift Parking"})
    assert res.status_code == 200, res.text
    rule = client.post("/api/rules/parse", json={"text": "堆高機停放區有人進入就通知我"}).json()["rule"]
    assert rule["type"] == "person_present" and rule["zones"] == ["yard"] and rule["object"] is None


def test_a_zone_name_that_only_raises_the_severity_is_fine(served):
    """Round 11: 緊急出口 / "Danger Zone" are common names; rules about them are high, which the card shows."""
    _, client = served
    res = client.patch("/api/zones/yard", json={"zh": "緊急出口", "en": "Danger Zone"})
    assert res.status_code == 200, res.text
    rule = client.post("/api/rules/parse", json={"text": "緊急出口有人進入就通知我"}).json()["rule"]
    assert rule["type"] == "person_present" and rule["zones"] == ["yard"] and rule["severity"] == "high"


def test_renaming_a_zone_to_its_own_names_rebuilds_nothing(served):
    app, client = served
    first = current(app)
    res = client.patch("/api/zones/yard", json={"zh": "堆置場", "en": "Yard"})
    assert res.status_code == 200 and res.json() == {"id": "yard", "zh": "堆置場", "en": "Yard"}
    assert current(app) is first


def test_a_zone_name_that_holds_a_shift_name_is_fine(served):
    """Round 5: only a zone name found inside a shift name takes the shift (夜班區: its 區 is optional); 夜班休息區 does
    not, and a sentence about the night shift still gets the night window."""
    _, client = served
    assert client.patch("/api/zones/yard", json={"zh": "夜班休息區"}).status_code == 200
    rule = client.post("/api/rules/parse", json={"text": "夜班大門有人就通知"}).json()["rule"]
    assert rule["time_window"] == {"start": "22:00", "end": "06:00"} and rule["zones"] == ["gate"]


def test_a_camera_name_in_another_zone_is_refused_and_in_this_zone_is_fine(served):
    """Round 3: a zone named like a camera elsewhere scoped every rule to that camera AND this zone (no camera)."""
    _, client = served
    client.post("/api/cameras", json={"name": "Dock Cam", "zone": "gate", "brand": "custom",
                                      "source": "rtsp://192.0.2.20:554/live"})
    res = client.patch("/api/zones/yard", json={"en": "Dock Cam"})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "duplicate_zone_name", res.text
    assert "cam02" in res.json()["detail"]["message"]
    client.patch("/api/cameras/cam02", json={"zone": "yard"})          # now the camera is in the yard
    assert client.patch("/api/zones/yard", json={"en": "Dock Cam Yard"}).status_code == 200
    rule = client.post("/api/rules/parse", json={"text": "Alert if anyone is in the Dock Cam Yard"}).json()
    assert rule["rule"]["zones"] == ["yard"] and rule["problems"] == []


@pytest.mark.parametrize("text, want", [
    ("zones:\n  yard: {zh: 123}\n", {"en": "Yard", "zh": "堆置場"}),               # a name that is no text
    ("zones:\n  yard: {zh: [a, b], en: New Yard}\n", {"en": "New Yard", "zh": "堆置場"}),
])
def test_hand_edited_zone_names_that_cannot_be_used_are_left_out(env, text, want):
    """Round 3: {yard: {zh: 123}} in local.yaml crashed parsing and renaming (500)."""
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text(text, encoding="utf-8")
    app, client = make_app(write_config(env))
    try:
        assert client.get("/api/config").json()["zones"]["yard"] == want
        assert client.post("/api/rules/parse", json={"text": "大門有人就通知"}).status_code == 200
        assert client.patch("/api/zones/yard", json={"zh": "後院"}).status_code == 200
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_bad_zone_entry_saved_before_the_start_breaks_nothing(env):
    """Round 2: zones {yard: "Yard2"} in local.yaml at start-up used to crash parsing (500) and, on a rename, the rebuild
    (every camera stopped).  The entry is now left out on load, and the rename replaces it."""
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("zones:\n  yard: Yard2\n", encoding="utf-8")
    app, client = make_app(write_config(env))
    try:
        assert client.get("/api/config").json()["zones"]["yard"] == {"en": "Yard", "zh": "堆置場"}
        res = client.post("/api/rules/parse", json={"text": "堆置場有人就通知"})
        assert res.status_code == 200 and res.json()["rule"]["zones"] == ["yard"]
        res = client.patch("/api/zones/yard", json={"zh": "卸貨區"})
        assert res.status_code == 200, res.text
        assert current(app).config_error is None
        assert client.patch("/api/cameras/cam01", json={"name": "Gate 2"}).status_code == 200
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_hand_edited_entry_that_is_no_mapping_is_replaced_by_the_rename(served, env):
    _, client = served
    lf = local_file(env)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("zones:\n  yard: Yard2\n", encoding="utf-8")
    res = client.patch("/api/zones/yard", json={"zh": "卸貨區"})
    assert res.status_code == 200, res.text
    assert saved(env)["zones"] == {"yard": {"zh": "卸貨區"}}
    assert res.json() == {"id": "yard", "zh": "卸貨區", "en": "Yard"}


def test_unknown_zone_and_unknown_fields(served):
    _, client = served
    res = client.patch("/api/zones/dock", json={"zh": "碼頭區"})
    assert res.status_code == 404 and res.json()["detail"]["code"] == "unknown_zone"
    assert client.patch("/api/zones/yard", json={"zh": "卸貨區", "polygon": []}).status_code == 422


def test_renaming_needs_a_login(served):
    app, _ = served
    anon = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50001))
    assert anon.patch("/api/zones/yard", json={"zh": "卸貨區"}).status_code == 401


def test_a_rename_is_a_rebuilding_write():
    assert not cameras.takes_shared_hold("PATCH", "/api/zones/yard")
    assert cameras.takes_shared_hold("PUT", "/api/shifts")


def test_a_config_without_local_file_answers_settings_off(env):
    app, client = make_app(write_config(env, local_file=None))
    try:
        res = client.patch("/api/zones/yard", json={"zh": "卸貨區"})
        assert res.status_code == 409 and res.json()["detail"]["code"] == "settings_off"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_site_mode_answers_409(env):
    path = write_config(env, site={"calibration": "x"})
    app = create_app(type("P", (), {"cfg": load_config(path), "stop": lambda self: None})())
    client = owner_client(app)
    res = client.patch("/api/zones/yard", json={"zh": "卸貨區"})
    assert res.status_code == 409 and res.json()["detail"]["code"] == "site_mode"

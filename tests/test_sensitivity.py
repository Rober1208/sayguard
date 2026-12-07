"""B12 (#39): a rule's sensitivity (low / medium / high), switched on its card through PATCH /api/rules/{id}.

Acceptance 2: switching it changes min_duration_s and the change is saved (rules.json, read back by a new engine).
medium is how every rule worked before B12; low also counts only confident detections (per-camera mode).  The engine
parts use hand-built Person/Detection objects as tests/test_rules_engine.py does; the API parts the real create_app
with the stand-ins of tests/test_cameras.py."""
from __future__ import annotations

import json

import pytest

from sayguard import cameras
from sayguard.rules import Rule, RuleEngine
from sayguard.runtime import current
from sayguard.tracking import CameraTracker
from sayguard.types import Detection
from tests.test_cameras import env, make_app, write_config  # noqa: F401 (fixture)
from tests.test_rules_engine import CAMS, fire_times, make_engine, person, steady


def rule(**kw) -> Rule:
    return Rule(**{"name": "r", "type": "person_present", "cameras": ["cam03"], "min_duration_s": 2.0, **kw})


# ---------------------------------------------------------------------------------- the rule
def test_a_rule_saved_without_it_is_medium_and_counts_every_detection():
    r = Rule(**json.loads('{"name": "old", "type": "no_helmet", "min_duration_s": 2.0}'))
    assert r.sensitivity == "medium" and r.min_conf == 0 and r.min_duration_s == 2.0


@pytest.mark.parametrize("path, durations", [
    (["high", "low", "medium"], [1.0, 4.0, 2.0]),
    (["low", "low", "high", "medium"], [4.0, 4.0, 1.0, 2.0]),
])
def test_switching_rescales_from_the_medium_duration(path, durations):
    r = rule()
    got = []
    for level in path:
        r = r.at_sensitivity(level)
        got.append(r.min_duration_s)
    assert got == durations


def test_a_spoken_duration_is_the_medium_value_and_never_drifts():
    r = rule(min_duration_s=0.3)                 # not exact in binary: halving and doubling still are
    for _ in range(50):
        r = r.at_sensitivity("high").at_sensitivity("low")
    assert r.at_sensitivity("medium").min_duration_s == 0.3


def test_an_unknown_level_is_refused():
    with pytest.raises(ValueError):
        rule().at_sensitivity("max")


def test_a_duration_that_would_become_infinite_is_refused():
    """Round 1 of the review: 1e308 s switched to low was saved as Infinity, which JSON cannot carry, and every
    GET /api/rules failed from then on."""
    with pytest.raises(ValueError):
        rule(min_duration_s=1e308).at_sensitivity("low")
    with pytest.raises(ValueError):
        rule(min_duration_s=float("inf"))


# ---------------------------------------------------------------------------------- the engine
def test_switching_is_saved_in_rules_json_and_read_back(tmp_path):
    path = tmp_path / "rules.json"
    eng = make_engine(rule(id="r1"), path=path)
    assert eng.set_sensitivity("r1", "high").min_duration_s == 1.0
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved[0]["sensitivity"] == "high" and saved[0]["min_duration_s"] == 1.0
    again = RuleEngine(CAMS, path)
    again.load()
    assert again.rules["r1"].sensitivity == "high" and again.rules["r1"].min_duration_s == 1.0
    assert eng.set_sensitivity("nope", "low") is None


def test_a_failed_save_leaves_the_rule_as_it_was(tmp_path, monkeypatch):
    eng = make_engine(rule(id="r1"), path=tmp_path / "rules.json")
    monkeypatch.setattr(eng, "_write", lambda rules: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        eng.set_sensitivity("r1", "low")
    assert eng.rules["r1"].sensitivity == "medium" and eng.rules["r1"].min_duration_s == 2.0


def test_high_fires_in_half_the_time_and_low_in_twice():
    frames = steady(0.0, 6.0)
    assert fire_times(make_engine(rule()), frames)[:1] == [2.0]
    assert fire_times(make_engine(rule().at_sensitivity("high")), frames)[:1] == [1.0]
    assert fire_times(make_engine(rule().at_sensitivity("low")), frames)[:1] == [4.0]


def faint_person(conf: float):
    p = person()
    p.conf = conf
    return p


def test_low_uses_the_trackers_own_confident_threshold():
    from sayguard.rules.model import SENSITIVITY_MIN_CONF
    from sayguard.tracking import LOW_CONF
    assert SENSITIVITY_MIN_CONF == {"low": LOW_CONF, "medium": 0.0, "high": 0.0}


def test_low_skips_people_the_detector_is_unsure_of():
    frames = steady(0.0, 6.0, people=[faint_person(0.3)])
    assert fire_times(make_engine(rule()), frames)                                    # medium: counted
    assert fire_times(make_engine(rule().at_sensitivity("high")), frames)            # high: counted
    assert fire_times(make_engine(rule().at_sensitivity("low")), frames) == []       # low: not counted
    sure = steady(0.0, 6.0, people=[faint_person(0.6)])
    assert fire_times(make_engine(rule().at_sensitivity("low")), sure)[:1] == [4.0]


def test_low_still_fires_when_one_frame_in_two_is_faint():
    """A confidence flickering around the cut must not keep restarting the hold: the dropout grace covers a faint frame."""
    frames = [(i * 0.5, [faint_person(0.3 if i % 2 else 0.6)], []) for i in range(17)]
    assert fire_times(make_engine(rule().at_sensitivity("low")), frames)[:1] == [4.0]


def test_low_skips_objects_the_detector_is_unsure_of_but_still_fires_on_ordinary_ones():
    def forklift(conf):
        return Detection((500.0, 500.0, 700.0, 700.0), "forklift", conf, source="ov")
    r = rule(type="object_present", object="forklift")
    assert fire_times(make_engine(r), steady(0.0, 6.0, people=[], objects=[forklift(0.25)]))
    assert fire_times(make_engine(r.at_sensitivity("low")), steady(0.0, 6.0, people=[], objects=[forklift(0.25)])) == []
    # an open-vocabulary forklift at 0.4 (its floor is 0.20) still alerts at low
    assert fire_times(make_engine(r.at_sensitivity("low")), steady(0.0, 6.0, people=[], objects=[forklift(0.4)]))


def test_the_tracker_passes_each_frames_confidence_on():
    trk = CameraTracker(10.0)
    people, _ = trk.update([Detection((100.0, 100.0, 140.0, 140.0), "head", 0.9)], 0.0)
    assert people[0].conf == pytest.approx(0.9)
    people, _ = trk.update([Detection((101.0, 100.0, 141.0, 140.0), "head", 0.3)], 0.1)   # extends the track
    assert people[0].conf == pytest.approx(0.3)


# ---------------------------------------------------------------------------------- the API
@pytest.fixture
def served(env):
    app, client = make_app(write_config(env))
    yield app, client
    cameras.stop_current(app, wait_s=1)


def add_rule(client, **kw) -> dict:
    body = {"name": "Gate", "type": "person_present", "cameras": ["cam01"], "min_duration_s": 5.0, **kw}
    res = client.post("/api/rules", json={"rule": body})
    assert res.status_code == 200, res.text
    return res.json()


def test_switching_on_the_card_changes_min_duration_and_saves_it(served, env):
    app, client = served
    rid = add_rule(client)["id"]
    path = env / "state-t" / "rules.json"
    for level, want in (("high", 2.5), ("low", 10.0), ("medium", 5.0)):
        res = client.patch(f"/api/rules/{rid}", json={"sensitivity": level})
        assert res.status_code == 200, res.text
        assert res.json()["sensitivity"] == level and res.json()["min_duration_s"] == want
        saved = {r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))}[rid]
        assert saved["sensitivity"] == level and saved["min_duration_s"] == want
        listed = {r["id"]: r for r in client.get("/api/rules").json()}[rid]
        assert listed["sensitivity"] == level and listed["min_duration_s"] == want
    assert current(app).pipe.engine.rules[rid].min_duration_s == 5.0       # the running engine uses it at once


def test_on_off_and_sensitivity_in_one_request(served):
    _, client = served
    rid = add_rule(client)["id"]
    res = client.patch(f"/api/rules/{rid}", json={"enabled": False, "sensitivity": "high"}).json()
    assert res["enabled"] is False and res["sensitivity"] == "high" and res["min_duration_s"] == 2.5
    assert client.patch(f"/api/rules/{rid}", json={"enabled": True}).json()["min_duration_s"] == 2.5


@pytest.mark.parametrize("body, status", [({}, 422), ({"sensitivity": "max"}, 422), ({"sensitivity": None}, 422)])
def test_bad_requests(served, body, status):
    _, client = served
    rid = add_rule(client)["id"]
    assert client.patch(f"/api/rules/{rid}", json=body).status_code == status
    assert client.patch("/api/rules/nope", json={"sensitivity": "low"}).status_code == 404


def test_sensitivity_and_on_off_together_are_one_save(served, monkeypatch):
    """Round 3: the two used to be saved one after the other, so a failed second save left the first applied."""
    app, client = served
    rid = add_rule(client)["id"]
    engine = current(app).pipe.engine
    writes = []
    real = engine._write

    def counting(rules):
        writes.append(1)
        return real(rules)
    monkeypatch.setattr(engine, "_write", counting)
    res = client.patch(f"/api/rules/{rid}", json={"enabled": False, "sensitivity": "low"}).json()
    assert len(writes) == 1 and res["enabled"] is False and res["min_duration_s"] == 10.0

    def failing(rules):
        raise OSError("disk full")
    monkeypatch.setattr(engine, "_write", failing)
    with pytest.raises(OSError):
        client.patch(f"/api/rules/{rid}", json={"enabled": True, "sensitivity": "high"})
    assert (engine.rules[rid].sensitivity, engine.rules[rid].min_duration_s, engine.rules[rid].enabled) == ("low", 10.0, False)


def test_a_huge_duration_answers_422_and_the_rule_list_still_reads(served):
    _, client = served
    rid = add_rule(client, min_duration_s=1e308)["id"]
    res = client.patch(f"/api/rules/{rid}", json={"sensitivity": "low"})
    assert res.status_code == 422, res.text
    listed = {r["id"]: r for r in client.get("/api/rules").json()}[rid]
    assert listed["sensitivity"] == "medium" and listed["min_duration_s"] == 1e308
    bad = client.post("/api/rules", content='{"rule": {"name": "x", "type": "person_present", "min_duration_s": 1e309}}',
                      headers={"Content-Type": "application/json"})
    assert bad.status_code == 422


def test_a_new_rule_starts_at_medium(served):
    _, client = served
    assert add_rule(client)["sensitivity"] == "medium"
    draft = client.post("/api/rules/parse", json={"text": "大門有人就通知"}).json()["rule"]
    assert draft["sensitivity"] == "medium"

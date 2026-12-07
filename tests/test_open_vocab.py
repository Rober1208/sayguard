"""Unit tests for YOLO-World open-vocabulary detection and the fallback on a machine without PyTorch (A14 / Issue #30).

On a machine without PyTorch or ultralytics:
- The server and pipeline start cleanly without PyTorch.
- OpenVocabDetector reports unavailable and does not crash the server.
- The rule parser flags spoken object rules as unsupported ("這台設備還不支援這種物件").
- The status page (/api/state and /api/status/plain) clearly explains why open-vocabulary
  detection is disabled.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from sayguard.config import DEFAULT_CONFIG
from sayguard.detectors import open_vocab
from sayguard.detectors.open_vocab import OpenVocabDetector, is_available
from sayguard.pipeline import Pipeline
from sayguard.rules import Rule
from sayguard.rules.parser import parse
from sayguard.server import build_plain_status, create_app


@pytest.fixture
def site_cfg(tmp_path_factory):
    """The site configuration with its rules, events and snapshots in a folder of this test: a Pipeline built from the
    plain file would open and write the shared work folder (@work/state)."""
    cfg = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    d = tmp_path_factory.mktemp("state")
    cfg.update(rules_file=str(d / "rules.json"), events_db=str(d / "events.db"), snapshots_dir=str(d / "snaps"))
    # The configured LLM is an Ollama on this machine, which may be someone else's: tests must not reach it, and a
    # model that answers would make the parse results depend on it. Port 9 (discard) refuses at once, as in
    # tests/test_cameras.py, so /api/rules/parse uses the rule extractor (no_llm_server below saves the 2 s that
    # Windows takes to refuse it).
    cfg["llm"] = {**cfg.get("llm", {}), "base_url": "http://127.0.0.1:9", "timeout_s": 1}
    return cfg


@pytest.fixture(autouse=True)
def no_llm_server(monkeypatch):
    """No LLM answers in these tests: the parse results come from the rule extractor, whatever runs on this machine."""
    from sayguard.llm import LLMClient
    monkeypatch.setattr(LLMClient, "available", lambda self: False)


@pytest.fixture
def site(site_cfg):
    return site_cfg["cameras"], site_cfg["zones"]


def test_is_available_returns_bool_without_importing_torch():
    # Calling is_available must not import torch or ultralytics into sys.modules
    before = set(sys.modules)
    res = is_available()
    assert isinstance(res, bool)
    added = set(sys.modules) - before
    assert "torch" not in added
    assert "ultralytics" not in added


def test_open_vocab_detector_raises_cleanly_when_unavailable(monkeypatch):
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    with pytest.raises(ImportError, match="requires PyTorch and Ultralytics"):
        OpenVocabDetector("dummy.pt")


def test_spoken_rule_returns_unsupported_object_problem_without_torch(site, monkeypatch):
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)

    # Mandarin spoken rule
    res = parse("梯子靠近人要警報", *site, llm=None)
    assert res.rule is not None
    assert "這台設備還不支援這種物件" in res.problems

    # Another phrasing
    res2 = parse("倉庫裡有人靠近梯子3公尺內要立刻警告", *site, llm=None)
    assert res2.rule is not None
    assert "這台設備還不支援這種物件" in res2.problems

    # English spoken rule
    res_en = parse("Warn immediately if a person is within 2 meters of a ladder in the warehouse", *site, llm=None)
    assert res_en.rule is not None
    assert "this device does not support this object yet" in res_en.problems

    # Non-object rules are unaffected
    res_hh = parse("A區沒戴安全帽超過5秒就警告", *site, llm=None)
    assert res_hh.rule is not None
    assert res_hh.problems == []

    res_pc = parse("B區超過3個人就提醒我", *site, llm=None)
    assert res_pc.rule is not None
    assert res_pc.problems == []


def test_supported_objects_allow_known_detector_labels(site, monkeypatch):
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)

    # Site detector natively detects forklift: forklift rule has no problems
    res_forklift = parse("堆高機靠近人要警報", *site, llm=None, supported_objects={"forklift", "person"})
    assert res_forklift.rule is not None
    assert "這台設備還不支援這種物件" not in res_forklift.problems

    # But an object not known to the site detector (e.g. ladder) is rejected
    res_ladder = parse("如果3號攝影機看到梯子就通知我", *site, llm=None, supported_objects={"forklift", "person"})
    assert res_ladder.rule is not None
    assert "這台設備還不支援這種物件" in res_ladder.problems


SITE_LABELS = {"person", "forklift", "pallet_truck", "transporter", "mobile_robot", "humanoid_robot"}


@pytest.mark.parametrize("text", ["棧板車靠近人要警報", "栈板车靠近人要警报", "托板車靠近人要警報"])
def test_a_pallet_truck_by_its_common_names_is_the_site_detectors_class(site, monkeypatch, text):
    """棧板車 is the everyday Taiwanese name; it must not fall through to "棧板" (a pallet, which the site
    detector does not find) and be refused on a device without PyTorch."""
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    res = parse(text, *site, llm=None, supported_objects=SITE_LABELS)
    assert res.rule is not None and res.rule.object == "pallet_truck", text
    assert NOT_SUPPORTED_ZH not in res.problems
    res = parse("棧板靠近人要警報", *site, llm=None, supported_objects=SITE_LABELS)     # a pallet is still a pallet
    assert res.rule.object == "pallet" and NOT_SUPPORTED_ZH in res.problems


def _mock_pipeline(site_cfg, monkeypatch, *, torch: bool, enabled: bool = True, wanted=()):
    """A real Pipeline on a mock detector; `wanted` stands for the objects the rules ask for."""
    monkeypatch.setattr(open_vocab, "is_available", lambda: torch)
    mock_det = MagicMock()
    mock_det.name = "MockHailoDetector"
    mock_det.labels = ["head", "helmet"]
    mock_det.status.return_value = {"ok": True, "error": None, "retry_in_s": None}
    monkeypatch.setattr("sayguard.pipeline.make_detector", lambda cfg: mock_det)
    cfg = {**site_cfg, "open_vocab": {**site_cfg.get("open_vocab", {}), "enabled": enabled}}
    pipe = Pipeline(cfg)
    monkeypatch.setattr(pipe.engine, "all_objects", lambda: set(wanted))
    return pipe


def test_without_torch_the_setting_stays_and_the_runtime_is_reported_missing(site_cfg, monkeypatch):
    from sayguard import codes
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=False)
    assert pipe._ov_enabled is True                                   # the configuration says on, and still does
    assert pipe._ov_code == codes.NO_RUNTIME and pipe._ov_retry_at == float("inf") and pipe.ov_usable() is False
    # nothing asks for objects: nothing to report, as on main and as with a PC that has torch (neutral, not red)
    st = pipe.status()["open_vocab"]
    assert st["error"] is None and st["code"] == codes.IDLE and st["ok"] is True and st["retry_in_s"] is None
    # a rule asks for objects: the reason is written, the code is no_runtime, no retry is promised
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=False, wanted={"ladder"})
    st = pipe.status()["open_vocab"]
    assert "PyTorch" in st["error"] and st["code"] == codes.NO_RUNTIME and st["ok"] is False
    assert st["retry_in_s"] is None and st["loaded"] is False
    # and it never starts a load that cannot work
    assert pipe._ov_for({"ladder"}) is None and pipe._ov_thread is None
    pipe._run_open_vocab([])
    assert pipe._ov_thread is None


@pytest.mark.parametrize("torch", [True, False])
def test_switched_off_in_the_configuration_is_disabled_with_or_without_torch(site_cfg, monkeypatch, torch):
    from sayguard import codes
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=torch, enabled=False)
    assert pipe._ov_enabled is False and pipe.ov_usable() is False
    st = pipe.status()["open_vocab"]                                  # no object rule: as on main, no error
    assert st["error"] is None and st["code"] == codes.DISABLED
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=torch, enabled=False, wanted={"ladder"})
    st = pipe.status()["open_vocab"]
    assert st["error"] == "disabled in config" and st["code"] == codes.DISABLED and st["retry_in_s"] is None


def test_with_torch_nothing_changes(site_cfg, monkeypatch):
    from sayguard import codes
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True)
    assert pipe._ov_enabled is True and pipe._ov_error is None and pipe.ov_usable() is True
    assert pipe.status()["open_vocab"]["code"] == codes.IDLE


def test_a_failed_load_on_a_pc_with_torch_is_not_a_missing_runtime(site_cfg, monkeypatch):
    from sayguard import codes
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True, wanted={"ladder"})
    pipe._ov_failed("FileNotFoundError: weights", True, retry_s=60, code=codes.NO_MODEL)
    assert pipe.ov_usable() is True and pipe.status()["open_vocab"]["code"] == codes.NO_MODEL


def test_the_plain_status_asks_whether_it_can_be_used_not_only_the_switch(site_cfg, monkeypatch):
    # no torch, no object rule: the owner is told why (an action; no issue, there is no red or amber for it)
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=False)
    status = build_plain_status(pipe, pipe.status())
    assert not any("新物件" in i for i in status["issues"])
    assert [a for a in status["actions"] if "YOLO-World" in a and "沒有安裝或無法載入 PyTorch" in a]
    # torch is there and the switch is on: nothing to say
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True)
    assert not any("YOLO-World" in a for a in build_plain_status(pipe, pipe.status())["actions"])
    # the switch is off in the configuration, with or without a rule: the owner is told so
    for wanted in ((), {"ladder"}):
        pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True, enabled=False, wanted=wanted)
        assert [a for a in build_plain_status(pipe, pipe.status())["actions"] if "YOLO-World" in a and "停用" in a]
    # no torch, a rule asks for an object this detector does not know: not supported, with the reason
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=False, wanted={"ladder"})
    status = build_plain_status(pipe, pipe.status())
    assert any("還不支援" in i for i in status["issues"]) and any("PyTorch" in a for a in status["actions"])
    # torch is there and the switch is on: not "not supported"
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True, wanted={"ladder"})
    status = build_plain_status(pipe, pipe.status())
    assert not any("還不支援" in i for i in status["issues"])


def _private_cfg(site_cfg, tmp_path, name="p"):
    """The configuration with its rules, events and snapshots in a folder of this test, not in the work folder
    (@work/state), which other programs on the machine use."""
    d = tmp_path / name
    d.mkdir()
    return {**site_cfg, "rules_file": str(d / "rules.json"), "events_db": str(d / "events.db"),
            "snapshots_dir": str(d / "snaps")}


def _ov_pipeline(site_cfg, tmp_path, monkeypatch, *, torch, labels=("head", "helmet"), wanted=(), name="p",
                 site_like=True):
    """A real Pipeline on a mock detector and private files. `wanted` stands for the objects the rules ask for."""
    monkeypatch.setattr(open_vocab, "is_available", lambda: torch)
    monkeypatch.setattr("sayguard.pipeline.make_detector", lambda cfg: _detector_with(labels))
    pipe = Pipeline(_private_cfg(site_cfg, tmp_path, name))
    monkeypatch.setattr(pipe.engine, "all_objects", lambda: set(wanted))
    if site_like:         # as SitePipeline: the detector's labels are what it finds itself
        monkeypatch.setattr(pipe, "native_objects", lambda: set(labels))
    return pipe


FORKLIFT_RULE = {"rule": {"name": "堆高機警戒", "type": "object_near_person", "object": "forklift", "threshold": 3.0,
                          "cameras": ["*"], "zones": [], "severity": "high", "message": "堆高機靠太近"}}
NOT_SUPPORTED_ZH = "這台設備還不支援這種物件"
NOT_SUPPORTED_EN = "this device does not support this object yet"
# A browser on the SayGuard PC: since B5 (#32) a request from any other peer is refused (403 lan_off), and
# TestClient's default peer is not a loopback address. These configs have no local_file, so no login is needed.
LOCAL_PEER = ("127.0.0.1", 50000)


def test_server_api_rejects_unsupported_object_and_plain_status_explains(site_cfg, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    # a rule that asks for an object is in the engine (the status reports open vocabulary only then); no PyTorch
    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, wanted={"forklift"})
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)

    # 1. /api/rules/parse returns ok: False and problem description
    r = client.post("/api/rules/parse", json={"text": "堆高機靠近人要警報"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert any(NOT_SUPPORTED_ZH in p for p in data["problems"])

    # 2. POST /api/rules directly is refused with HTTP 422
    r_post = client.post("/api/rules", json=FORKLIFT_RULE)
    assert r_post.status_code == 422
    assert NOT_SUPPORTED_ZH in r_post.text

    # 3. GET /api/state contains open_vocab error
    r_state = client.get("/api/state")
    assert r_state.status_code == 200
    assert "PyTorch" in r_state.json()["open_vocab"]["error"]

    # 4. Plain status (/api/status/plain) explains why, in Chinese, without the exception's name
    r_plain = client.get("/api/status/plain")
    assert r_plain.status_code == 200
    plain_data = r_plain.json()
    assert any("YOLO-World" in act and "PyTorch" in act for act in plain_data["actions"])
    assert not any("ImportError" in act for act in plain_data["actions"])


def test_supported_detector_objects_dict_labels_and_plain_status_filtering():
    mock_pipe = SimpleNamespace()
    mock_pipe._ov_enabled = False
    mock_pipe.detector = SimpleNamespace(labels={0: "person", 1: "forklift"}, name="warehouse_mock")

    # Native support: forklift is in detector labels
    s_supported = {
        "cameras": {},
        "llm_online": True,
        "open_vocab": {"error": "PyTorch not installed", "classes": ["forklift"], "loaded": False, "busy": False},
    }
    status = build_plain_status(mock_pipe, s_supported)
    assert not any("部分口述新物件規則目前無法偵測" in issue for issue in status["issues"])

    # Unsupported object: ladder is not in detector labels
    s_unsupported = {
        "cameras": {},
        "llm_online": True,
        "open_vocab": {"error": "PyTorch not installed", "classes": ["ladder"], "loaded": False, "busy": False},
    }
    status_unsupp = build_plain_status(mock_pipe, s_unsupported)
    assert any("部分口述新物件規則目前無法偵測" in issue for issue in status_unsupp["issues"])


def test_is_available_is_false_when_torch_and_ultralytics_cannot_be_imported(monkeypatch):
    """The real check, not a monkeypatched one: a None entry in sys.modules is what an absent package looks like."""
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setitem(sys.modules, "ultralytics", None)
    assert is_available() is False
    with pytest.raises(ImportError, match="PyTorch"):
        OpenVocabDetector("nonexistent.pt")


def test_is_available_is_false_when_only_one_of_the_two_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(__spec__=SimpleNamespace(name="torch")))
    monkeypatch.setitem(sys.modules, "ultralytics", None)
    assert is_available() is False


def _plain_pipe(enabled, labels):
    return SimpleNamespace(_ov_enabled=enabled, detector=SimpleNamespace(labels=labels, name="mock"))


def _ov(error, classes):
    return {"cameras": {}, "llm_online": True,
            "open_vocab": {"error": error, "classes": classes, "loaded": False, "busy": False}}


def test_plain_status_does_not_say_unsupported_for_a_failed_load_on_a_pc_with_torch(monkeypatch):
    """torch is installed (open vocabulary stays enabled) and the weights are missing: that is not 'not supported'."""
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)           # this PC has torch, whatever the test machine has
    status = build_plain_status(_plain_pipe(True, ["head", "helmet"]),
                                _ov("YOLO-World weights not found: D:/x/nonexistent.pt", ["excavator"]))
    assert not any("還不支援" in i for i in status["issues"])
    assert not any("nonexistent" in a for a in status["actions"])           # no local path on a page the LAN can read


def test_plain_status_matches_native_objects_the_way_the_rule_parser_does():
    labels = ["person", "forklift", "pallet_truck", "transporter", "mobile_robot", "humanoid_robot"]
    pipe = _plain_pipe(False, labels)
    for native in ("robot", "pallet jack", "Forklift", "forklifts"):
        status = build_plain_status(pipe, _ov("展示機未安裝 PyTorch", [native]))
        assert not any("還不支援" in i for i in status["issues"]), native
    status = build_plain_status(pipe, _ov("展示機未安裝 PyTorch", ["excavator"]))
    assert any("還不支援" in i for i in status["issues"])


def test_object_rules_only_are_checked_for_object_rule_types():
    """A rule type that does not use `object` must not be flagged even if the field is set."""
    from sayguard.rules.parser import object_problems

    rule = Rule(name="n", type="person_present", object="excavator", cameras=["*"], zones=["z"])
    assert object_problems(rule, "有人就提醒我", supported_objects=set()) == []


def test_supported_detector_objects_helper_handles_dict_labels_and_open_vocab_on(monkeypatch, site_cfg):
    from fastapi.testclient import TestClient

    mock_det = MagicMock()
    mock_det.name = "Mock"
    mock_det.labels = {0: "person", 1: "forklift"}                       # a dict, as ultralytics gives it
    mock_det.status.return_value = {"ok": True, "error": None, "retry_in_s": None}
    monkeypatch.setattr("sayguard.pipeline.make_detector", lambda cfg: mock_det)
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    pipe = Pipeline(site_cfg)
    monkeypatch.setattr(pipe, "native_objects", lambda: {"person", "forklift"})      # what SitePipeline says
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    ok = client.post("/api/rules/parse", json={"text": "堆高機靠近人要警報"}).json()
    assert not any("還不支援" in p for p in ok["problems"])               # forklift is a native label: supported
    bad = client.post("/api/rules/parse", json={"text": "挖土機靠近人要警報"}).json()
    assert any("還不支援" in p for p in bad["problems"])


def _site_pipeline_stub(enabled, wanted, error=None, code=None, retry_at=0.0):
    import threading
    from sayguard import codes
    from sayguard.site_pipeline import SitePipeline
    p = SitePipeline.__new__(SitePipeline)
    p._ov_enabled = enabled
    p._ov_lock, p._ov, p._ov_error, p._ov_retry_at = threading.Lock(), None, error, retry_at
    p._ov_code = code or codes.ERROR
    p._ov_busy = lambda: False
    p._ov_wanted = lambda: set(wanted)
    p.stats = {"ov_ms": 0.0}
    return p


def test_site_pipeline_status_follows_the_same_rules_as_the_plain_pipeline():
    """Site mode is what the demo laptop runs."""
    import time
    from sayguard import codes
    # switched off in the configuration: no object rule, no error; with one, the reason and no retry
    st = _site_pipeline_stub(False, set())._ov_status(time.time())
    assert st["error"] is None and st["code"] == codes.DISABLED
    st = _site_pipeline_stub(False, {"ladder"})._ov_status(time.time())
    assert st["error"] == "disabled in config" and st["retry_in_s"] is None and st["code"] == codes.DISABLED
    busy = _site_pipeline_stub(False, {"ladder"})
    busy._ov_busy = lambda: True                                      # a load that was running when it was switched off
    assert busy._ov_status(time.time())["error"] == "disabled in config"
    # the runtime is missing (set once at start, never retried): neutral without object rules, no_runtime with one
    missing = dict(error="ImportError: PyTorch or ultralytics is not installed", code=codes.NO_RUNTIME,
                   retry_at=float("inf"))
    st = _site_pipeline_stub(True, set(), **missing)._ov_status(time.time())
    assert st["error"] is None and st["code"] == codes.IDLE and st["ok"] is True
    st = _site_pipeline_stub(True, {"ladder"}, **missing)._ov_status(time.time())
    assert "PyTorch" in st["error"] and st["code"] == codes.NO_RUNTIME and st["retry_in_s"] is None and st["ok"] is False
    # on: nothing to say
    assert _site_pipeline_stub(True, set())._ov_status(time.time())["error"] is None


def test_object_rules_are_checked_when_open_vocabulary_is_off_in_config_even_with_torch(site_cfg, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    mock_det = MagicMock()
    mock_det.name = "MockHailoDetector"
    mock_det.labels = ["person", "forklift"]
    mock_det.status.return_value = {"ok": True, "error": None, "retry_in_s": None}
    monkeypatch.setattr("sayguard.pipeline.make_detector", lambda cfg: mock_det)
    cfg = {**site_cfg, "open_vocab": {**site_cfg.get("open_vocab", {}), "enabled": False}}
    pipe = Pipeline(cfg)
    monkeypatch.setattr(pipe, "native_objects", lambda: {"person", "forklift"})      # what SitePipeline says
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    r = client.post("/api/rules/parse", json={"text": "梯子靠近人要警報"}).json()
    assert r["ok"] is False and any("這台設備還不支援這種物件" in p for p in r["problems"])
    ok = client.post("/api/rules/parse", json={"text": "堆高機靠近人要警報"}).json()
    assert not any("不支援" in p for p in ok["problems"])


def test_the_usable_check_of_the_server_uses_the_pipelines_answer_and_falls_back_to_switch_and_runtime(monkeypatch):
    from sayguard.server import _ov_usable
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    assert _ov_usable(SimpleNamespace(_ov_enabled=True)) is True              # a stand-in: the switch and the runtime
    assert _ov_usable(SimpleNamespace(_ov_enabled=False)) is False
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    assert _ov_usable(SimpleNamespace(_ov_enabled=True)) is False
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    # a pipeline that answers for itself is believed, whatever the switch and the machine say
    assert _ov_usable(SimpleNamespace(_ov_enabled=True, ov_usable=lambda: False)) is False
    assert _ov_usable(SimpleNamespace(_ov_enabled=False, ov_usable=lambda: True)) is True


def _detector_with(labels):
    det = MagicMock()
    det.name = "MockHailoDetector"
    det.labels = list(labels)
    det.status.return_value = {"ok": True, "error": None, "retry_in_s": None}
    return det


def test_the_object_check_reads_the_pipeline_of_the_current_runtime(site_cfg, monkeypatch, tmp_path):
    """Changing the cameras builds a new Pipeline and puts a new Runtime on app.state (sayguard/cameras.py); the one
    create_app was given is then stopped.  /api/rules/parse and POST /api/rules must read the new one."""
    import dataclasses
    from fastapi.testclient import TestClient

    # each pipeline keeps its rules in files of its own, and finds different objects itself (as SitePipeline does)
    old = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"), name="old")
    new = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "pallet_truck"), name="new")
    app = create_app(old)
    client = TestClient(app, base_url="http://127.0.0.1", client=LOCAL_PEER)
    forklift = {"rule": {"name": "f", "type": "object_near_person", "object": "forklift", "threshold": 3.0,
                         "cameras": ["*"], "zones": [], "severity": "high", "message": "m"}}
    pallet = {"rule": {**forklift["rule"], "name": "p", "object": "pallet_truck"}}
    unsupported = "這台設備還不支援這種物件"

    assert not any(unsupported in p for p in client.post("/api/rules/parse", json={"text": "堆高機靠近人要警報"}).json()["problems"])
    assert client.post("/api/rules", json=pallet).status_code == 422          # the old detector does not see pallet trucks

    app.state.runtime = dataclasses.replace(app.state.runtime, pipe=new, cfg=new.cfg)     # what cameras.rebuild does

    assert any(unsupported in p for p in client.post("/api/rules/parse", json={"text": "堆高機靠近人要警報"}).json()["problems"])
    assert client.post("/api/rules", json=forklift).status_code == 422        # the new detector does not see forklifts
    assert client.post("/api/rules", json=pallet).status_code == 200          # and does see pallet trucks
    assert "p" in [r.name for r in new.engine.list()] and "p" not in [r.name for r in old.engine.list()]   # it went to the new engine


def test_with_torch_a_new_object_is_not_refused_over_http(site_cfg, monkeypatch, tmp_path):
    """The check must let everything through when open vocabulary can run: parse and POST for a ladder, which the
    mock detector (head, helmet) does not know."""
    from fastapi.testclient import TestClient

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=True)
    assert pipe.ov_usable() is True
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    parsed = client.post("/api/rules/parse", json={"text": "梯子靠近人要警報"}).json()
    assert parsed["rule"] is not None and parsed["problems"] == [] and parsed["ok"] is True
    ladder = {"rule": {**FORKLIFT_RULE["rule"], "name": "梯子", "object": "ladder"}}
    assert client.post("/api/rules", json=ladder).status_code == 200


def test_the_parser_lets_every_object_through_when_open_vocabulary_is_available(site, monkeypatch):
    from sayguard.rules.model import Rule
    from sayguard.rules.parser import object_problems

    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    assert parse("梯子靠近人要警報", *site, llm=None).problems == []
    rule = Rule(name="x", type="object_present", cameras=["*"], zones=[], object="ladder", message="x")
    assert object_problems(rule, "x") == []
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    assert object_problems(rule, "x") != []           # and it is the machine, not the rule, that decides


def test_the_refusal_is_in_english_for_an_english_rule(site_cfg, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"))
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    parsed = client.post("/api/rules/parse", json={"text": "Warn me if a person is near a ladder"}).json()
    assert NOT_SUPPORTED_EN in parsed["problems"] and NOT_SUPPORTED_ZH not in parsed["problems"]
    ladder = {"rule": {**FORKLIFT_RULE["rule"], "name": "ladder watch", "object": "ladder",
                       "message": "A ladder is too close to a person"}}
    r = client.post("/api/rules", json=ladder)
    assert r.status_code == 422 and NOT_SUPPORTED_EN in r.text and NOT_SUPPORTED_ZH not in r.text


def test_the_rule_type_check_reads_the_pipeline_of_the_current_runtime(site_cfg, monkeypatch, tmp_path):
    """Same swap as above, for the rule types a pipeline cannot evaluate (SitePipeline.unsupported_rule_types)."""
    import dataclasses
    from fastapi.testclient import TestClient

    old = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"), name="old")
    new = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"), name="new")
    old.unsupported_rule_types, new.unsupported_rule_types = set(), {"object_present"}
    app = create_app(old)
    client = TestClient(app, base_url="http://127.0.0.1", client=LOCAL_PEER)
    sentence = {"text": "堆高機靠近人要警報"}

    assert client.post("/api/rules/parse", json=sentence).json()["problems"] == []
    app.state.runtime = dataclasses.replace(app.state.runtime, pipe=new, cfg=new.cfg)      # what cameras.rebuild does
    problems = client.post("/api/rules/parse", json=sentence).json()["problems"]
    assert any("object_present is not available in this mode" in p for p in problems)
    present = {"rule": {**FORKLIFT_RULE["rule"], "type": "object_present"}}
    assert client.post("/api/rules", json=present).status_code == 422
    app.state.runtime = dataclasses.replace(app.state.runtime, pipe=old, cfg=old.cfg)
    assert client.post("/api/rules", json=present).status_code == 200


def test_pytorch_that_is_installed_but_cannot_be_imported_counts_as_a_missing_runtime(site_cfg, monkeypatch, tmp_path):
    """The first load fails with an ImportError (a DLL or CUDA file is missing): no_runtime, no retry, and from then
    on a rule that needs a new object is refused. Written in sayguard/pipeline.py and docs/INTERFACES.md."""
    from sayguard import codes

    def cannot_import():
        raise ImportError("DLL load failed while importing _C")         # what `from torch._C import *` raises

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=True, wanted={"ladder"})
    assert pipe.ov_usable() is True               # nothing has failed yet
    monkeypatch.setattr(pipe, "_build_ov", cannot_import)
    pipe._ov_prepare({"ladder"})
    assert pipe._ov_code == codes.NO_RUNTIME and pipe._ov_retry_at == float("inf")
    assert pipe.ov_usable() is False
    st = pipe.status()["open_vocab"]
    assert st["code"] == codes.NO_RUNTIME and st["retry_in_s"] is None and "ImportError" in st["error"]
    assert build_plain_status(pipe, {"cameras": {}, "open_vocab": st, "llm_online": True})["issues"]


def test_the_plain_status_says_switched_off_not_missing_pytorch_when_the_setting_is_off(site_cfg, monkeypatch):
    """open_vocab.enabled: false on a PC that has PyTorch: the sentence must not claim PyTorch is not installed."""
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True, enabled=False, wanted={"ladder"})
    st = pipe.status()["open_vocab"]
    assert st["code"] == "disabled" and st["error"]
    actions = build_plain_status(pipe, {"cameras": {}, "open_vocab": st, "llm_online": True})["actions"]
    sentence = [a for a in actions if "YOLO-World" in a]
    assert len(sentence) == 1 and "停用" in sentence[0] and "沒有安裝" not in sentence[0]
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=False, wanted={"ladder"})
    st = pipe.status()["open_vocab"]
    actions = build_plain_status(pipe, {"cameras": {}, "open_vocab": st, "llm_online": True})["actions"]
    assert any("YOLO-World" in a and "沒有安裝或無法載入 PyTorch" in a and "停用" not in a for a in actions)


def _fake_module(name, with_spec=True):
    import importlib.machinery
    mod = type(sys)(name)
    # an installed package has a file behind it (origin); a namespace folder has none, see the test after next
    mod.__spec__ = importlib.machinery.ModuleSpec(name, None, origin=f"{name}/__init__.py") if with_spec else None
    return mod


def test_is_available_looks_at_the_real_modules(monkeypatch):
    """The other tests replace is_available; this one runs it, with stand-ins for the two packages."""
    monkeypatch.setitem(sys.modules, "torch", _fake_module("torch"))
    monkeypatch.setitem(sys.modules, "ultralytics", _fake_module("ultralytics"))
    assert is_available() is True
    monkeypatch.setitem(sys.modules, "ultralytics", None)         # a name that cannot be imported
    assert is_available() is False
    monkeypatch.setitem(sys.modules, "ultralytics", _fake_module("ultralytics"))
    monkeypatch.setitem(sys.modules, "torch", None)
    assert is_available() is False


def test_is_available_is_false_for_a_module_without_a_spec(monkeypatch):
    """find_spec raises ValueError for a module in sys.modules whose __spec__ is None."""
    monkeypatch.setitem(sys.modules, "torch", _fake_module("torch", with_spec=False))
    monkeypatch.setitem(sys.modules, "ultralytics", _fake_module("ultralytics"))
    assert is_available() is False


def test_folders_left_behind_by_an_uninstall_are_not_an_installed_pytorch(monkeypatch, tmp_path):
    """On Windows `pip uninstall torch` often leaves site-packages/torch/lib behind (a DLL was in use). Without an
    __init__.py Python finds such a folder as a namespace package; is_available must not count it."""
    import importlib.util

    leftovers, real = tmp_path / "leftovers", tmp_path / "real"
    for name in ("torch", "ultralytics"):
        (leftovers / name / "lib").mkdir(parents=True)
        (real / name).mkdir(parents=True)
        (real / name / "__init__.py").write_text("", encoding="utf-8")
    for name in ("torch", "ultralytics"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "path", [str(leftovers)])
    importlib.invalidate_caches()
    assert importlib.util.find_spec("torch") is not None             # Python does find something there
    assert is_available() is False
    monkeypatch.setattr(sys, "path", [str(real)])                     # the same names as real packages: installed
    importlib.invalidate_caches()
    assert is_available() is True


def test_a_pipeline_without_the_site_detector_finds_no_object_itself(site_cfg, monkeypatch, tmp_path):
    """The per-camera Pipeline sends every object rule to YOLO-World: the detector's own labels (head, helmet, or
    anything else) do not count, so without open vocabulary an object rule is refused, over parse and over POST."""
    from fastapi.testclient import TestClient

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("head", "helmet", "forklift"), site_like=False)
    assert pipe.native_objects() == set()
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    for obj in ("helmet", "forklift"):
        rule = {"rule": {**FORKLIFT_RULE["rule"], "name": obj, "type": "object_present", "object": obj}}
        r = client.post("/api/rules", json=rule)
        assert r.status_code == 422 and NOT_SUPPORTED_ZH in r.text, obj
    assert any(NOT_SUPPORTED_ZH in p for p in client.post("/api/rules/parse", json={"text": "堆高機靠近人要警報"}).json()["problems"])


def test_the_site_pipeline_counts_only_the_classes_its_detector_keeps():
    from sayguard.site_pipeline import SitePipeline

    sp = object.__new__(SitePipeline)
    sp.known = {"forklift", "chair"}
    sp.detector = SimpleNamespace(labels={0: "person", 1: "forklift", 2: "chair"}, class_ids=[0, 1])
    assert sp.native_objects() == {"forklift"}                       # "chair" is a class of the model, filtered out
    sp.detector = SimpleNamespace(labels={0: "person", 1: "forklift", 2: "chair"}, class_ids=None)
    assert sp.native_objects() == {"forklift", "chair"}
    sp.detector = SimpleNamespace(labels=["person", "forklift"])    # the chip detector: a list, no class_ids
    assert sp.native_objects() == {"forklift", "chair"}              # known, as computed when the pipeline was made


def test_an_empty_supported_set_is_not_the_same_as_none(site, monkeypatch):
    """None: no detector was named, the machine decides. set(): the detector finds nothing itself, so every object is
    refused, whatever the machine has."""
    from sayguard.rules.model import Rule
    from sayguard.rules.parser import object_problems

    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    rule = Rule(name="x", type="object_present", cameras=["*"], zones=[], object="ladder", message="x")
    assert object_problems(rule, "x", supported_objects=None) == []
    assert object_problems(rule, "x", supported_objects=set()) != []


def test_the_site_pipeline_sends_filtered_out_classes_to_yolo_world():
    """With PyTorch, a rule for a class that the Ultralytics detector is told to leave out must reach YOLO-World:
    asked of the detector's raw labels it would be searched for nowhere and never fire."""
    from sayguard.site_pipeline import SitePipeline

    sp = object.__new__(SitePipeline)
    sp.known = {"forklift", "chair"}
    sp.detector = SimpleNamespace(labels={0: "person", 1: "forklift", 2: "chair"}, class_ids=[0, 1])
    sp.engine = SimpleNamespace(objects_for_site=lambda: {"forklift", "chair"})
    assert sp._ov_wanted() == {"chair"}
    sp.detector = SimpleNamespace(labels={0: "person", 1: "forklift", 2: "chair"}, class_ids=None)
    assert sp._ov_wanted() == set()                                  # the detector finds both itself


def test_a_rule_posted_in_english_text_over_chinese_source_is_answered_in_chinese(site_cfg, monkeypatch, tmp_path):
    """The language of the refusal follows the sentence the owner said (source_text), not the generated message."""
    from fastapi.testclient import TestClient

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"))
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    rule = {"rule": {**FORKLIFT_RULE["rule"], "name": "ladder", "object": "ladder", "source_text": "梯子靠近人要警報",
                     "message": "A ladder is too close to a person"}}
    r = client.post("/api/rules", json=rule)
    assert r.status_code == 422 and NOT_SUPPORTED_ZH in r.text and NOT_SUPPORTED_EN not in r.text


def test_the_plain_status_reads_the_pipeline_of_the_current_runtime(site_cfg, monkeypatch, tmp_path):
    import dataclasses
    from fastapi.testclient import TestClient

    old = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=True, name="old")
    new = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, name="new")
    app = create_app(old)
    client = TestClient(app, base_url="http://127.0.0.1", client=LOCAL_PEER)
    assert not any("YOLO-World" in a for a in client.get("/api/status/plain").json()["actions"])
    app.state.runtime = dataclasses.replace(app.state.runtime, pipe=new, cfg=new.cfg)      # what cameras.rebuild does
    assert any("YOLO-World" in a for a in client.get("/api/status/plain").json()["actions"])


def test_switched_off_stays_switched_off_while_a_load_is_running(site_cfg, monkeypatch):
    """A switched-off setting reports disabled with its reason even when a background load is under way: the
    "retry is loading" clearing of the error is for an enabled setting only."""
    from sayguard import codes

    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True, enabled=False, wanted={"ladder"})
    monkeypatch.setattr(pipe, "_ov_busy", lambda: True)
    st = pipe.status()["open_vocab"]
    assert st["code"] == codes.DISABLED and st["error"] == "disabled in config"
    pipe = _mock_pipeline(site_cfg, monkeypatch, torch=True, enabled=True, wanted={"ladder"})
    monkeypatch.setattr(pipe, "_ov_busy", lambda: True)
    st = pipe.status()["open_vocab"]
    assert st["code"] == codes.LOADING and st["error"] is None


def test_the_plain_status_counts_an_object_as_found_when_any_member_of_its_group_is(monkeypatch):
    """"robot" is a group word: a detector that finds mobile robots serves it (the parser says the same)."""
    monkeypatch.setattr(open_vocab, "is_available", lambda: False)
    robot = SimpleNamespace(_ov_enabled=True, native_objects=lambda: {"mobile_robot"})
    s = {"cameras": {}, "llm_online": True, "open_vocab": {"error": "x", "classes": ["robot"]}}
    assert not any("新物件" in i for i in build_plain_status(robot, s)["issues"])
    s["open_vocab"]["classes"] = ["ladder"]
    assert any("新物件" in i for i in build_plain_status(robot, s)["issues"])


@pytest.mark.parametrize("error, code, permanent, refused", [
    (ImportError("No module named 'torch'"), "no_runtime", True, True),            # a package is missing
    (FileNotFoundError(2, "The specified module could not be found"), "no_model", True, False),   # ctypes.WinError(2)
    (OSError(126, "The specified module could not be found"), "error", False, False),             # ctypes.WinError(126)
])
def test_what_a_failed_first_load_does_to_the_object_rules(site_cfg, monkeypatch, tmp_path, error, code, permanent, refused):
    """Only an ImportError makes open vocabulary unusable. On Windows torch's own DLL loader raises ctypes.WinError
    (an OSError, a FileNotFoundError for codes 2 and 3), so the first load fails but object rules are still accepted
    (the device can be fixed); the plain status then says that those rules cannot fire, without "not supported".
    "DLL load failed while importing _C" is an ImportError: the first row here, and the test of that name above."""
    from fastapi.testclient import TestClient

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=True, wanted={"ladder"})

    def fails():
        raise error

    monkeypatch.setattr(pipe, "_build_ov", fails)
    pipe._ov_prepare({"ladder"})
    st = pipe.status()["open_vocab"]
    assert st["code"] == code
    assert (st["retry_in_s"] is None) is permanent and (not permanent) == (st["retry_in_s"] is not None)
    assert pipe.ov_usable() is (not refused)
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    ladder = {"rule": {**FORKLIFT_RULE["rule"], "name": "ladder", "object": "ladder"}}
    assert (client.post("/api/rules", json=ladder).status_code == 422) is refused
    parsed = client.post("/api/rules/parse", json={"text": "梯子靠近人要警報"}).json()
    assert any(NOT_SUPPORTED_ZH in p for p in parsed["problems"]) is refused
    plain = build_plain_status(pipe, {"cameras": {}, "open_vocab": st, "llm_online": True})
    assert any("YOLO-World" in a for a in plain["actions"])               # the owner is told in every case
    assert any("還不支援" in i for i in plain["issues"]) is refused
    assert any("載入失敗" in i for i in plain["issues"]) is (not refused)
    assert not any(str(error) in a or "Error" in a for a in plain["actions"])   # fixed sentences, no exception text


def test_the_plain_status_says_nothing_about_a_failed_load_when_no_rule_needs_it(site_cfg, monkeypatch, tmp_path):
    """A failed load matters only for objects the detector does not find itself; the site detector's own classes,
    or no object rule at all, give no sentence."""
    from sayguard import codes
    pipe = _plain_pipe(True, ["person", "forklift"])
    monkeypatch.setattr(open_vocab, "is_available", lambda: True)
    for code in (codes.NO_MODEL, codes.ERROR):
        for classes in ([], ["forklift"]):
            s = {"cameras": {}, "llm_online": True, "open_vocab": {"code": code, "error": "x", "classes": classes}}
            plain = build_plain_status(pipe, s)
            assert not any("YOLO-World" in a for a in plain["actions"]), (code, classes)
            assert not any("新物件" in i for i in plain["issues"]), (code, classes)
        s = {"cameras": {}, "llm_online": True, "open_vocab": {"code": code, "error": "x", "classes": ["ladder"]}}
        plain = build_plain_status(pipe, s)
        assert any("載入失敗" in i for i in plain["issues"]), code
        # no_model is permanent: no promise of a retry; error is retried
        assert any("自動重試" in a for a in plain["actions"]) is (code == codes.ERROR)


def test_switching_a_rule_back_on_is_checked_as_adding_it_is(site_cfg, monkeypatch, tmp_path):
    """PATCH enabled=true on a rule this device cannot run (here: saved while open vocabulary worked) is refused;
    switching it off, and switching on a rule the device can run, still work."""
    from fastapi.testclient import TestClient

    pipe = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"))
    ladder = pipe.engine.add(Rule(**{**FORKLIFT_RULE["rule"], "name": "ladder", "object": "ladder",
                                     "source_text": "梯子靠近人要警報", "enabled": False}))
    forklift = pipe.engine.add(Rule(**{**FORKLIFT_RULE["rule"], "enabled": False}))
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1", client=LOCAL_PEER)
    r = client.patch(f"/api/rules/{ladder.id}", json={"enabled": True})
    assert r.status_code == 422 and NOT_SUPPORTED_ZH in r.text
    assert next(x for x in pipe.engine.list() if x.id == ladder.id).enabled is False
    assert client.patch(f"/api/rules/{forklift.id}", json={"enabled": True}).status_code == 200
    assert client.patch(f"/api/rules/{forklift.id}", json={"enabled": False}).status_code == 200
    assert client.patch("/api/rules/nope", json={"enabled": True}).status_code == 404


def test_post_uses_the_pipeline_it_checked_against_even_if_the_runtime_changes_in_between(site_cfg, monkeypatch, tmp_path):
    """The checks and the add read rt().pipe once: a rebuild between them must not send the rule to another engine."""
    import dataclasses
    from fastapi.testclient import TestClient

    old = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"), name="old")
    new = _ov_pipeline(site_cfg, tmp_path, monkeypatch, torch=False, labels=("person", "forklift"), name="new")
    app = create_app(old)

    def swap_then_say_no():
        app.state.runtime = dataclasses.replace(app.state.runtime, pipe=new, cfg=new.cfg)    # a rebuild, mid-request
        return False

    monkeypatch.setattr(old, "ov_usable", swap_then_say_no)
    client = TestClient(app, base_url="http://127.0.0.1", client=LOCAL_PEER)
    assert client.post("/api/rules", json=FORKLIFT_RULE).status_code == 200
    assert "堆高機警戒" in [r.name for r in old.engine.list()]
    assert "堆高機警戒" not in [r.name for r in new.engine.list()]


def test_the_native_objects_fallback_reads_classes_when_there_are_no_labels():
    from sayguard.server import _native_objects

    stub = SimpleNamespace(detector=SimpleNamespace(classes=["forklift", "person"]))
    assert _native_objects(stub) == {"forklift", "person"}
    assert _native_objects(SimpleNamespace(detector=SimpleNamespace(labels={0: "head"}))) == {"head"}
    assert _native_objects(SimpleNamespace()) == set()

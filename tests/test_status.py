"""C4 (#47): the plain status page, sayguard/status.py.

Acceptance 1: every status code and every camera problem has the right Chinese and English sentence and
action.  Acceptance 2: GET /api/status/plain?lang=en answers in English.  Acceptance 3 (a PC with no
HailoRT, started with --backend hailo, shows "the UGen300 driver is not installed" and how to install it)
is checked here on the status dict such a PC produces, and by screenshot in the PR.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from sayguard import codes, status
from sayguard.status import build_plain_status
from tests.test_cameras import env, make_app, write_config  # noqa: F401  (env: fixture)

CJK = re.compile(r"[一-鿿]")


def pipe(name="YOLOv8s (HailoRT)"):
    # _ov_enabled False: the open-vocabulary lines are not what these tests are about
    return SimpleNamespace(detector=SimpleNamespace(name=name), _ov_enabled=False, cfg={})


def st(detector=codes.OK, cams=None, **parts):
    s = {"detector_state": {"ok": detector in codes.USABLE, "code": detector, "error": None, "retry_in_s": None},
         "cameras": cams if cams is not None else {"cam01": {"online": True, "reason": None}},
         "llm_online": True, "open_vocab": {}}
    s.update(parts)
    return s


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):
    monkeypatch.setattr(status, "_free_gb", lambda: 500.0)


def only(items, component):
    got = [i for i in items if i["component"] == component]
    assert len(got) == 1, items
    return got[0]


# ---- acceptance 1: each code and each camera problem has its words ----

@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("code", [c for c in codes.CODES if c not in (codes.OK, codes.IDLE, codes.DISABLED)])
def test_every_detector_code_has_a_sentence_and_an_action(code, lang):
    out = build_plain_status(pipe(), st(detector=code), lang)
    it = only(out["items"], "detector")
    assert it["code"] == code and it["level"] == codes.level(code)
    assert it["text"] and it["action"]
    assert bool(CJK.search(it["text"])) == (lang == "zh") and bool(CJK.search(it["action"])) == (lang == "zh")
    assert it["text"] in out["issues"] and it["action"] in out["actions"]
    assert out["level"] == codes.level(code) or codes.level(code) == "warning" and out["level"] in ("warning", "error")


@pytest.mark.parametrize("code", [codes.OK, codes.IDLE, codes.DISABLED])
def test_a_healthy_detector_has_no_item(code):
    assert not [i for i in build_plain_status(pipe(), st(detector=code))["items"] if i["component"] == "detector"]


def test_an_unknown_code_is_an_error_never_healthy():
    it = only(build_plain_status(pipe(), st(detector="typo"))["items"], "detector")
    assert it["level"] == "error"


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("comp", ["verifier", "asr", "llm"])
@pytest.mark.parametrize("code", [c for c in codes.CODES if c not in (codes.OK, codes.IDLE, codes.DISABLED)])
def test_optional_parts_have_words_and_never_turn_the_light_red(comp, code, lang):
    out = build_plain_status(pipe(), st(**{comp: {"code": code, "ok": False}}), lang)
    it = only(out["items"], comp)
    assert it["text"] and it["action"] and it["level"] in ("ok", "warning")
    assert out["level"] in ("ok", "warning")            # detection and alerts keep working without them
    assert bool(CJK.search(it["text"])) == (lang == "zh")


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("comp,hef", [("asr", "Whisper-Small.hef"), ("llm", "Qwen2.5-1.5B-Instruct.hef")])
def test_a_missing_genai_file_on_the_chip_names_the_file_and_where_it_goes(comp, hef, lang):
    out = build_plain_status(pipe(), st(**{comp: {"code": codes.NO_MODEL, "ok": False, "backend": "hailo"}}), lang)
    it = only(out["items"], comp)
    assert hef in it["text"] and "models" in it["action"] and "genai" in it["action"]
    assert it["level"] in ("ok", "warning") and out["level"] in ("ok", "warning")
    assert bool(CJK.search(it["text"])) == (lang == "zh")


@pytest.mark.parametrize("comp", ["asr", "llm"])
def test_a_missing_model_of_another_backend_keeps_the_general_words(comp):
    out = build_plain_status(pipe(), st(**{comp: {"code": codes.NO_MODEL, "ok": False, "backend": "cpu"}}), "en")
    assert ".hef" not in only(out["items"], comp)["text"]


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("reason", ["connecting", "lost", "cannot_open", "needs_password"])
def test_every_camera_problem_names_the_camera_and_says_what_to_do(reason, lang):
    cams = {"cam01": {"online": True, "reason": None}, "dock": {"online": False, "reason": reason, "name": "Dock"}}
    out = build_plain_status(pipe(), st(cams=cams), lang)
    it = only(out["items"], "camera")
    assert it["code"] == reason and it["camera"] == "dock" and "Dock" in it["text"] and it["action"]
    assert bool(CJK.search(it["text"])) == (lang == "zh")
    # a camera that is down is an error (the old rule), unless it is only connecting or reconnecting by itself:
    # then the light is yellow, so it does not flash red at every start-up
    assert out["level"] == ("warning" if reason in ("connecting", "lost") else "error")
    assert out["camera_summary"] == ("攝影機連線: 1/2 上線" if lang == "zh" else "Cameras online: 1/2")


def test_an_online_camera_or_one_whose_frames_are_not_processed_has_no_camera_item():
    cams = {"a": {"online": True, "reason": None}, "b": {"online": False, "reason": None}}   # reason null: detector's fault
    assert not [i for i in build_plain_status(pipe(), st(cams=cams))["items"] if i["component"] == "camera"]


def test_the_two_languages_cover_the_same_things():
    for table in (status._DETECTOR, status._OPTIONAL_TEXT, status._CAMERA, status._CONFIG):
        for key, by_lang in table.items():
            assert set(by_lang) == {"zh", "en"} and all(len(v) == 2 and all(v) for v in by_lang.values()), key
    assert set(status._DETECTOR) >= {c for c in codes.CODES if c not in (codes.OK, codes.IDLE, codes.DISABLED, codes.UNREACHABLE)}


# ---- acceptance 3: no HailoRT, --backend hailo ----

def test_no_hailort_says_the_driver_is_not_installed_and_how_to_install_it():
    s = st(detector=codes.NO_RUNTIME, chip={"code": codes.NO_RUNTIME, "owner": "none", "users": [], "active": []})
    zh = build_plain_status(pipe("YOLOv8s-helmet (HailoRT, Hailo-10H, batch 8)"), s, "zh")
    assert "UGen300 的驅動程式還沒裝" in zh["items"][0]["text"] and "安裝驅動" in zh["items"][0]["action"]
    assert zh["level"] == "error"
    # the draft said "accelerating" for any detector with "hailo" in its name, plugged in or not
    assert "加速運作中" not in zh["chip_summary"] and "無法使用" in zh["chip_summary"]
    en = build_plain_status(pipe("YOLOv8s-helmet (HailoRT, Hailo-10H, batch 8)"), s, "en")
    assert "driver is not installed" in en["items"][0]["text"] and "installer" in en["items"][0]["action"]
    assert "accelerating" not in en["chip_summary"]


def test_a_working_chip_says_so_and_a_pc_backend_says_the_chip_is_not_used():
    s = st(chip={"code": "ok", "owner": "self", "users": ["detector"], "active": [], "generating": False},
           hailo={"load_batch8_pct": 41.2})
    assert "加速運作中" in build_plain_status(pipe(), s)["chip_summary"] and "41%" in build_plain_status(pipe(), s)["chip_summary"]
    assert "accelerating" in build_plain_status(pipe(), s, "en")["chip_summary"]
    pc = build_plain_status(pipe("YOLOv8s CUDA"), st())
    assert "GPU" in pc["chip_summary"] and "未使用 UGen300" in pc["chip_summary"]


def test_while_the_ai_drafts_a_rule_the_page_says_detection_is_slower():
    s = st(chip={"code": "ok", "owner": "self", "users": ["detector", "llm"], "active": ["llm"], "generating": True})
    assert "偵測會稍慢" in build_plain_status(pipe(), s)["chip_summary"]
    assert "slower" in build_plain_status(pipe(), s, "en")["chip_summary"]


# ---- the light, disk, settings ----

def test_the_overall_light_is_the_worst_of_everything():
    assert build_plain_status(pipe(), st())["level"] == "ok"
    assert build_plain_status(pipe(), st(detector=codes.LOADING))["level"] == "warning"
    assert build_plain_status(pipe(), st(detector=codes.UNPLUGGED))["level"] == "error"
    assert build_plain_status(pipe(), st(cams={}))["level"] == "warning"           # no camera yet: the old line


def test_low_disk_space_shows_as_a_warning_then_an_error(monkeypatch):
    monkeypatch.setattr(status, "_free_gb", lambda: 6.0)
    out = build_plain_status(pipe(), st())
    assert only(out["items"], "disk")["level"] == "warning" and out["level"] == "warning" and out["disk_free_gb"] == 6.0
    monkeypatch.setattr(status, "_free_gb", lambda: 0.5)
    assert build_plain_status(pipe(), st())["level"] == "error"


def test_a_settings_file_that_had_to_be_set_aside_is_reported():
    out = build_plain_status(pipe(), st(config_state={"code": codes.ERROR, "error": "local.yaml was damaged"}))
    assert only(out["items"], "config")["level"] == "error"
    assert not [i for i in build_plain_status(pipe(), st(config_state={"code": codes.LOADING, "error": None}))["items"]
                if i["component"] == "config"]


# ---- acceptance 2: the endpoint ----

def test_the_endpoint_answers_in_english_when_asked_and_in_chinese_by_default(env):
    app, client = make_app(write_config(env))
    try:
        zh = client.get("/api/status/plain")
        assert zh.status_code == 200 and zh.json()["lang"] == "zh" and CJK.search(zh.json()["summary"])
        en = client.get("/api/status/plain?lang=en")
        assert en.status_code == 200 and en.json()["lang"] == "en" and not CJK.search(en.json()["summary"])
        assert not CJK.search(en.json()["camera_summary"] + en.json()["chip_summary"])
        assert client.get("/api/status/plain?lang=zh-TW").json()["lang"] == "zh"
        for key in ("level", "summary", "camera_summary", "chip_summary", "issues", "actions", "items"):
            assert key in en.json()
        bad = client.get("/api/status/plain?lang=fr")
        assert bad.status_code == 400
    finally:
        from sayguard import cameras
        cameras.stop_current(app, wait_s=1)


def test_the_endpoint_shows_a_missing_driver_on_a_pc_without_hailort(env, monkeypatch):
    """The state a PC with no HailoRT gives (detector_state no_runtime): the page still opens and says what is missing."""
    from sayguard import state as state_mod
    app, client = make_app(write_config(env))
    real = state_mod.build_state

    def no_runtime(a):
        s = real(a)
        s["detector_state"] = {"ok": False, "code": codes.NO_RUNTIME, "error": "ModuleNotFoundError: hailo_platform", "retry_in_s": None}
        return s

    monkeypatch.setattr(state_mod, "build_state", no_runtime)
    try:
        d = client.get("/api/status/plain?lang=en").json()
        assert d["level"] == "error" and "driver is not installed" in " ".join(d["issues"])
        assert "hailo_platform" not in str(d)           # the exception's name stays in /api/state
    finally:
        from sayguard import cameras
        cameras.stop_current(app, wait_s=1)


# ---- the dashboard's wiring (DOM code: its real-browser run is in the PR report) ----

def test_the_dashboard_draws_the_header_light_and_asks_in_its_own_language(env):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "web"
    html = (root / "index.html").read_text(encoding="utf-8")
    app_js = (root / "app.js").read_text(encoding="utf-8")
    assert 'id="statusDot"' in html and html.index("/static/status.js") < html.index("/static/app.js")
    assert "/api/status/plain?lang=${lang}" in app_js           # the window asks in the dashboard's language
    assert "SayGuardStatus.start(" in app_js and "SayGuardStatus.refresh()" in app_js
    assert "innerHTML" not in (root / "status.js").read_text(encoding="utf-8")
    app, client = make_app(write_config(env))
    try:
        assert client.get("/static/status.js").status_code == 200
    finally:
        from sayguard import cameras
        cameras.stop_current(app, wait_s=1)


def test_english_sentences_do_not_capitalize_a_name_in_the_middle():
    for comp in ("verifier", "asr", "llm"):
        for code, by_lang in status._OPTIONAL_TEXT.items():
            text = by_lang["en"][0].format(n=status._NAMES_MID[comp]["en"], N=status._NAMES[comp]["en"])
            assert text[0].isupper(), text
            assert not re.search(r"\b(of|that|software|file|driver) The\b", text), text


def test_the_real_state_says_a_missing_speech_hef_before_anyone_speaks(tmp_path):
    """build_state's asr part (no request yet) must carry the missing HEF on the chip backend, so the plain status
    can say it at start-up (not only after the first spoken rule)."""
    from sayguard.state import _idle_asr
    cfg = {"asr": {"backend": "hailo", "hef": str(tmp_path / "Whisper-Small.hef")}}
    a = _idle_asr(cfg)
    assert (a["code"], a["backend"], a["ok"]) == (codes.NO_MODEL, "hailo", False)
    out = build_plain_status(pipe(), st(asr=a), "en")
    assert "Whisper-Small.hef" in only(out["items"], "asr")["text"]
    (tmp_path / "Whisper-Small.hef").write_bytes(b"x")
    assert _idle_asr(cfg)["code"] == codes.IDLE
    assert _idle_asr({"asr": {"backend": "cpu"}})["code"] == codes.IDLE

"""B8 (#35): the first-run setup wizard.

Whether the dashboard opens the wizard by itself is decided on the server (sayguard/wizard.py wants_wizard, read
through GET /api/setup), so it is tested here without a browser: acceptance 4 of #35.  The API tests run the real
create_app, AuthGuard, update_local and the PIN file, with test_cameras.py's stand-ins for the detector and the
camera reader.  The wizard's own steps are DOM code: their real-browser run is in the PR report; the tests at the
end keep the dashboard's wiring to this API from drifting.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from sayguard import auth, cameras, config, wizard
from sayguard.config import load_and_build, load_config, read_local
from sayguard.runtime import current
from sayguard.server import create_app

from tests.test_cameras import HIK, OWNER_PIN, env, local_file, make_app, write_config  # noqa: F401  (env: fixture)

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
LOCAL = ("127.0.0.1", 50000)


def local_browser(app) -> TestClient:
    """A browser at the SayGuard PC that has not logged in (local reads are open, writes need a session)."""
    return TestClient(app, base_url="http://127.0.0.1:8000", client=LOCAL)


def lan_browser(app) -> TestClient:
    return TestClient(app, base_url="http://192.0.2.10:8000", client=("192.0.2.10", 50000))


def code(res) -> str | None:
    d = res.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


def start(path: Path):
    """SayGuard started on this config, nobody logged in (make_app would set the PIN)."""
    _, pipe = load_and_build(path)
    return create_app(pipe)


@pytest.fixture
def fresh(env):
    """A first start: a config that saves settings, no camera, no PIN (like the installer's product config)."""
    app = start(write_config(env, cameras=[]))
    yield app
    cameras.stop_current(app, wait_s=1)


def login(app) -> TestClient:
    """The owner at the SayGuard PC after the wizard's PIN step: sets the first PIN (which logs in), or logs in."""
    c = local_browser(app)
    has_pin = c.get("/api/auth/status").json()["has_pin"]
    res = c.post("/api/auth/login" if has_pin else "/api/auth/setup", json={"pin": OWNER_PIN})
    assert res.status_code == 200, res.text
    return c


# ---------------------------------------------------------------------- the decision (acceptance 4)
@pytest.mark.parametrize("saves, has_pin, cams, done, want", [
    (True, False, 0, False, True),       # the very first start: no PIN, no camera
    (True, False, 3, False, True),       # cameras from the config file, but no PIN yet
    (True, True, 0, False, True),        # the PIN set, no camera yet (closed after step 1, opened again)
    (True, True, 2, False, False),       # both there: not over the dashboard at every load (the ⚡ button resumes)
    (True, False, 0, True, False),       # finished: never again by itself, whatever was skipped
    (True, True, 0, True, False),
    (False, False, 0, False, False),     # no local_file: never (INTERFACES section 2)
    (False, True, 0, False, False),
])
def test_when_the_wizard_opens_by_itself(saves, has_pin, cams, done, want):
    assert wizard.wants_wizard(saves, has_pin, cams, done) is want


@pytest.mark.parametrize("stored, want", [
    (None, {"step": "pin", "mode": None, "done": False}),
    ({"step": "rules", "mode": "warehouse", "done": True}, {"step": "rules", "mode": "warehouse", "done": True}),
    ({"step": "nowhere", "mode": "forklift", "done": "yes"}, {"step": "pin", "mode": None, "done": False}),
    ({"step": 3, "mode": ["helmet"], "done": 1}, {"step": "pin", "mode": None, "done": False}),
    ("done", {"step": "pin", "mode": None, "done": False}),
    (["alarm"], {"step": "pin", "mode": None, "done": False}),
])
def test_a_hand_edited_setup_is_read_safely(stored, want):
    """Only `done: true` is done: a hand edit that says something else must not hide the wizard for good."""
    local = {} if stored is None else {"setup": stored}
    assert wizard.saved_setup(local) == want


# ---------------------------------------------------------------------- GET /api/setup on a real app
def test_a_first_start_opens_the_wizard(fresh):
    st = local_browser(fresh).get("/api/setup").json()
    assert st == {"saves_settings": True, "has_pin": False, "cameras": 0, "step": "pin", "mode": None,
                  "done": False, "open": True}


def test_the_pin_alone_does_not_close_it_but_a_camera_does(fresh):
    owner = login(fresh)
    st = owner.get("/api/setup").json()
    assert st["has_pin"] is True and st["cameras"] == 0 and st["open"] is True
    res = owner.post("/api/cameras", json=HIK)
    assert res.status_code == 201, res.text
    st = local_browser(fresh).get("/api/setup").json()           # another tab at the PC, not logged in
    assert st["cameras"] == 1 and st["open"] is False             # (the API alone: no wizard was started)


def test_a_wizard_closed_half_way_keeps_its_step_for_the_button(fresh):
    """#35 「進度要存起來，關掉再開能接著做」: PIN set and a camera added in the wizard, closed at the mode step.  It
    does not open by itself over the dashboard at every load (review rounds 2 and 3); the step is kept, so the ⚡
    button opens it there and the dashboard marks the button while it is not done."""
    owner = login(fresh)
    assert owner.post("/api/cameras", json=HIK).status_code == 201
    owner.put("/api/setup", json={"step": "mode"})                 # the wizard moved on from the cameras
    st = local_browser(fresh).get("/api/setup").json()
    assert (st["has_pin"], st["cameras"], st["step"], st["done"], st["open"]) == (True, 1, "mode", False, False)
    owner.put("/api/setup", json={"done": True})
    assert local_browser(fresh).get("/api/setup").json()["done"] is True


def test_an_empty_put_leaves_no_empty_setup(fresh, env):
    """Review round 3, item 9: nothing that follows the format is not written as `setup: {}`."""
    owner = login(fresh)
    assert owner.put("/api/setup", json={}).status_code == 200
    assert "setup" not in read_local(current(fresh).cfg)


def test_cameras_from_the_config_file_still_open_it_until_a_pin_is_set(env):
    app = start(write_config(env))
    try:
        st = local_browser(app).get("/api/setup").json()
        assert st["cameras"] == 1 and st["has_pin"] is False and st["open"] is True
        login(app)
        assert local_browser(app).get("/api/setup").json()["open"] is False
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_damaged_pin_file_counts_as_set(fresh, env):
    """auth.has_pin fails closed: a PIN file that cannot be read is a PIN that is set, never "no PIN"."""
    folder = env / "state-t"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pin.json").write_text("{not json", encoding="utf-8")
    st = local_browser(fresh).get("/api/setup").json()
    assert st["has_pin"] is True and st["open"] is True            # still no camera


# ---------------------------------------------------------------------- PUT /api/setup
def test_progress_is_saved_and_survives_a_restart(fresh, env):
    owner = login(fresh)
    assert owner.put("/api/setup", json={"step": "mode"}).json()["step"] == "mode"
    st = owner.put("/api/setup", json={"mode": "warehouse", "step": "rules"}).json()
    assert (st["step"], st["mode"], st["done"], st["open"]) == ("rules", "warehouse", False, True)
    cfg = load_config(write_config(env, cameras=[]))                # a restart reads the same files
    assert read_local(cfg)["setup"] == {"step": "rules", "mode": "warehouse"}
    again = start(write_config(env, cameras=[]))
    try:
        st = local_browser(again).get("/api/setup").json()
        assert (st["step"], st["mode"], st["open"]) == ("rules", "warehouse", True)
    finally:
        cameras.stop_current(again, wait_s=1)


def test_finishing_stops_it_opening_by_itself(fresh, env):
    """Acceptance 3: after "Finish", a reload does not open the wizard, even with no camera (it was skipped)."""
    owner = login(fresh)
    st = owner.put("/api/setup", json={"step": "alarm", "done": True}).json()
    assert st["done"] is True and st["open"] is False and st["cameras"] == 0
    assert local_browser(fresh).get("/api/setup").json()["open"] is False
    assert read_local(current(fresh).cfg)["setup"] == {"step": "alarm", "done": True}


def test_a_put_keeps_the_other_settings_and_the_other_setup_keys(fresh, env):
    owner = login(fresh)
    assert owner.post("/api/cameras", json=HIK).status_code == 201
    owner.put("/api/setup", json={"mode": "helmet"})
    owner.put("/api/setup", json={"step": "alarm"})
    local = yaml.safe_load(local_file(env).read_text(encoding="utf-8"))
    assert local["setup"] == {"mode": "helmet", "step": "alarm"}
    assert [c["id"] for c in local["cameras"]] == ["cam01"]          # B4's key untouched


def test_a_hand_edited_setup_that_is_not_a_mapping_is_replaced(fresh, env):
    owner = login(fresh)
    f = local_file(env)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(yaml.safe_dump({"setup": "done"}), encoding="utf-8")
    assert owner.get("/api/setup").json()["done"] is False
    assert owner.put("/api/setup", json={"step": "cameras"}).status_code == 200
    assert read_local(current(fresh).cfg)["setup"] == {"step": "cameras"}


def test_a_put_does_not_write_back_values_read_as_not_saved(fresh, env):
    """Review round 2, item 8: an unknown step or done: "yes" (a hand edit) is read as not saved, so a PUT drops it
    instead of writing it back; what follows the format (the mode) stays."""
    owner = login(fresh)
    f = local_file(env)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(yaml.safe_dump({"setup": {"step": "nowhere", "done": "yes", "mode": "helmet", "extra": 1}}),
                 encoding="utf-8")
    assert owner.put("/api/setup", json={"step": "cameras"}).status_code == 200
    assert read_local(current(fresh).cfg)["setup"] == {"mode": "helmet", "step": "cameras"}


@pytest.mark.parametrize("body", [{"step": "finish"}, {"mode": "forklift"}, {"done": "maybe"}, {"extra": 1},
                                  {"step": None, "pin": "123456"},
                                  # strict (review round 1, item 8): only a JSON true is done, as in the file
                                  {"done": "yes"}, {"done": "true"}, {"done": 1}, {"step": 2}, {"mode": ["helmet"]}])
def test_a_bad_body_is_422_and_changes_nothing(fresh, body):
    owner = login(fresh)
    owner.put("/api/setup", json={"step": "mode"})
    res = owner.put("/api/setup", json=body)
    assert res.status_code == 422
    assert "123456" not in res.text                                   # create_app's 422 keeps no value
    assert owner.get("/api/setup").json()["step"] == "mode"


def test_writing_the_progress_needs_a_session(fresh):
    res = local_browser(fresh).put("/api/setup", json={"done": True})   # no PIN yet: nobody is logged in
    assert res.status_code == 401 and code(res) == "login_required"
    login(fresh)
    res = local_browser(fresh).put("/api/setup", json={"done": True})   # a PIN, but this browser has no session
    assert res.status_code == 401 and code(res) == "login_required"
    assert local_browser(fresh).get("/api/setup").json()["done"] is False


def test_from_the_lan_reading_it_needs_a_session_too(fresh):
    login(fresh)
    res = lan_browser(fresh).get("/api/setup")
    assert res.status_code == 401 and code(res) == "login_required"


def test_a_config_without_local_file_never_opens_it_and_saves_nothing(env):
    app, client = make_app(write_config(env, local_file=None, cameras=[]))
    try:
        st = client.get("/api/setup").json()
        assert st["saves_settings"] is False and st["open"] is False and st["cameras"] == 0
        res = client.put("/api/setup", json={"done": True})
        assert res.status_code == 409 and code(res) == "settings_off"
    finally:
        cameras.stop_current(app, wait_s=1)


@pytest.mark.parametrize("error", [ValueError("bad yaml"), OSError("held"), config.SettingsBusy()])
def test_settings_that_cannot_be_read_are_503_not_500(fresh, monkeypatch, error):
    """Review round 1, item 2: GET's 503 had no test."""
    owner = login(fresh)

    def broken(cfg):
        raise error
    monkeypatch.setattr(wizard, "read_local", broken)
    res = owner.get("/api/setup")
    assert res.status_code == 503 and code(res) == "settings_busy" and res.headers.get("retry-after") == "2"


def test_unwritable_settings_are_503_not_500(fresh, monkeypatch):
    owner = login(fresh)

    def broken(cfg, fn):
        raise OSError("disk full")
    monkeypatch.setattr(auth, "update_local", broken)
    res = owner.put("/api/setup", json={"step": "mode"})
    assert res.status_code == 503 and code(res) == "state_unwritable"


# ---------------------------------------------------------------------- the dashboard's wiring
def _fn(start: str, end: str) -> str:
    return APP[APP.index(start):APP.index(end)]


def test_the_dashboard_opens_the_wizard_when_the_server_says_so():
    init = _fn("async function init() {", "if (document.readyState")
    assert init.index("await loadConfig();") < init.index("openWizardIfFirstRun();")
    first = _fn("async function openWizardIfFirstRun() {", "const wizErr = ")
    assert 'if (S.config && S.config.saves_settings === false) return;' in first
    assert 'api("/api/setup", { noLogin: true })' in first
    assert ('if (st.open === true && !S.wiz && $("stage2Modal").hidden && modal.hidden) '
            'openWizard({ auto: true });') in first
    # tried again when it cannot be read (review round 3, item 6); the ⚡ button marked while not finished
    assert "for (let i = 0; i < SETUP_TRIES && !st; i++) {" in first
    assert 'markWizardButton(st.saves_settings === true && st.done !== true && st.step !== "pin");' in first


def test_finish_marks_it_done_and_each_step_saves_where_it_is():
    wiz = _fn("async function openWizard(opts) {", "function bindUi() {")
    assert 'json: { step: "alarm", done: true }' in wiz
    assert 'json: { mode: pick, step: "rules" }' in wiz                # the mode is written to local.yaml
    # review round 2, item 6: progress that could not be read is not overwritten by moving on
    assert 'if (saves && savedRead && step !== "pin") {\n        saveStep(step);' in wiz
    # a closed wizard writes nothing, and Finish closes only itself (review round 3, items 3 and 4)
    go = wiz[wiz.index("const go = (step) => {"):]
    assert go.index("if (S.wiz !== wiz) return;") < go.index("saveStep(step);")
    # a finished wizard walked again is not marked "not finished" (review round 4, item 2)
    assert "const wasDone = saved.done === true;" in wiz and "if (!wasDone) markWizardButton(true);" in go
    # a save that answers after the owner pressed Back moves nothing (review round 5, item 2)
    assert 'if (S.wiz !== wiz || currentStep !== "mode") return;\n          currentStep = "rules";' in wiz
    assert 'if (S.wiz === wiz && currentStep === "alarm") dismissStage2Modal();' in wiz
    # a first PIN set meanwhile in another tab: asked for, no setup sent that counts as a wrong PIN (round 6, item 1)
    pin = wiz[wiz.index('if (currentStep === "pin") {'):wiz.index('} else if (currentStep === "cameras") {')]
    assert pin.index("if (!hasPin && await setElsewhere()) {") < pin.index('await api("/api/auth/setup", { method: "POST", json: { pin: newPin }')
    assert 'pinNote = t(loggedIn ? "wiz_pin_set_elsewhere_in" : "wiz_pin_set_elsewhere");' in pin
    assert "pinNote = pinMsg.textContent;" in pin
    # nor does the rules step let go of a rule still recorded, checked or waiting on its card (item 3)
    rules = wiz[wiz.index('} else if (currentStep === "rules") {'):wiz.index('} else if (currentStep === "alarm") {')]
    assert 'if (S.busy || S.proposal || R.phase !== "idle") { waitMsg.textContent = t("wiz_rules_pending"); return; }' in rules
    assert rules.count('onclick: () => leave("') == 3 and 'go("alarm")' not in rules.replace("go(step)", "")
    assert "if (S.wiz === wiz && currentStep === \"alarm\") dismissStage2Modal();" in wiz
    assert 'const resumeAt = !saved.done && WIZ_STEPS.includes(saved.step) ? saved.step : "pin";' in wiz
    assert re.search(r'const WIZ_STEPS = \["pin", "cameras", "mode", "rules", "alarm"\];', APP)
    assert tuple(re.search(r"const WIZ_STEPS = \[([^\]]*)\]", APP).group(1).replace('"', "").split(", ")) \
        == wizard.STEPS


def test_the_rules_step_lends_the_dashboards_own_card():
    """#35: reuse the microphone, text rule and confirmation flow; no second copy of them in the wizard."""
    wiz = _fn("async function openWizard(opts) {", "function bindUi() {")
    assert "lendSayCard(saySlot)" in wiz and "returnSayCard();" in wiz
    assert 'api("/api/rules' not in wiz and 'api("/api/asr' not in wiz and "getUserMedia" not in wiz
    # the card goes back to the sidebar whenever the wizard leaves the screen (its parts are found by id)
    close = _fn("function closeStage2Modal() {", "function dismissStage2Modal() {")
    assert "if (S.wiz) S.wiz.hide();" in close
    opener = _fn("function openStage2Modal(", "function closeStage2Modal() {")
    assert "S.wiz.hide();" in opener and "if (!pin) S.wiz = null;" in opener


def test_a_401_in_the_wizard_brings_it_back_after_the_login():
    """Left for B8 by PR #82 and #83: the PIN prompt took the wizard's window, and what was typed was lost."""
    req = _fn("function requireLogin() {", "function resumeWizard(afterLogin = true) {")
    assert "openPinModal(resumeWizard, true)" in req
    resume = _fn("function resumeWizard(afterLogin = true) {", "async function needsLogin(")
    assert "if (!S.wiz || S.wiz.box.isConnected) return;" in resume
    assert 'S.wiz.afterLogin = afterLogin;\n    openStage2Modal(t("wizard_title"), S.wiz.box);' in resume
    pin = _fn("async function openPinModal(", "function openAccessPanel(")
    assert 'openStage2Modal(t("btn_pin"), box, { pin: true });' in pin
    ui = _fn("function bindUi() {", "async function init() {")
    assert 'mClose.addEventListener("click", dismissStage2Modal);' in ui
    assert 'mBack.addEventListener("click", dismissStage2Modal);' in ui
    # review round 2, item 5: closing that PIN prompt (✕, Esc) goes back to the wizard, not away with it
    dismiss = _fn("function dismissStage2Modal() {", "let sayCard = null;")
    assert "if (loginOpen && S.wiz && !S.wiz.box.isConnected) {\n      resumeWizard(false);\n      return;\n    }" in dismiss
    # and does not try the save that asked for the login again, which opened the prompt again (round 3, item 1)
    assert "if (stepUnsaved && this.afterLogin && currentStep !== \"pin\") saveStep(currentStep);" in APP


def test_a_wizard_that_is_dropped_touches_nothing_shared():
    """Review round 2, item 1: the page's own wizard and the ⚡ button's at the same time; the one dropped took S.wiz
    and the "Say a rule" card from the one on the screen.  It claims S.wiz only once it will be shown, and only the
    wizard on the screen draws."""
    wiz = _fn("async function openWizard(opts) {", "function bindUi() {")
    gate = "if (loginOpen || (S.wiz && S.wiz.box.isConnected) || (auto && "
    assert gate in wiz and wiz.count("S.wiz = wiz;") == 1
    assert wiz.index(gate) < wiz.index("S.wiz = wiz;") < wiz.rindex('openStage2Modal(t("wizard_title"), box);')
    render = wiz[wiz.index("function renderStep() {"):]
    assert render.index("if (S.wiz !== wiz) return;") < render.index("returnSayCard();")


def test_the_test_alarm_button_uses_the_alarms_own_beep():
    test = _fn("async function testAlarm(say) {", "async function openWizard(opts) {")
    assert "const ok = await unlockAudio();" in test and "if (alarmBeep()) played += 1;" in test
    assert "if (alarm.muted) {" in test
    wiz = _fn("async function openWizard(opts) {", "function bindUi() {")
    assert "alarm.setMuted(!alarm.muted);" in wiz and "await testAlarm(" in wiz


def test_dialogs_open_below_the_alarm_dock():
    """Left for B8 by PR #82: B3's alarm bar (and its "click to enable" prompt) covered the wizard's window."""
    dock = _fn("function placeAlarmDock() {", "function renderAlarmHealth() {")
    assert 'document.documentElement.style.setProperty("--alarm-dock-bottom",' in dock
    css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
    assert ".modal { padding-top: max(32px, calc(var(--alarm-dock-bottom, 0px) + 12px)); }" in css


def test_every_wizard_text_is_in_both_languages():
    def keys(lang: str) -> set[str]:
        start = APP.index(f"\n    {lang}: {{\n")
        end = APP.index("\n    },", start)
        return set(re.findall(r"^ {6}([a-z0-9_]+):", APP[start:end], re.M))
    en, zh = keys("en"), keys("zh")
    wiz = _fn("async function openWizard(opts) {", "function bindUi() {") + _fn("const WIZ_STEPS", "async function openWizard(opts) {")
    used = set(re.findall(r'\bt\("([a-z0-9_]+)"', wiz))
    used |= {f"wizard_step{i}" for i in range(1, 6)}
    used |= {f"wiz_mode_{m}{s}" for m in wizard.MODES for s in ("", "_desc", "_here", "_other")}
    used |= {f"wiz_mode_name_{m}" for m in wizard.MODES}
    assert used - en == set() and used - zh == set()
    # no Chinese typed straight into the wizard any more: every text goes through t()
    assert not re.search(r'text: "[^"]*[一-鿿]', wiz)

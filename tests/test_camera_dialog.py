"""B6 (#33): the dashboard's camera dialog, camera list and config refresh (web/app.js, web/index.html).

The dialog itself is DOM code: its real-browser run (every brand with B2's fake cameras, the three kinds of
failure, a file: URL, rename, zone, delete, and a second dashboard that keeps its alarm sound) is in the PR
report with screenshots.  These tests keep the parts that can drift without anyone noticing:
- no page reload when config_id changes (it would silence the alarm until someone clicks);
- every text the dialog shows goes through t() and exists in English and Chinese;
- every error code the camera endpoints can answer has a translation, so no English server message or bare
  code reaches a Chinese page; the codes are read from the server's source, so a new one fails here.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from sayguard import cctv

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


def i18n_keys(lang: str) -> set[str]:
    """The keys of I18N.en or I18N.zh in app.js (one "key: value," per line, six spaces in)."""
    start = APP.index(f"\n    {lang}: {{\n")
    end = APP.index("\n    },", start)
    return set(re.findall(r"^ {6}([a-z0-9_]+):", APP[start:end], re.M))


EN, ZH = i18n_keys("en"), i18n_keys("zh")
B6_PREFIXES = ("cam_", "brand_", "wiz_", "btn_add_camera", "btn_manage_cameras", "cctv_")


def server_codes() -> set[str]:
    """Every {"code"} the camera endpoints can answer: _err(status, code, ...), _bad(message[, code]) (default
    invalid_camera), FieldError(code, ...) and _field(code, ...) in cameras.py and cctv.py, the failed-test codes, the write gate's
    "rebuilding", and the settings_off / settings_busy handlers of server.py."""
    codes = {"rebuilding", "settings_off", "settings_busy"} | set(cctv.FAIL_TEXT)
    for name in ("cameras.py", "cctv.py"):
        tree = ast.parse((ROOT / "sayguard" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            pos = {"_err": 1, "FieldError": 0, "_field": 0, "_bad": 1}.get(node.func.id)
            if pos is None:
                continue
            if node.func.id == "_bad" and len(node.args) < 2:
                codes.add("invalid_camera")
                continue
            arg = node.args[pos]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                codes.add(arg.value)
            # else a helper passing a code on (_bad's own body, _field_error with a FieldError's code): the
            # codes it can carry are the literal ones scanned here
    assert len(codes) > 20
    return codes


def test_a_config_change_never_reloads_the_page():
    """#79's review: after a camera change every open dashboard reloaded, and a reloaded page stays silent
    until someone clicks it, so the B3 alarm missed the next alert.  app.js now fetches /api/config again."""
    for reload in ("location.reload", "location.href =", "location.replace(", "location.assign(", "history.go(",
                   "location = ", "location.search ="):
        assert reload not in APP, reload
    poll = APP[APP.index("async function pollState"):APP.index("// detector class names")]
    assert "refreshConfig()" in poll
    assert "const refreshConfig = makeLoader(" in APP


def test_the_refresh_redraws_what_depends_on_the_cameras():
    body = APP[APP.index("function applyConfig("):APP.index("const refreshConfig")]
    for call in ("syncWall()", "renderKpis()", "renderRules()", "renderProposal()", "renderAlarmUi()",
                 "S.camModal.update()", "closeModal()"):
        assert call in body, call


def test_removed_tiles_close_their_stream_and_never_restart_it():
    drop = APP[APP.index("function dropTiles()"):APP.index("function syncWall()")]
    assert 'T.img.removeAttribute("src")' in drop and "T.gone = true" in drop
    for fn in ("function startMjpeg(", "function onStreamError(", "async function grab("):
        body = APP[APP.index(fn):APP.index("\n  }\n", APP.index(fn))]
        assert "T.gone" in body, fn


def test_every_text_key_exists_in_english_and_the_dialogs_also_in_chinese():
    used = set(re.findall(r'\bt\("([a-z0-9_]+)"', APP)) | set(re.findall(r'data-i18n="([a-z0-9_]+)"', HTML))
    assert used - EN == set()
    dialog = {k for k in EN if k.startswith(B6_PREFIXES)}
    assert dialog - ZH == set()
    assert {"btn_add_camera", "btn_manage_cameras", "cam_err_unreachable", "cam_err_bad_credentials",
            "cam_err_no_video"} <= dialog


def server_hints() -> set[str]:
    """Every hint="..." a failed test carries (cctv.py)."""
    tree = ast.parse((ROOT / "sayguard" / "cctv.py").read_text(encoding="utf-8"))
    return {kw.value.value for node in ast.walk(tree) if isinstance(node, ast.Call)
            for kw in node.keywords if kw.arg == "hint" and isinstance(kw.value, ast.Constant) and kw.value.value}


@pytest.mark.parametrize("code", sorted(server_codes() | server_hints()))
def test_every_code_the_camera_endpoints_answer_is_translated(code):
    assert f"cam_err_{code}" in EN and f"cam_err_{code}" in ZH


def test_the_hints_are_found():
    assert server_hints() == {"not_found", "no_answer"}


def test_the_three_failures_say_what_the_issue_asks():
    """#33: 「連不到這個 IP」「帳號或密碼錯」「連上了但沒有畫面（可能是編碼不支援）」."""
    zh = APP[APP.index("\n    zh: {\n"):]
    assert 'cam_err_unreachable: "連不到這個 IP' in zh
    assert 'cam_err_bad_credentials: "帳號或密碼錯。"' in zh
    assert 'cam_err_no_video: "連上了但沒有畫面（可能是編碼不支援）。"' in zh


def test_the_buttons_above_the_wall_are_wired():
    for el in ("btnAddCam", "btnManageCams"):
        assert f'id="{el}"' in HTML and f'$("{el}").addEventListener("click"' in APP


def test_the_camera_list_can_take_a_password_again():
    """Round 3 of the review: the list marked 'password must be entered again' with nowhere to enter it; deleting
    and adding again gives a new id, which the rules naming the old one no longer cover."""
    row = APP[APP.index("function camRow("):APP.index("function renderCamTools()")]
    assert 'type: "password"' in row and "if (pass.value) body.password = pass.value;" in row
    assert 'method: "PATCH", json: body' in row
    assert "cam_new_password_ph" in EN and "cam_new_password_ph" in ZH


def test_the_wizard_and_the_dialog_share_one_form():
    wizard = APP[APP.index("async function openWizard("):]
    assert "cameraForm({" in wizard and '"/api/cameras/test"' not in wizard
    assert APP.count('api("/api/cameras/test"') == 1 and APP.count('api("/api/cameras", { method: "POST"') == 1


def _fn(start: str, end: str) -> str:
    return APP[APP.index(start):APP.index(end)]


def test_a_failure_after_the_form_is_gone_is_still_shown():
    """Lead's first review of PR #83, item 8: Esc while 'Adding...' (or the wizard on its next step), then a 422
    not_applied or 503 rebuilding: nothing showed, while a success showed a toast.  The form's own line only while
    it is on the screen, else a toast; the camera list's rows the same."""
    fail = _fn("function camFail(", "function testFailText(")
    assert "if (visible) show(" in fail and "else toast(text, true);" in fail
    form = _fn("function cameraForm(", "async function openAddCamera(")
    assert "camFail(e, seq === testSeq && onScreen(node)," in form
    row = _fn("function camRow(", "function renderCamTools()")
    assert row.count("camFail(e, onScreen(node),") == 2            # save and delete
    assert "const onScreen = (el) => el.isConnected && el.getClientRects().length > 0;" in APP
    assert "`❌ ${camErr(e)}`" not in APP                         # every failure goes through camFail


def test_a_login_needed_shows_no_error_of_its_own():
    """With B5 (#32) a request from the LAN before the PIN login answers 401 and the PIN prompt opens: the form
    must not show the server's English "Log in with the PIN first." next to it, nor keep it after the login."""
    err = _fn("function camErr(", "function camFail(")
    assert 'if (e && e.status === 401) return "";' in err
    fail = _fn("function camFail(", "function testFailText(")
    assert 'if (!text) { if (visible) show(""); return; }' in fail


def test_a_double_click_does_not_delete_a_camera():
    """Lead's first review, item 9: the second click of a double click deleted the camera before 'Delete?' could
    be read.  Only a click DELETE_SURE_MIN_MS after the question counts."""
    assert "const DELETE_SURE_MIN_MS = 500;" in APP
    row = _fn("function camRow(", "function renderCamTools()")
    guard = "if (armed && Date.now() - armedAt < DELETE_SURE_MIN_MS) return;"
    assert guard in row and row.index(guard) < row.index("if (!armed) {")
    assert row.index("armedAt = Date.now();") < row.index('del.textContent = t("cam_delete_sure");')


def test_the_wizards_camera_count_follows_the_dashboard():
    """Lead's first review, item 6: step 4's "the dashboard now shows {total}" was drawn once, maybe before the
    last camera's config_id arrived.  applyConfig redraws it."""
    body = _fn("function applyConfig(", "const refreshConfig")
    assert "if (S.wizCams) S.wizCams();" in body
    wizard = APP[APP.index("async function openWizard("):]
    assert 'S.wizCams = () => {' in wizard and 't("wiz_s4_cams", { n: addedHere, total: S.cams.length })' in wizard


def test_a_custom_url_test_sends_no_hidden_port():
    """Review round 6, item 2: 70000 typed for a brand, then the custom URL chosen (the port field hidden): the test
    sent 70000 and said 'the port must be between 1 and 65535' about a field the owner could not see."""
    form = _fn("function cameraForm(", "async function openAddCamera(")
    assert "port: custom() ? 554 : (parseInt(inpPort.value, 10) || 554)," in form
    assert "channel: custom() ? 1 : (parseInt(inpChannel.value, 10) || 1)," in form


def test_a_held_key_does_not_delete_a_camera():
    """Review round 6, item 3: Enter held on Delete repeats its click past the half second."""
    row = _fn("function camRow(", "function renderCamTools()")
    assert 'del.addEventListener("keydown", (e) => { if (e.repeat) e.preventDefault(); });' in row


def test_a_brand_list_that_needs_a_login_is_not_a_network_error():
    """Review round 6, item 8: with B5 (#32) the brand list answers 401 before the PIN login; the dialog said
    'network error' next to the PIN prompt."""
    load = _fn("async function loadTemplates(", "function camSaveBlock(")
    assert "camTemplatesNeedLogin = !!(e && e.status === 401);" in load and "camTemplatesNeedLogin = false;" in load
    form = _fn("function cameraForm(", "async function openAddCamera(")
    assert 'if (!templates.length && !camTemplatesNeedLogin) say(status, t("err_network"), "err");' in form
    opener = _fn("async function openAddCamera(", "function openManageCameras(")
    assert "if (camTemplatesNeedLogin) return;" in opener
    # the wizard loads the list when it opens, before step 1's login: a 401 then left step 2 with no brand and,
    # since the 401 hides "network error", no word (review of the merge with main, round 1 item 2).  From the LAN
    # before a login the PIN prompt took the same window and the zones were not loaded either (round 2 item 1):
    # log in first, then open the wizard; step 2 says it is loading, asks for the list once more and waits for the
    # config (round 3 item 3: without a limit, while step 2 is open)
    wizard = _fn("async function openWizard(", "function bindUi()")
    gate = "if (await needsLogin(false)) { loginThen(openWizard); return; }"
    assert gate in wizard and wizard.index(gate) < wizard.index("await loadTemplates();")
    # B8 (#35) named the steps: step 2 is "cameras", step 3 "mode"
    step2 = wizard[wizard.index('} else if (currentStep === "cameras") {'):wizard.index('} else if (currentStep === "mode") {')]
    assert "let templatesAskedAgain = false;" in wizard and "configWaits" not in wizard
    assert "const needList = !camTemplates && !templatesAskedAgain;" in step2
    assert "if (needList || !S.config) {" in step2
    assert 'stepArea.append(h("p", { class: "field-label", role: "status", text: t("cam_loading") }));' in step2
    assert "loadTemplates().then(again);" in step2 and "setTimeout(again, 300);" in step2
    assert step2.index("templatesAskedAgain = true;") < step2.index("const form = cameraForm(")


def test_the_camera_dialogs_ask_for_the_login_first():
    """Review round 3 of the merge with main, items 1 and 4: on this PC without a session, "Add camera" opened, its
    test answered 401, and the PIN prompt opened over it; Esc then closed the dialog behind the prompt, with what was
    typed in it.  Both camera dialogs ask for the login first (the wizard only from the LAN: it asks at step 1), a
    401's own prompt does not draw over that one meanwhile, and Esc and Tab leave a dialog alone while a window is in
    front of it."""
    needs = _fn("async function needsLogin(", "function loginThen(")
    assert "return !st.no_login && !st.logged_in && (localToo || !st.local);" in needs
    assert "} catch {\n      return false;\n    }" in needs
    then = _fn("function loginThen(", "function onLoggedIn(")
    assert "loginPending = true;" in then and "openPinModal(next).finally(() => { loginPending = false; });" in then
    for fn, end in (("async function openAddCamera(", "async function openManageCameras("),
                    ("async function openManageCameras(", "function camRow(")):
        body = _fn(fn, end)
        name = fn.split()[-1].rstrip("(")
        gate = f"if (await needsLogin(true)) {{ loginThen({name}); return; }}"
        assert gate in body, name
    add = _fn("async function openAddCamera(", "async function openManageCameras(")
    assert add.index("loginThen(openAddCamera)") < add.index("await loadTemplates();")
    manage = _fn("async function openManageCameras(", "function camRow(")
    assert manage.index("loginThen(openManageCameras)") < manage.index('const list = h("div", { class: "cam-list" });')
    keys = APP[APP.index('document.addEventListener("keydown", (e) => {\n      if (modal.hidden) return;'):]
    keys = keys[:keys.index("});")]
    assert 'const front = $("stage2Modal");\n      if (front && !front.hidden) return;' in keys
    assert keys.index("if (front && !front.hidden) return;") < keys.index('if (e.key === "Escape")')


def test_the_wizards_last_step_says_what_this_build_saves():
    """Review round 7, item 1: merging PR #82 conflicts on this step; keeping only #82's side brought back the
    hard-coded "this wizard does not save cameras yet" (wrong since B6) and lost the camera count.  Whatever the
    merge keeps, step 4 must still count the cameras through t() and never say they are not saved.
    And #82's side must stay too (lead's third review of PR #83): a config without local_file has no PIN, so step 4
    says so instead of "PIN set".
    B8 (#35): the last step is now "alarm" (step 5), and it says what the wizard set: the PIN, the cameras, the mode
    and the rules, each through t()."""
    step4 = APP[APP.index('} else if (currentStep === "alarm") {'):APP.index("function bindUi()")]
    assert "camsLine," in step4 and 't("wiz_s4_cams"' in step4
    assert 't("wiz_s4_mode"' in step4 and 't("wiz_s4_rules"' in step4
    assert "wiz_s4_rest" not in APP          # "mode and alarm outputs are not saved yet" is not true any more
    assert "還沒有儲存攝影機" not in APP
    assert re.search(r'noLogin\s*\?\s*h\("div", \{[^}]*text: t\("auth_no_login"\) \}\)\s*'
                     r':\s*h\("div", \{[^}]*text: t\("wiz_s4_pin"\) \}\),', step4)
    assert step4.count('t("wiz_s4_pin")') == 1 and "管理 PIN 已設定" not in step4
    assert "noLogin = !!st.no_login;" in _fn("async function openWizard(", "function bindUi()")


def test_the_list_offers_a_password_only_where_one_can_be_saved():
    """Review round 8, item 4: a camera that plays a file from the config file had a new-password field; saving one
    checked its source as a stream URL and answered invalid_url.  And a custom URL's {user} / {password} places
    showed as they are stored.  Lead's third review of PR #83: hiding the field took its cell out of the grid, so that
    row's Save and Delete moved one column left of the other rows'; an empty cell stands in for it (on a narrow
    screen, where it would be a row of its own, it takes no room).  Review of the merge with main, item 1: on a
    narrow screen the zone select fell into the 50 px id column; it takes a row of its own there."""
    row = _fn("function camRow(", "function renderCamTools()")
    assert r'const takesPassword = brand !== "custom" || /^(?:rtsps?|https?):\/\//i.test(String(cam.source || ""));' in row
    assert "pass.hidden" not in row
    assert ('const passCell = takesPassword ? pass : h("span", { class: "cam-pass cam-pass-none", "aria-hidden": "true" });'
            in row)
    assert re.search(r'\n {6}zone,\n {6}passCell,\n {6}h\("div", \{ class: "cam-row-btns" \}, save, del\),', row)
    css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
    narrow = re.search(r"\n@media \(max-width: 640px\) \{\n((?:  [^\n]*\n)*?)\}", css[css.index(".cam-row {"):])
    assert narrow, "the narrow-screen block after .cam-row"
    rules = narrow.group(1)
    assert "  .cam-row .cam-pass-none { display: none; }" in rules
    assert re.search(r"^  [^{\n]*\.cam-row \.cam-zone[,\s][^{\n]*\{ grid-column: 1 / -1; \}", rules, re.M)
    assert 'const zone = h("select", { class: "field-select cam-zone",' in row
    assert r'.replace(/\{(?:user|password)\}/g, "***")' in row


def test_example_chips_drawn_again_while_a_rule_is_parsed_stay_disabled():
    """Review round 8, item 9: applyConfig drew the chips enabled while setBusy had disabled the old ones."""
    body = _fn("function applyConfig(", "const refreshConfig")
    assert 'h("button", { type: "button", class: "chip", text: x, disabled: !!S.busy })' in body

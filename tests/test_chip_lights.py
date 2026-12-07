"""A17 (#151): the chip's model lights in the dashboard's KPI strip (web/chiplights.js).

The lights are read from /api/state's chip object (sayguard/chip_session.py status()): lit while a model is open on
the chip, blinking while it runs, unlit when it is not on the chip, grey when there is no status.  No numbers.

web/chiplights.js runs here under Node twice: required as a module, for its logic, and in a vm with a small fake DOM
and a fake window.SayGuard poll, for the code that builds and paints the lights on the page.  The tests at the end
tie it to the real back end: the chip user names it reads, the /api/state parts it reads, and the static files.
The real-browser run (dashboard on a simulated chip) is in the PR report.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sayguard import cameras
from sayguard.chip_session import VALID_USERS, get_session
from tests.test_cameras import env, make_app, write_config  # noqa: F401  (env: fixture)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HTML = (WEB / "index.html").read_text(encoding="utf-8")
CSS = (WEB / "style.css").read_text(encoding="utf-8").replace("\r\n", "\n")

SCENARIOS_JS = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const FILE = path.join(process.argv[2], "chiplights.js");
const CL = require(FILE);
const S = {};

const ALL = ["detector", "verifier", "asr", "llm"];
const parts = (code = "ok") => ({
  detector_state: { ok: true, code }, verifier: { state: "ready", code }, asr: { state: "ready", code, backend: "hailo" },
  llm: { ok: true, code, online: true, model: "qwen2.5:1.5b", backend: "hailo" },
});
const state = (chip, extra = {}) => ({ ...parts(), chip, ...extra });
const chip = (users, active = [], code = "ok") => ({ code, owner: "self", holder: null, users, active, generating: false });
const same = (got, want) => JSON.stringify(got) === JSON.stringify(want) ? null : "got " + JSON.stringify(got) + ", want " + JSON.stringify(want);

// ---- the logic

S.all_four_lit_when_all_four_are_open_on_the_chip = () =>
  same(CL.lightStates(state(chip(ALL)), {}, 0), { detector: "on", check: "on", speech: "on", llm: "on" });

S.a_running_model_blinks = () =>
  same(CL.lightStates(state(chip(ALL, ["detector"])), {}, 0), { detector: "busy", check: "on", speech: "on", llm: "on" });

S.speaking_a_rule_blinks_speech_then_the_language_model_while_detection_runs = () => {
  const seen = {};
  const at = (t, active) => CL.lightStates(state(chip(ALL, active)), seen, t);
  const steps = [
    [0, ["detector"], { detector: "busy", check: "on", speech: "on", llm: "on" }],
    [1000, ["asr", "detector"], { detector: "busy", check: "on", speech: "busy", llm: "on" }],
    [2000, ["asr"], { detector: "busy", check: "on", speech: "busy", llm: "on" }],     // detector held
    [3000, ["detector", "llm"], { detector: "busy", check: "on", speech: "busy", llm: "busy" }],   // speech held
    [5000, ["detector", "llm"], { detector: "busy", check: "on", speech: "on", llm: "busy" }],
    [6000, ["detector"], { detector: "busy", check: "on", speech: "on", llm: "busy" }],
    [8000, ["detector"], { detector: "busy", check: "on", speech: "on", llm: "on" }],
  ];
  for (const [t, active, want] of steps) {
    const p = same(at(t, active), want);
    if (p) return `at ${t} ms with ${active}: ${p}`;
  }
  return null;
};

S.speech_hands_over_soon_while_the_short_jobs_keep_blinking = () => {
  const seen = {};
  const at = (t, active) => CL.lightStates(state(chip(ALL, active)), seen, t);
  at(0, ["detector", "verifier", "asr"]);
  const p = same([at(1000, ["llm"]).speech, at(1500, ["llm"]).speech, at(2400, ["llm"]).detector, at(2400, ["llm"]).check,
                  at(2600, ["llm"]).detector], ["busy", "on", "busy", "busy", "on"]);
  return p;
};

S.no_answer_or_no_chip_object_is_grey = () => {
  const grey = { detector: "unknown", check: "unknown", speech: "unknown", llm: "unknown" };
  for (const st of [null, undefined, {}, "x", { chip: null }, { chip: "ok" }, { chip: { code: "ok", users: "detector", active: [] } },
                    { chip: { code: "ok", users: ["detector"] } }]) {
    const p = same(CL.lightStates(st, {}, 0), grey);
    if (p) return JSON.stringify(st) + ": " + p;
  }
  return null;
};

S.grey_forgets_the_blink = () => {
  const seen = {};
  CL.lightStates(state(chip(ALL, ["llm"])), seen, 0);
  CL.lightStates(null, seen, 500);
  return same(CL.lightStates(state(chip(ALL)), seen, 1000).llm, "on");
};

S.chip_not_open_leaves_every_light_unlit = () => {
  for (const code of ["unplugged", "busy", "loading", "fault", "no_driver", "error", "disabled"]) {
    const p = same(CL.lightStates(state(chip(ALL, ["detector"], code)), {}, 0),
                   { detector: "off", check: "off", speech: "off", llm: "off" });
    if (p) return code + ": " + p;
  }
  return null;
};

S.pc_backends_leave_every_light_unlit = () =>
  same(CL.lightStates(state(chip([], [], "disabled")), {}, 0), { detector: "off", check: "off", speech: "off", llm: "off" });

S.only_the_models_open_on_the_chip_are_lit = () =>
  same(CL.lightStates(state(chip(["detector", "verifier"], ["detector"])), {}, 0),
       { detector: "busy", check: "on", speech: "off", llm: "off" });

S.a_model_whose_own_status_is_not_usable_is_unlit = () => {
  const st = state(chip(ALL, ["asr"]));
  st.asr = { state: "error", code: "no_model", backend: "hailo" };          // attached, but its HEF would not build
  st.llm = { ...st.llm, code: "loading", online: false };                   // still building on its first request
  return same(CL.lightStates(st, {}, 0), { detector: "on", check: "on", speech: "off", llm: "off" });
};

S.a_part_without_a_code_trusts_the_chip = () => {
  const st = { chip: chip(ALL, ["verifier"]) };
  return same(CL.lightStates(st, {}, 0), { detector: "on", check: "busy", speech: "on", llm: "on" });
};

S.the_speech_light_names_the_model_asr_backend_runs = () => {
  const n = (asr, lang) => CL.names({ asr }, lang).speech;
  return same([n({ backend: "hailo" }, "en"), n({ backend: "hailo_sensevoice" }, "en"), n({}, "en"),
               n({ backend: "hailo_sensevoice" }, "zh")], ["Whisper", "SenseVoice", "Whisper", "SenseVoice"]);
};

S.the_language_model_light_is_qwen_unless_another_model_is_named = () => {
  const n = (llm, lang) => CL.names({ llm }, lang).llm;
  return same([n({ model: "qwen2.5:1.5b" }, "en"), n({ model: "Qwen2.5-1.5B-Instruct" }, "en"), n({}, "en"),
               n({ model: "llama3.2" }, "en"), n({ model: "llama3.2" }, "zh")], ["Qwen", "Qwen", "Qwen", "LLM", "語言模型"]);
};

S.both_languages_have_every_text_and_no_number = () => {
  const en = Object.keys(CL.TEXT.en).sort(), zh = Object.keys(CL.TEXT.zh).sort();
  if (JSON.stringify(en) !== JSON.stringify(zh)) return "keys differ: " + en + " / " + zh;
  for (const lang of ["en", "zh"]) {
    for (const [k, v] of Object.entries(CL.TEXT[lang])) {
      if (/[0-9]/.test(v.replace(/UGen300/g, ""))) return `TEXT.${lang}.${k} has a number: ${v}`;
    }
  }
  return null;
};

// ---- the page: chiplights.js in a vm with a fake DOM and a fake SayGuard poll

class El {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.dataset = {}; this.className = ""; this.title = "";
                     this.id = ""; this.parentNode = null; this._text = ""; }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  get firstChild() { return this.children[0] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...kids) { for (const k of kids) { k.parentNode = this; this.children.push(k); } }
  after(n) { const p = this.parentNode; n.parentNode = p; p.children.splice(p.children.indexOf(this) + 1, 0, n); }
  all() { return [this, ...this.children.flatMap((c) => c.all())]; }
}

function page() {
  const kpis = new El("section"); kpis.id = "kpis";
  const cams = new El("div"); cams.id = "kCamsBox";
  const load = new El("div"); load.id = "kLoadBox";
  const rules = new El("div"); rules.id = "kRulesBox";
  kpis.append(cams, load, rules);
  const stale = new Set();
  const P = { clock: 0, lang: "en", onState: null, onLang: null, intervals: [], kpis, stale };
  const document = {
    getElementById: (id) => kpis.all().find((e) => e.id === id) || null,
    createElement: (tag) => new El(tag),
    body: { classList: { contains: (c) => stale.has(c) } },
  };
  const window = {
    document,
    setInterval: (fn, ms) => { P.intervals.push(fn); return P.intervals.length; },
    SayGuard: { lang: () => P.lang, onState: (fn) => { P.onState = fn; }, onLang: (fn) => { P.onLang = fn; } },
  };
  const ctx = vm.createContext({ window });
  vm.runInContext("Date.now = () => window.__now();", ctx);
  window.__now = () => P.clock;
  vm.runInContext(fs.readFileSync(FILE, "utf8"), ctx, { filename: "chiplights.js" });
  P.box = kpis.children.find((e) => e.id === "clBox");
  P.lights = () => Object.fromEntries((P.box ? P.box.all() : []).filter((e) => e.dataset.light)
                                        .map((e) => [e.dataset.light, e.dataset.state]));
  P.tick = (ms) => { P.clock += ms; for (const fn of P.intervals) fn(); };
  P.words = () => (P.box ? P.box.all().flatMap((e) => [e.textContent, e.title, ...Object.values(e.attrs)]) : []);
  return P;
}

S.page_puts_the_lights_where_the_chip_numbers_were_and_starts_grey = () => {
  const P = page();
  if (!P.box) return "no #clBox in #kpis";
  if (JSON.stringify(P.kpis.children.map((e) => e.id)) !== JSON.stringify(["kCamsBox", "kLoadBox", "clBox", "kRulesBox"]))
    return "order " + P.kpis.children.map((e) => e.id);
  if (!/\bkpi\b/.test(P.box.className) || !/\bcl-box\b/.test(P.box.className)) return "class " + P.box.className;
  if (!P.onState) return "it does not listen to the /api/state poll";
  const p = same(P.lights(), { detector: "unknown", check: "unknown", speech: "unknown", llm: "unknown" });
  if (p) return "before any answer: " + p;
  const text = P.box.textContent;
  for (const want of ["AI models", "on ASUS UGen300", "Detector", "Check", "Whisper", "Qwen"]) {
    if (!text.includes(want)) return `"${want}" not on the page: ${text}`;
  }
  return null;
};

S.page_follows_the_poll_light_by_light = () => {
  const P = page();
  P.onState(state(chip(ALL, ["detector"])));
  let p = same(P.lights(), { detector: "busy", check: "on", speech: "on", llm: "on" });
  if (p) return "first answer: " + p;
  P.clock += 1000;
  P.onState(state(chip(ALL, ["detector", "asr"])));
  p = same(P.lights(), { detector: "busy", check: "on", speech: "busy", llm: "on" });
  if (p) return "speech: " + p;
  P.clock += 3000;
  P.onState(state(chip(ALL, ["detector", "llm"])));
  p = same(P.lights(), { detector: "busy", check: "on", speech: "on", llm: "busy" });
  if (p) return "language model: " + p;
  P.clock += 1000;
  P.onState(state(chip(["detector"], ["detector"])));
  return same(P.lights(), { detector: "busy", check: "off", speech: "off", llm: "off" });
};

S.page_goes_grey_when_the_answers_stop_and_comes_back = () => {
  const P = page();
  P.onState(state(chip(ALL)));
  P.tick(CL.STALE_MS - 1000);
  if (P.lights().detector !== "on") return "grey too early: " + JSON.stringify(P.lights());
  P.tick(2000);
  let p = same(P.lights(), { detector: "unknown", check: "unknown", speech: "unknown", llm: "unknown" });
  if (p) return "no answer for longer than STALE_MS: " + p;
  P.onState(state(chip(ALL)));
  p = same(P.lights(), { detector: "on", check: "on", speech: "on", llm: "on" });
  if (p) return "back: " + p;
  P.stale.add("is-stale");                 // app.js marks the page offline after two failed polls
  P.tick(1000);
  return same(P.lights(), { detector: "unknown", check: "unknown", speech: "unknown", llm: "unknown" });
};

S.page_blink_runs_out_between_polls = () => {
  const P = page();
  P.onState(state(chip(ALL, ["llm"])));
  P.tick(CL.HOLD_MS + 100);            // the poll is slow (a hidden tab): the interval ends the blink
  return same(P.lights().llm, "on");
};

S.page_speaks_the_page_language_and_names_sensevoice = () => {
  const P = page();
  P.onState(state(chip(ALL), { asr: { state: "ready", code: "ok", backend: "hailo_sensevoice" } }));
  if (!P.box.textContent.includes("SenseVoice") || P.box.textContent.includes("Whisper")) return "en: " + P.box.textContent;
  P.lang = "zh";
  P.onLang();
  const text = P.box.textContent;
  for (const want of ["AI 模型", "在 ASUS UGen300 上", "偵測", "複核", "SenseVoice", "Qwen", "已載入晶片"]) {
    if (!text.includes(want)) return `zh: "${want}" missing: ${text}`;
  }
  return P.box.attrs["aria-label"] === CL.TEXT.zh.label ? null : "aria-label " + P.box.attrs["aria-label"];
};

S.page_shows_no_number_in_any_state_or_language = () => {
  const P = page();
  const seenWords = [];
  const answers = [state(chip(ALL, ["detector", "asr"])), state(chip(ALL)), state(chip([], [], "disabled")),
                   state(chip(ALL, ["llm"], "unplugged")), { chip: null }];
  for (const lang of ["en", "zh"]) {
    P.lang = lang;
    P.onLang();
    for (const st of answers) { P.clock += 400; P.onState(st); seenWords.push(...P.words()); }
    P.tick(CL.STALE_MS + 1000);
    seenWords.push(...P.words());
  }
  const bad = seenWords.filter((w) => /[0-9]/.test(String(w).replace(/UGen300/g, "")));
  return bad.length ? "numbers on the page: " + JSON.stringify(bad.slice(0, 5)) : null;
};

S.page_without_app_js_does_nothing = () => {
  const ctx = vm.createContext({ window: { document: { getElementById: () => null } } });
  vm.runInContext(fs.readFileSync(FILE, "utf8"), ctx);
  return ctx.window.SayGuardChipLights ? null : "the logic is not on window";
};

const out = {};
for (const [name, fn] of Object.entries(S)) {
  try { out[name] = fn(); } catch (e) { out[name] = "threw: " + (e && e.stack || e); }
}
out.__users = CL.LIGHTS.map((L) => L.user);
out.__parts = CL.LIGHTS.map((L) => L.part);
process.stdout.write(JSON.stringify(out));
"""

SCENARIOS = [
    "all_four_lit_when_all_four_are_open_on_the_chip",
    "a_running_model_blinks",
    "speaking_a_rule_blinks_speech_then_the_language_model_while_detection_runs",
    "speech_hands_over_soon_while_the_short_jobs_keep_blinking",
    "no_answer_or_no_chip_object_is_grey",
    "grey_forgets_the_blink",
    "chip_not_open_leaves_every_light_unlit",
    "pc_backends_leave_every_light_unlit",
    "only_the_models_open_on_the_chip_are_lit",
    "a_model_whose_own_status_is_not_usable_is_unlit",
    "a_part_without_a_code_trusts_the_chip",
    "the_speech_light_names_the_model_asr_backend_runs",
    "the_language_model_light_is_qwen_unless_another_model_is_named",
    "both_languages_have_every_text_and_no_number",
    "page_puts_the_lights_where_the_chip_numbers_were_and_starts_grey",
    "page_follows_the_poll_light_by_light",
    "page_goes_grey_when_the_answers_stop_and_comes_back",
    "page_blink_runs_out_between_polls",
    "page_speaks_the_page_language_and_names_sensevoice",
    "page_shows_no_number_in_any_state_or_language",
    "page_without_app_js_does_nothing",
]


def node_or_skip() -> str:
    node = shutil.which("node")
    if node:
        return node
    pytest.skip("node is not installed")


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    node = node_or_skip()
    script = tmp_path_factory.mktemp("chiplights") / "scenarios.js"
    script.write_text(SCENARIOS_JS, encoding="utf-8")
    r = subprocess.run([node, str(script), str(WEB)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_every_scenario_is_listed(results):
    assert sorted(k for k in results if not k.startswith("__")) == sorted(SCENARIOS)


@pytest.mark.parametrize("name", SCENARIOS)
def test_chip_lights(results, name):
    assert results[name] is None, results[name]


# ---- tied to the real back end and the page

def test_the_lights_read_the_chip_user_names_chip_session_uses(results):
    assert set(results["__users"]) <= set(VALID_USERS)
    st = get_session().status()           # nothing attached: the chip object, with the keys the lights read
    assert {"code", "users", "active"} <= set(st) and isinstance(st["users"], list) and isinstance(st["active"], list)


def test_api_state_has_every_part_the_lights_read(env, results):
    app, client = make_app(write_config(env))
    try:
        st = client.get("/api/state").json()
        for part in ["chip", *results["__parts"]]:
            assert isinstance(st.get(part), dict), part
        assert TestClient(app, client=("127.0.0.1", 50000)).get("/static/chiplights.js").status_code == 200
    finally:
        cameras.stop_current(app, wait_s=1)


def test_index_loads_chiplights_after_app_js():
    a, b = HTML.find('src="/static/app.js"'), HTML.find('src="/static/chiplights.js"')
    assert 0 <= a < b, "chiplights.js needs window.SayGuard, which app.js sets up"


def test_the_lights_show_only_where_the_chip_numbers_are_hidden():
    assert re.search(r"^\.cl-box \{ display: none; \}$", CSS, re.M)
    assert re.search(r"^\.kpis\.no-chip \.cl-box \{ display: flex; \}$", CSS, re.M)
    # every no-chip grid has a place for them between cams (and workers) and rules: six tracks, seven in site mode
    for indent, lights in (("", "2fr"), ("  ", "1.3fr")):
        plain = re.search(rf"^{indent}\.kpis\.no-chip \{{ grid-template-columns: ([^;]*); \}}$", CSS, re.M)
        site = re.search(rf"^{indent}\.kpis\.no-chip\.has-site \{{ grid-template-columns: ([^;]*); \}}$", CSS, re.M)
        assert plain and plain.group(1).split()[1] == lights and len(plain.group(1).split()) == 6, plain
        assert site and site.group(1).split()[2] == lights and len(site.group(1).split()) == 7, site


def test_the_blink_survives_reduced_motion():
    # Windows with animation effects off asks for reduced motion, and style.css then stops every animation after one
    # round: a running model would no longer blink (acceptance 1).  The blink only fades, so it is kept there.
    block = CSS[CSS.index("@media (prefers-reduced-motion: reduce) {"):]
    block = block[:block.index("\n}\n")]
    assert re.search(r'\.cl-light\[data-state="busy"\] \.cl-dot \{ animation-duration: 0\.7s !important; '
                     r'animation-iteration-count: infinite !important; \}', block)
    assert re.search(r"@keyframes cl-blink \{ 0%, 100% \{ opacity: 1; \} 50% \{ opacity: 0\.2; \} \}", CSS)


def test_no_html_is_built_from_the_answer():
    js = (WEB / "chiplights.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js

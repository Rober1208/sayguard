/* The chip's model lights (A17, #151): one light per model that SayGuard runs on the ASUS UGen300 (the detector,
   the CLIP check, speech and the language model), in the KPI strip, so anyone sees at a glance which models are on
   the chip and which one is working right now.

   Read from /api/state's `chip` (sayguard/chip_session.py status(), docs/INTERFACES.md section 7) through app.js's
   own poll (window.SayGuard.onState, section 12), never from a fixed list:
   - lit: the model is open on the chip (chip.users) while the chip is open (chip.code "ok") and the model's own
     status in /api/state is usable (ok or idle), so a model that failed to build or a chip that is unplugged or
     reopening never shows lit;
   - blinking: it is running on the chip (chip.active).  A run seen by a poll keeps it blinking a moment (`hold`), so
     a model that runs many short jobs (the detector) blinks steadily instead of flickering with the 1 s poll, while
     speech and the language model, which run for seconds at a time, stop soon after and hand over visibly;
   - unlit: not on the chip now;
   - grey: no status (no chip object in the answer, or no answer from /api/state for STALE_MS).
   The speech light is named after the model asr.backend runs (Whisper, or SenseVoice on hailo_sensevoice), as the
   spoken-rule card in app.js does.

   It shows no numbers (measured chip numbers are not published): lights and words only.  It is shown only where the dashboard
   hides the chip numbers (.kpis.no-chip, style.css), in the two places "Frames analysed / s" and the load leave free.
   Under Node (tests/test_chip_lights.py) it exports its logic and touches no DOM. */
(function (root) {
  "use strict";

  const STALE_MS = 10000;     // longer than app.js's slowest poll (3 s in a hidden tab, plus a 5 s timeout)
  const USABLE = ["ok", "idle"];   // sayguard/codes.py USABLE
  // chip user (chip.users / chip.active), the /api/state part with that model's own status, the light's key, and how
  // long (ms) a run seen at one poll keeps it blinking: past the next poll or two for the short, repeated jobs
  const LIGHTS = [
    { user: "detector", part: "detector_state", key: "detector", hold: 2500 },
    { user: "verifier", part: "verifier", key: "check", hold: 2500 },
    { user: "asr", part: "asr", key: "speech", hold: 1200 },
    { user: "llm", part: "llm", key: "llm", hold: 1200 },
  ];
  const HOLD_MS = Math.max(...LIGHTS.map((L) => L.hold));
  const TEXT = {
    en: {
      title: "AI models", where: "on ASUS UGen300", label: "AI models on the ASUS UGen300",
      detector: "Detector", check: "Check", whisper: "Whisper", sensevoice: "SenseVoice", qwen: "Qwen", llm: "LLM",
      on: "loaded on the chip", busy: "running on the chip now", off: "not on the chip now",
      unknown: "no status from SayGuard",
    },
    zh: {
      title: "AI 模型", where: "在 ASUS UGen300 上", label: "在 ASUS UGen300 上的 AI 模型",
      detector: "偵測", check: "複核", whisper: "Whisper", sensevoice: "SenseVoice", qwen: "Qwen", llm: "語言模型",
      on: "已載入晶片", busy: "正在晶片上執行", off: "目前不在晶片上",
      unknown: "讀不到 SayGuard 的狀態",
    },
  };

  const isObj = (x) => !!x && typeof x === "object" && !Array.isArray(x);
  const words = (lang) => TEXT[lang === "zh" ? "zh" : "en"];

  /* The state of each light from one /api/state answer: {detector, check, speech, llm} -> "busy" | "on" | "off" |
     "unknown".  `seen` ({user: ms}) remembers when each model was last seen running and is updated in place; `now`
     is in ms, and `at` when the answer came (a repaint of the same answer must not stretch the blink).  `st` null
     (no answer) or an answer without a readable chip object gives "unknown" everywhere. */
  function lightStates(st, seen, now, at = now) {
    const out = {};
    const chip = isObj(st) ? st.chip : null;
    const known = isObj(chip) && Array.isArray(chip.users) && Array.isArray(chip.active);
    for (const L of LIGHTS) {
      if (!known) { out[L.key] = "unknown"; delete seen[L.user]; continue; }
      const part = st[L.part];
      const own = isObj(part) && typeof part.code === "string" ? part.code : null;
      const loaded = chip.code === "ok" && chip.users.includes(L.user) && (own === null || USABLE.includes(own));
      if (!loaded) { out[L.key] = "off"; delete seen[L.user]; continue; }
      if (chip.active.includes(L.user) && !(seen[L.user] > at)) seen[L.user] = at;
      out[L.key] = isFinite(seen[L.user]) && now - seen[L.user] < L.hold ? "busy" : "on";
    }
    return out;
  }

  /* Each light's name in `lang`: the speech model is the one asr.backend runs (Whisper-Small on "hailo", SenseVoice
     on "hailo_sensevoice"); the language model is Qwen unless /api/state names another model. */
  function names(st, lang) {
    const w = words(lang);
    const asr = isObj(st) && isObj(st.asr) ? st.asr : {};
    const llm = isObj(st) && isObj(st.llm) ? st.llm : {};
    const llmModel = typeof llm.model === "string" ? llm.model : "";
    return {
      detector: w.detector,
      check: w.check,
      speech: asr.backend === "hailo_sensevoice" ? w.sensevoice : w.whisper,
      llm: !llmModel || /qwen/i.test(llmModel) ? w.qwen : w.llm,
    };
  }

  const api = { lightStates, names, LIGHTS, TEXT, STALE_MS, HOLD_MS };
  if (typeof module === "object" && module && module.exports) { module.exports = api; return; }
  root.SayGuardChipLights = api;

  // ------------------------------------------------------------------ the page
  const doc = root.document;
  const SG = root.SayGuard;
  const kpis = doc && doc.getElementById("kpis");
  if (!kpis || !SG || typeof SG.onState !== "function") return;   // app.js (loaded before this file) gives the poll

  const seen = {};
  let last = null;          // the last /api/state answer
  let lastAt = 0;           // when it came (ms)
  let painted = "";         // what is on the page, so an unchanged poll touches nothing (and no blink restarts)

  const el = (tag, cls, text) => {
    const n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const title = el("span", "cl-title");
  const where = el("span", "cl-where");
  const row = el("ul", "cl-row");
  const items = {};
  for (const L of LIGHTS) {
    const li = el("li", "cl-light");
    li.dataset.light = L.key;
    li.dataset.state = "unknown";
    const name = el("span", "cl-name");
    const said = el("span", "cl-said");      // the state in words, for screen readers (the dot alone is colour)
    li.append(el("span", "cl-dot"), name, said);
    li.firstChild.setAttribute("aria-hidden", "true");
    items[L.key] = { li, name, said };
    row.append(li);
  }
  const head = el("div", "kpi-label cl-head");
  head.append(title, where);
  const box = el("div", "kpi cl-box");
  box.id = "clBox";
  box.setAttribute("role", "group");
  box.append(head, row);
  const load = doc.getElementById("kLoadBox");     // where the chip numbers were: right after them
  if (load && load.parentNode === kpis) load.after(box);
  else kpis.append(box);

  function paint() {
    const now = Date.now();
    const stale = !last || now - lastAt > STALE_MS || doc.body.classList.contains("is-stale");
    const lang = typeof SG.lang === "function" ? SG.lang() : "en";
    const states = lightStates(stale ? null : last, seen, now, lastAt);
    const label = names(last, lang);
    const key = JSON.stringify([lang, states, label]);
    if (key === painted) return;
    painted = key;
    const w = words(lang);
    title.textContent = w.title;
    where.textContent = w.where;
    box.setAttribute("aria-label", w.label);
    for (const L of LIGHTS) {
      const it = items[L.key];
      const state = states[L.key];
      if (it.li.dataset.state !== state) it.li.dataset.state = state;
      it.name.textContent = label[L.key];
      it.said.textContent = `: ${w[state]}`;
      it.li.title = `${label[L.key]}: ${w[state]}`;
    }
  }

  SG.onState((st) => { last = st; lastAt = Date.now(); paint(); });
  if (typeof SG.onLang === "function") SG.onLang(() => paint());
  root.setInterval(paint, 1000);     // grey once the answers stop, and the blink hold runs out between polls
  paint();
})(typeof window !== "undefined" ? window : globalThis);

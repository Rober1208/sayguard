/* The plain-language status page (C4, #47): the traffic light in the page header and the status window.
   The words come from the server (GET /api/status/plain?lang=zh|en, sayguard/status.py); this file only draws them.
   It has no network dependencies, and every text goes in as a text node (no HTML is ever built from the answer).
   app.js passes its own `api` (login prompt, timeouts) and `h` (element builder), so nothing is repeated here. */
(function () {
  "use strict";

  const POLL_MS = 15000;
  const LIGHT = { ok: "🟢", warning: "🟡", error: "🔴" };
  const TEXT = {
    zh: {
      cams: "攝影機連線狀態", chip: "AI 晶片運算狀態", issues: "需要注意的項目", actions: "💡 老闆快速處置指引：",
      disk: "資料硬碟剩餘空間", gb: "GB", light_unknown: "狀態讀取中…",
      light_ok: "一切正常", light_warning: "有項目需要注意", light_error: "有項目需要您處理",
    },
    en: {
      cams: "Camera connections", chip: "AI chip", issues: "Needs attention", actions: "💡 What you can do:",
      disk: "Free space on the data disk", gb: "GB", light_unknown: "Reading status…",
      light_ok: "All good", light_warning: "Something needs attention", light_error: "Something needs you",
    },
  };

  let timer = null;
  let ctx = null;          // { api, getLang }
  let last = null;         // the last answer, for the light

  function words(lang) { return TEXT[lang === "zh" ? "zh" : "en"]; }

  /* The status window's content: `d` is the server's answer, `h` app.js's element builder. */
  function render(d, lang, h) {
    const w = words(lang);
    const wrap = h("div", { class: "diag-card" });
    wrap.append(h("div", { class: `diag-header ${d.level}`, text: `${LIGHT[d.level] || LIGHT.error} ${d.summary}` }));
    wrap.append(h("div", { class: "diag-section" },
      h("div", { class: "diag-sec-title", text: w.cams }),
      h("div", { class: "diag-item-text", text: d.camera_summary })));
    wrap.append(h("div", { class: "diag-section" },
      h("div", { class: "diag-sec-title", text: w.chip }),
      h("div", { class: "diag-item-text", text: d.chip_summary })));
    if (typeof d.disk_free_gb === "number") {
      wrap.append(h("div", { class: "diag-section" },
        h("div", { class: "diag-sec-title", text: w.disk }),
        h("div", { class: "diag-item-text", text: `${d.disk_free_gb} ${w.gb}` })));
    }
    if (d.issues && d.issues.length) {
      const ul = h("ul", { class: "diag-action-list" });
      d.issues.forEach((s) => ul.append(h("li", { text: s })));
      wrap.append(h("div", { class: "diag-section" }, h("div", { class: "diag-sec-title", text: w.issues }), ul));
    }
    if (d.actions && d.actions.length) {
      const ul = h("ul", { class: "diag-action-list" });
      d.actions.forEach((a) => ul.append(h("li", { text: a })));
      wrap.append(h("div", { class: "diag-action-box" }, h("div", { class: "diag-action-title", text: w.actions }), ul));
    }
    return wrap;
  }

  /* The light in the page header (#statusDot inside the Status button): visible on the main screen, not only in the window. */
  function paintLight(level) {
    const dot = document.getElementById("statusDot");
    if (!dot) return;
    const w = words(ctx ? ctx.getLang() : "en");
    dot.className = `status-dot ${level || "unknown"}`;
    const btn = document.getElementById("btnStatus");
    const label = level ? w[`light_${level}`] : w.light_unknown;
    if (btn) { btn.title = label; btn.setAttribute("data-status-level", level || "unknown"); }
    dot.textContent = "";
  }

  let busy = false;        // one read at a time: the server checks the language model (up to 3 s) on every read

  async function refresh() {
    if (!ctx || busy) return;
    busy = true;
    try {
      // noLogin: a background read never opens the PIN prompt (a 401 from the LAN simply leaves the light grey)
      last = await ctx.api(`/api/status/plain?lang=${ctx.getLang()}`, { noLogin: true, timeout: 8000 });
      paintLight(last.level);
    } catch (e) {
      last = null;
      paintLight(null);
    } finally {
      busy = false;
    }
  }

  function start(opts) {
    ctx = opts;
    paintLight(null);
    refresh();
    if (timer) clearInterval(timer);
    timer = setInterval(refresh, POLL_MS);
  }

  window.SayGuardStatus = { render, start, refresh };
})();

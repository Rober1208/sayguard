/* The Integrations panel (C6, #41): where alerts are sent (webhook outputs) and which zones each one gets.
   Server side: sayguard/notify.py (GET/POST/PATCH/DELETE /api/notify...).  Every output has a Test button; the address
   (URL) is never read back, because it can hold a token: the panel shows only its origin.
   It has no network dependencies and builds every element with h() and text nodes (no HTML is made from the answers).
   app.js gives it what it needs: api (login prompt, timeouts), h, the zone list, a way to open the window and toast. */
(function () {
  "use strict";

  const TEXT = {
    en: {
      title: "Integrations: where alerts are sent", none: "No output yet. Add one below.",
      add: "Add an output", name: "Name", url: "Address (http:// or https://)", zones: "Zones it receives",
      all_zones: "All zones", save: "Save", test: "Test", del: "Delete", change: "Change address",
      ok: "last send OK", failed: "last send FAILED", never: "nothing sent yet", paused: "paused: its address cannot be read on this PC",
      test_ok: "The receiver took the test.", test_failed: "The receiver did not take the test", saved: "Saved", deleted: "Deleted",
      confirm: "Delete this output?", note: "An output that is down loses the alerts it missed; it gets new ones once it is back.",
      new_url: "New address (leave empty to keep it)", sent: "sent", failed_n: "failed", to: "to",
    },
    zh: {
      title: "整合：警報送到哪裡", none: "還沒有出口，請在下面新增。",
      add: "新增出口", name: "名稱", url: "網址（http:// 或 https://）", zones: "要收哪些區域",
      all_zones: "全部區域", save: "儲存", test: "測試", del: "刪除", change: "改網址",
      ok: "上一次送出成功", failed: "上一次送出失敗", never: "還沒送過", paused: "已暫停：這台電腦讀不出它的網址",
      test_ok: "對方收到測試了。", test_failed: "對方沒有收到測試", saved: "已儲存", deleted: "已刪除",
      confirm: "要刪除這個出口嗎？", note: "出口掛掉期間的警報不會補送；恢復後只送新的警報。",
      new_url: "新網址（留空就保留原本的）", sent: "成功", failed_n: "失敗", to: "區域",
    },
  };

  let ctx = null;     // { api, h, getLang, getZones, open, toast }

  function w() { return TEXT[ctx.getLang() === "zh" ? "zh" : "en"]; }

  function zoneChecks(selected) {
    const { h } = ctx;
    const boxes = ctx.getZones().map((z) => {
      const cb = h("input", { type: "checkbox", value: z.key });
      cb.checked = selected.includes(z.key);
      return h("label", { class: "notify-zone" }, cb, " ", z.label);
    });
    return { boxes, node: h("div", { class: "notify-zones" }, boxes), value: () => boxes.map((l) => l.firstChild).filter((c) => c.checked).map((c) => c.value) };
  }

  function result(o) {
    const t = w();
    if (o.needs_secret) return t.paused;
    if (o.last_result === "ok") return t.ok;
    if (o.last_result === "failed") return `${t.failed}${o.last_error ? ` (${o.last_error})` : ""}`;
    return t.never;
  }

  function setMsg(box, text) {
    const m = box.querySelector(".notify-msg");
    if (m) m.textContent = text || "";
  }

  async function render(box) {
    const { h, api } = ctx;
    const t = w();
    let data;
    try {
      data = await api("/api/notify");
    } catch (e) {
      box.replaceChildren(h("div", { class: "notify-err", text: String((e && e.message) || e) }));
      return;
    }
    const list = h("div", { class: "notify-list" });
    if (!data.outputs.length) list.append(h("div", { class: "diag-item-text", text: t.none }));
    data.outputs.forEach((o) => {
      const msg = h("div", { class: `notify-result ${o.last_result || "none"}`, text: result(o) });
      const zones = o.zones.length ? o.zones.map((k) => (ctx.getZones().find((z) => z.key === k) || { label: k }).label).join(", ") : t.all_zones;
      const row = h("div", { class: "notify-row" },
        h("div", { class: "notify-head" }, h("b", { text: o.name || o.id }), " ", h("span", { class: "notify-origin", text: o.url_origin || "" })),
        h("div", { class: "diag-item-text", text: `${t.to}: ${zones}` }),
        msg,
        h("div", { class: "notify-counts", text: `${t.sent} ${o.sent} · ${t.failed_n} ${o.failed}` }));
      const urlIn = h("input", { type: "url", placeholder: t.new_url, class: "notify-url" });
      const zc = zoneChecks(o.zones);
      const status = h("span", { class: "notify-status" });
      const run = async (fn, okText) => {
        try { await fn(); await render(box); setMsg(box, okText); } catch (e) { setMsg(box, String((e && e.message) || e)); }
      };
      const btnTest = h("button", { type: "button", class: "stage2-btn", text: t.test, onclick: async () => {
        try {
          const r = await api("/api/notify/test", { method: "POST", json: { output: o.id } });
          await render(box);
          setMsg(box, r.ok ? t.test_ok : `${t.test_failed}: ${r.error}`);
        } catch (e) { setMsg(box, String((e && e.message) || e)); }
      } });
      const btnSave = h("button", { type: "button", class: "stage2-btn", text: t.save, onclick: () => run(() => api(`/api/notify/outputs/${o.id}`, {
        method: "PATCH", json: Object.assign({ zones: zc.value() }, urlIn.value.trim() ? { url: urlIn.value.trim() } : {}) }), t.saved) });
      const btnDel = h("button", { type: "button", class: "stage2-btn", text: t.del, onclick: () => { if (window.confirm(t.confirm)) run(() => api(`/api/notify/outputs/${o.id}`, { method: "DELETE" }), t.deleted); } });
      row.append(urlIn, zc.node, h("div", { class: "notify-actions" }, btnTest, btnSave, btnDel, status));
      list.append(row);
    });

    const nameIn = h("input", { type: "text", placeholder: t.name, maxlength: "40" });
    const urlIn = h("input", { type: "url", placeholder: t.url, class: "notify-url" });
    const zc = zoneChecks([]);
    const status = h("span", { class: "notify-status" });
    const btnAdd = h("button", { type: "button", class: "stage2-btn", text: t.add, onclick: async () => {
      try {
        await api("/api/notify/outputs", { method: "POST", json: { name: nameIn.value, url: urlIn.value, zones: zc.value() } });
        await render(box);
      } catch (e) { status.textContent = String((e && e.message) || e); }
    } });
    box.replaceChildren(
      h("div", { class: "diag-card" },
        h("div", { class: "diag-item-text", text: t.note }),
        h("div", { class: "notify-msg", role: "status", "aria-live": "polite" }),
        list,
        h("div", { class: "diag-section" }, h("div", { class: "diag-sec-title", text: t.add }), nameIn, urlIn,
          h("div", { class: "diag-item-text", text: t.zones }), zc.node, h("div", { class: "notify-actions" }, btnAdd, status))));
  }

  function openPanel() {
    const box = ctx.h("div", { class: "notify-panel" });
    ctx.open(w().title, box);
    render(box);
  }

  function setup(opts) {
    ctx = opts;
    const btn = document.getElementById("btnIntegrations");
    if (btn) btn.addEventListener("click", openPanel);
  }

  window.SayGuardIntegrations = { setup, open: openPanel };
})();

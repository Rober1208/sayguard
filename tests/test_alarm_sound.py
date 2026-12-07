"""B3 (#31): the dashboard alarm sound.

web/alarm.js decides which events ring and when the ringing stops, and its watch looks at
/api/events.  It has no DOM or audio code, so the behaviour tests below run it under Node with a
fake clock, fake timers, a fake fetch and a fake localStorage (shared between instances to stand
for a reload or a second tab).  web/alarm_watch.js, the worker around the watch, runs in a Node vm
with fake worker globals.  Node is on the CI runner; without it these tests skip on a PC and fail in CI.

The beep itself (Web Audio), the prompt and the bar are browser-only: the PR report has the
real-browser run.  The last tests here check that app.js and index.html stay wired to these files.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"
APP = (WEB / "app.js").read_text(encoding="utf-8")
HTML = (WEB / "index.html").read_text(encoding="utf-8")
ALARM_JS = (WEB / "alarm.js").read_text(encoding="utf-8")
WATCH_JS = (WEB / "alarm_watch.js").read_text(encoding="utf-8")

# Each scenario returns (or resolves to) null when it holds, else a string saying what went wrong.
SCENARIOS_JS = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const WEB = process.argv[2];
const { createAlarm, createWatch, createRelay, createBeeper, KEYS, HOLD_MS } = require(path.join(WEB, "alarm.js"));

function makeStore(map) {
  const m = map || new Map();
  return { m, get: (k) => (m.has(k) ? m.get(k) : null), set: (k, v) => { m.set(k, String(v)); } };
}

// one dashboard tab: its own timers and beep counter, a shared clock and store
function tab(store, clock, openedAt, extra = {}) {
  const t = { beeps: 0, timers: new Map(), next: 1, timeouts: [], local: 0 };
  t.alarm = createAlarm({
    store,
    now: () => clock.now,
    clock: () => t.local,
    openedAt: () => (openedAt == null ? clock.now : openedAt),
    beep: () => { t.beeps += 1; },
    changed: () => {},
    setInterval: (fn) => { const id = t.next++; t.timers.set(id, fn); return id; },
    clearInterval: (id) => { t.timers.delete(id); },
    setTimeout: (fn, ms) => { t.timeouts.push({ fn, at: t.local + ms }); },
    ...extra,
  });
  t.tick = (n = 1) => { for (let i = 0; i < n; i++) for (const fn of [...t.timers.values()]) fn(); };
  // move the clock on and run the timeouts that fell due
  t.wait = (ms) => {
    clock.now += ms;
    t.local += ms;
    const due = t.timeouts.filter((x) => x.at <= t.local);
    t.timeouts = t.timeouts.filter((x) => x.at > t.local);
    for (const x of due) x.fn();
  };
  return t;
}

const ev = (id, severity, tsMs, extra = {}) =>
  ({ id, severity, ts: tsMs / 1000, cam_id: "cam01", message: "msg " + id, ...extra });

// a primed tab: its first (empty) list has been seen
function primed(store, clock, extra) {
  const t = tab(store, clock, undefined, extra);
  t.alarm.fromEvents([], []);
  return t;
}

const T0 = 1_800_000_000_000;
const S = {};

S.first_list_is_history = () => {
  const clock = { now: T0 };
  const t = tab(makeStore(), clock);
  const old = ev("a", "high", T0 - 30_000);
  t.alarm.fromEvents([old], [old]);
  if (t.beeps || t.alarm.pending.length) return "an event from 30 s before the page opened rang";
  return null;
};

S.first_list_rings_an_event_stored_after_the_page_opened = () => {
  const clock = { now: T0 + 1000 };
  const t = tab(makeStore(), clock, T0);
  const lagged = ev("lag", "high", T0 - 5000);   // its frame is 5 s older than the page; stored after it opened
  const nots = { id: "nots", severity: "high", ts: null, message: "no time" };
  t.alarm.fromEvents([lagged, nots], [lagged, nots]);
  if (t.beeps !== 1 || t.alarm.pending.length !== 1) return "a lagging pipeline's event on the first list did not ring alone";
  const later = { id: "nots2", severity: "high", ts: null, message: "no time" };
  t.alarm.fromEvents([later], [later]);
  if (t.alarm.pending.length !== 2) return "an event without a time after the first list did not ring";
  return null;
};

S.new_high_event_rings_at_once_and_repeats = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  clock.now += 500;
  const e = ev("h1", "high", clock.now - 100);
  t.alarm.fromEvents([e], [e]);
  if (t.beeps !== 1) return `beeps right after the event: ${t.beeps}, want 1`;
  t.tick(3);
  if (t.beeps !== 4) return `beeps after three more intervals: ${t.beeps}, want 4`;
  if (!t.alarm.ringing || t.alarm.pending[0].id !== "h1") return "not ringing for h1";
  return null;
};

S.camera_offline_rings_and_camera_online_does_not = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  const off = ev("off", "high", clock.now, { rule_id: "system_camera_offline" });
  t.alarm.fromEvents([off], [off]);
  if (t.beeps !== 1) return "camera offline did not ring";
  t.alarm.ack();
  const on = ev("on", "low", clock.now + 1000, { rule_id: "system_camera_online" });
  t.alarm.fromEvents([on, off], [on]);
  t.tick(5);
  if (t.beeps !== 1 || t.alarm.pending.length) return "camera back online rang";
  return null;
};

// B7 review round 9: the alarm bar showed the stored (Chinese) message of a camera event on an English page until
// the event list caught up; the pending alarm keeps the rule id, so the page can title it in its own language
S.a_camera_alarm_keeps_its_rule_id_across_a_reload = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const t = primed(store, clock);
  const off = ev("off", "high", clock.now, { rule_id: "system_camera_offline" });
  t.alarm.fromEvents([off], [off]);
  if (t.alarm.pending[0].rule !== "system_camera_offline") return "the pending alarm lost its rule id";
  const after = tab(makeStore(store.m), clock);
  after.alarm.sync();
  if (after.alarm.pending[0].rule !== "system_camera_offline") return "the rule id was lost by the reload";
  // an alarm stored before the rule id was kept (lead's review of #84): no rule, the stored title stays
  const old = tab(makeStore(new Map([[KEYS.pending,
    JSON.stringify([{ id: "old", ts: clock.now / 1000, cam: "cam02", title: "攝影機斷線" }])]])), clock);
  const o = old.alarm.pending[0];
  if (!o || o.id !== "old" || o.rule !== "" || o.title !== "攝影機斷線") return "an alarm stored without a rule id: " + JSON.stringify(o);
  return null;
};

S.low_and_medium_events_do_not_ring = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  const lo = ev("lo", "low", clock.now), me = ev("me", "medium", clock.now);
  t.alarm.fromEvents([lo, me], [lo, me]);
  t.tick(3);
  if (t.beeps || t.alarm.pending.length) return `rang for low/medium: ${t.beeps} beeps`;
  return null;
};

S.acknowledge_stops_it = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  const e = ev("h", "high", clock.now);
  t.alarm.fromEvents([e], [e]);
  t.alarm.ack();
  const before = t.beeps;
  t.tick(5);
  if (t.beeps !== before) return "beeped after Acknowledge";
  if (t.alarm.ringing || t.alarm.pending.length) return "still ringing or listed after Acknowledge";
  return null;
};

// with followDoubleCheck: true, hard-hat alerts follow the double-check (docs/INTERFACES.md, "When to send")
const hat = (id, tsMs, verified) => ev(id, "high", tsMs, { rule_type: "no_helmet", verified });
const CHECK = { followDoubleCheck: true };

S.hard_hat_false_alarm_judged_before_it_rings_never_rings = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock, CHECK);
  const e = hat("h", clock.now, null);
  t.alarm.fromEvents([e], [e]);
  if (t.beeps) return "rang before the verdict";
  t.wait(400);
  t.alarm.fromEvents([{ ...e, verified: false }], []);   // the next look: judged a false alarm
  t.wait(HOLD_MS);
  t.tick(3);
  if (t.beeps || t.alarm.pending.length) return "a false alarm rang";
  const f = hat("f", clock.now, false);                    // already judged when first seen
  t.alarm.fromEvents([f], [f]);
  t.wait(HOLD_MS);
  if (t.beeps || t.alarm.pending.length) return "an event first seen as a false alarm rang";
  return null;
};

S.hard_hat_confirmed_rings_at_once = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock, CHECK);
  const e = hat("h", clock.now, true);
  t.alarm.fromEvents([e], [e]);
  if (t.beeps !== 1) return "a confirmed hard-hat alert did not ring at once";
  const later = hat("l", clock.now, null);
  t.alarm.fromEvents([later], [later]);
  t.wait(300);
  t.alarm.fromEvents([{ ...later, verified: true }], []);
  if (t.alarm.pending.length !== 2) return "a verdict of true during the wait did not ring";
  return null;
};

S.hard_hat_without_a_verdict_rings_after_the_wait = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock, CHECK);
  const e = hat("h", clock.now, null);
  t.alarm.fromEvents([e], [e]);
  t.wait(HOLD_MS - 1);
  if (t.beeps) return "rang before the wait was over";
  t.wait(1);                                              // no further look came: the timer releases it
  if (t.beeps !== 1 || !t.alarm.ringing) return "an unjudged hard-hat alert never rang";
  return null;
};

S.hard_hat_timer_that_fires_early_sets_itself_again = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock, CHECK);
  const e = hat("h", clock.now, null);
  t.alarm.fromEvents([e], [e]);
  clock.now += HOLD_MS - 3;                               // a coarse timer fires 3 ms early
  t.local += HOLD_MS - 3;
  const early = t.timeouts.splice(0);
  early.forEach((x) => x.fn());
  if (t.beeps) return "rang before the wait was over";
  t.wait(3);                                              // the timer it set again
  if (t.beeps !== 1) return "an early timer left the alert waiting";
  return null;
};

S.hard_hat_judged_false_while_ringing_stops_in_every_tab = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const a = primed(makeStore(store.m), clock, CHECK), b = primed(makeStore(store.m), clock, CHECK);
  const e = hat("h", clock.now, null);
  a.alarm.fromEvents([e], [e]);
  a.wait(HOLD_MS);                                        // rang without a verdict
  b.alarm.onStorage(KEYS.pending);
  if (!a.alarm.ringing || !b.alarm.ringing) return "did not ring in both tabs";
  a.alarm.fromEvents([{ ...e, verified: false }], []);   // the verdict came late
  b.alarm.onStorage(KEYS.acked);
  if (a.alarm.ringing || b.alarm.ringing) return "kept ringing after a late false verdict";
  return null;
};

S.hard_hat_wait_is_timed_by_the_local_clock = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock, CHECK);
  const e = hat("h", clock.now, null);
  t.alarm.fromEvents([e], [e]);
  clock.now -= 3;                                         // a new skew estimate moves the server time back
  t.wait(HOLD_MS);
  if (t.beeps !== 1) return "the hold timer fired but a moved server clock kept the alarm waiting";
  return null;
};

S.hard_hat_check_undecided_or_off_rings_at_once = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock, CHECK);
  const off = hat("off", clock.now, null);
  off.verify_note = "clip probe disabled";              // what a disabled double-check writes
  t.alarm.fromEvents([off], [off]);
  if (t.beeps !== 1) return "waited although the double-check is off";
  const held = hat("held", clock.now, null);
  t.alarm.fromEvents([held, off], [held]);
  t.wait(200);
  t.alarm.fromEvents([{ ...held, verify_note: "could not decide" }, off], []);
  if (t.alarm.pending.length !== 2) return "an undecided verdict during the wait did not ring";
  return null;
};

S.by_default_a_hard_hat_alert_rings_until_acknowledged_whatever_the_check_says = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);                   // followDoubleCheck not given: #31's behaviour
  const f = hat("f", clock.now, false);
  t.alarm.fromEvents([f], [f]);
  if (t.beeps !== 1) return "a hard-hat alert judged false did not ring";
  const n = hat("n", clock.now, null);
  t.alarm.fromEvents([n], [n]);
  t.alarm.fromEvents([{ ...n, verified: false }, f], []);
  t.tick(2);
  if (!t.alarm.ringing || t.alarm.pending.length !== 2) return "stopped without Acknowledge";
  return null;
};

S.other_rule_types_do_not_wait_for_a_verdict = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  const e = ev("p", "high", clock.now, { rule_type: "person_present", verified: null });
  t.alarm.fromEvents([e], [e]);
  if (t.beeps !== 1) return "a person_present alert waited";
  return null;
};

S.a_hundred_alarms_are_kept = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  const list = Array.from({ length: 30 }, (_, i) => ev("e" + i, "high", clock.now + i));
  t.alarm.fromEvents(list, list);
  if (t.alarm.pending.length !== 30) return `kept ${t.alarm.pending.length} of 30`;
  return null;
};

S.the_last_list_time_is_stored_at_most_every_five_seconds = () => {
  const clock = { now: T0 };
  const store = makeStore();
  let writes = 0;
  const counting = { get: store.get, set: (k, v) => { if (k === KEYS.seen) writes++; store.set(k, v); } };
  const t = tab(counting, clock);
  for (let i = 0; i < 10; i++) { t.alarm.fromEvents([], []); clock.now += 1000; }
  if (writes !== 2) return `stored ${writes} times in 10 s, want 2`;
  return null;
};

S.muted_does_not_beep_but_keeps_the_alarm = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  t.alarm.setMuted(true);
  const e = ev("h", "high", clock.now);
  t.alarm.fromEvents([e], [e]);
  t.tick(5);
  if (t.beeps) return `beeped while muted: ${t.beeps}`;
  if (t.alarm.pending.length !== 1) return "the alarm is not listed while muted";
  t.alarm.setMuted(false);
  if (t.beeps !== 1) return "unmuting with an alarm waiting did not ring";
  return null;
};

S.mute_survives_a_reload_and_reaches_other_tabs = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const a = primed(makeStore(store.m), clock), b = primed(makeStore(store.m), clock);
  const e = ev("h", "high", clock.now);
  b.alarm.fromEvents([e], [e]);
  a.alarm.setMuted(true);
  b.alarm.onStorage(KEYS.muted);
  const before = b.beeps;
  b.tick(3);
  if (!b.alarm.muted || b.beeps !== before) return "muting in tab A did not silence tab B";
  const after = tab(makeStore(store.m), clock);
  if (!after.alarm.muted) return "not muted after the reload";
  return null;
};

S.an_alarm_not_acknowledged_survives_a_reload = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const t = primed(store, clock);
  const e = ev("h", "high", clock.now);
  t.alarm.fromEvents([e], [e]);
  clock.now += 2000;
  const after = tab(makeStore(store.m), clock);
  after.alarm.sync();
  if (after.beeps !== 1 || after.alarm.pending[0].id !== "h") return "the alarm was lost by the reload";
  return null;
};

S.an_alarm_left_for_half_a_day_is_dropped = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const t = primed(store, clock);
  t.alarm.setMuted(true);
  const e = ev("h", "high", clock.now);
  t.alarm.fromEvents([e], [e]);
  clock.now += 13 * 3600 * 1000;
  const later = tab(makeStore(store.m), clock);
  later.alarm.setMuted(false);
  if (later.beeps || later.alarm.pending.length) return "a 13-hour-old alarm rang";
  return null;
};

S.reload_does_not_miss_an_event_from_just_before_it = () => {
  const clock = { now: T0 };
  const store = makeStore();
  primed(store, clock);                     // the old page's last list, at T0
  const e = ev("gap", "high", T0 - 4600);   // stored after that list; its frame is a few seconds older
  clock.now = T0 + 50_000;
  const fresh = tab(makeStore(store.m), clock, T0 + 50_000);
  fresh.alarm.fromEvents([e], [e]);
  if (fresh.beeps !== 1) return "the event between the last list and the reload did not ring";
  const other = tab(makeStore(), clock, T0 + 50_000);   // a first visit: no list before, so it is history
  other.alarm.fromEvents([e], [e]);
  if (other.beeps) return "a first visit rang for an event from a minute before it opened";
  return null;
};

S.reload_after_an_outage_rings_what_came_in_meanwhile = () => {
  const clock = { now: T0 };
  const store = makeStore();
  primed(store, clock);                     // the last list before the link went down
  const off = ev("off", "high", T0 + 60_000, { rule_id: "system_camera_offline" });   // stored during the outage
  clock.now = T0 + 180_000;                 // back after 3 minutes: the guard reloads
  const after = tab(makeStore(store.m), clock, T0 + 180_000);
  after.alarm.fromEvents([off], [off]);
  if (after.beeps !== 1) return "the camera that went offline during the outage did not ring after the reload";
  clock.now = T0 + 15 * 60_000;             // a list a quarter of an hour old is not "just before"
  const late = tab(makeStore(store.m), clock, T0 + 15 * 60_000);
  const old = ev("old", "high", T0 + 2 * 60_000);
  late.alarm.fromEvents([old], [old]);
  if (late.beeps) return "an event 13 minutes old rang on opening the page";
  return null;
};

S.old_events_after_an_outage_do_not_ring = () => {
  const clock = { now: T0 };
  const t = primed(makeStore(), clock);
  clock.now += 20 * 60 * 1000;
  const old = ev("old", "high", T0 + 60_000);
  t.alarm.fromEvents([old], [old]);
  if (t.beeps) return "an event 19 minutes old rang";
  return null;
};

S.acknowledge_in_one_tab_stops_the_other = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const a = primed(makeStore(store.m), clock), b = primed(makeStore(store.m), clock);
  const e = ev("h", "high", clock.now);
  a.alarm.fromEvents([e], [e]);
  b.alarm.onStorage(KEYS.pending);          // B hears A's write
  if (!b.alarm.ringing) return "tab B did not pick up tab A's alarm";
  a.alarm.ack();
  b.alarm.onStorage(KEYS.acked);
  b.alarm.onStorage(KEYS.pending);
  const before = b.beeps;
  b.tick(3);
  if (b.alarm.ringing || b.beeps !== before) return "tab B kept ringing after A's Acknowledge";
  return null;
};

S.a_slower_tab_does_not_bring_an_acknowledged_alarm_back = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const a = primed(makeStore(store.m), clock), b = primed(makeStore(store.m), clock);
  const e = ev("h", "high", clock.now);
  a.alarm.fromEvents([e], [e]);
  a.alarm.ack();
  clock.now += 400;
  b.alarm.fromEvents([e], [e]);             // B's look sees the event first, before any storage event
  a.alarm.onStorage(KEYS.pending);
  if (b.beeps || b.alarm.pending.length) return "tab B rang for an alarm A had acknowledged";
  if (a.alarm.ringing || a.alarm.pending.length) return "tab A rings again";
  return null;
};

S.acknowledge_keeps_another_tabs_newer_alarm = () => {
  const clock = { now: T0 };
  const store = makeStore();
  const a = primed(makeStore(store.m), clock), b = primed(makeStore(store.m), clock);
  const x = ev("x", "high", clock.now), y = ev("y", "high", clock.now + 300);
  a.alarm.fromEvents([x], [x]);
  b.alarm.fromEvents([y, x], [y]);          // B stored y before A heard of it
  a.alarm.ack();                            // A acknowledges what it showed: x
  if (a.alarm.pending.map((p) => p.id).join() !== "y") return "A's Acknowledge dropped B's newer alarm: " + JSON.stringify(a.alarm.pending);
  return null;
};

S.garbage_in_storage_starts_clean = () => {
  const clock = { now: T0 };
  const store = makeStore();
  store.set(KEYS.pending, "{not json");
  store.set(KEYS.acked, "[1, null, {}]");
  store.set(KEYS.seen, "yesterday");
  store.set(KEYS.muted, "maybe");
  const t = tab(store, clock);
  if (t.alarm.pending.length || t.alarm.muted) return "garbage became state";
  t.alarm.fromEvents([], []);
  const e = ev("h", "high", clock.now + 10);
  t.alarm.fromEvents([e], [e]);
  if (t.beeps !== 1) return "does not ring after garbage in storage";
  const t2 = tab(makeStore(new Map([[KEYS.pending, JSON.stringify([{ id: "x", ts: "noon", cam: 5, title: null }])]])), clock);
  const p = t2.alarm.pending[0];
  if (!p || p.ts !== null || p.cam !== "" || p.title !== "") return "a malformed stored alarm was not cleaned: " + JSON.stringify(p);
  return null;
};

S.storage_blocked_still_rings_and_stops = () => {
  const clock = { now: T0 };
  const store = { get: () => null, set: () => {} };   // the dashboard's helper when localStorage throws
  const t = primed(store, clock);
  const e = ev("h", "high", clock.now);
  t.alarm.fromEvents([e], [e]);
  if (t.beeps !== 1) return "no ring without storage";
  t.alarm.ack();
  t.tick(3);
  if (t.beeps !== 1) return "Acknowledge did not stop it without storage";
  return null;
};

// ---- the watch on /api/events

function fakeServer() {
  const s = { events: [], urls: [], fail: false };
  s.fetchJson = async (url) => {
    s.urls.push(url);
    if (s.fail) throw new Error("offline");
    const q = new URLSearchParams(url.split("?")[1]);
    const since = q.has("since") ? Number(q.get("since")) : null;
    return s.events.filter((e) => since == null || e.ts >= since)
      .sort((a, b) => b.ts - a.ts).slice(0, Number(q.get("limit")));
  };
  return s;
}

S.watch_asks_since_the_newest_event_and_hands_each_one_over_once = async () => {
  const srv = fakeServer();
  const got = [];
  const w = createWatch({ fetchJson: srv.fetchJson, onEvents: (events, unseen) => got.push(unseen.map((e) => e.id)) });
  srv.events.push(ev("a", "high", T0));
  await w.tick();
  srv.events.push(ev("b", "high", T0 + 2000));
  await w.tick();
  await w.tick();
  if (srv.urls[0] !== "/api/events?limit=500") return "first look: " + srv.urls[0];
  if (srv.urls[1] !== `/api/events?limit=500&since=${T0 / 1000 - 10}`) return "second look: " + srv.urls[1];
  if (JSON.stringify(got) !== JSON.stringify([["a"], ["b"], []])) return "handed over: " + JSON.stringify(got);
  return null;
};

S.watch_does_not_cut_a_burst_at_thirty = async () => {
  const srv = fakeServer();
  let unseenTotal = 0;
  const w = createWatch({ fetchJson: srv.fetchJson, onEvents: (events, unseen) => { unseenTotal += unseen.length; } });
  srv.events.push(ev("first", "low", T0));
  await w.tick();
  for (let i = 0; i < 45; i++) srv.events.push(ev("burst" + i, i === 0 ? "high" : "low", T0 + 1000 + i * 10));
  await w.tick();
  if (unseenTotal !== 46) return `handed over ${unseenTotal} of 46 events`;
  return null;
};

S.watch_keeps_an_event_stored_late_with_an_earlier_time = async () => {
  const srv = fakeServer();
  const got = [];
  const w = createWatch({ fetchJson: srv.fetchJson, onEvents: (events, unseen) => got.push(...unseen.map((e) => e.id)) });
  srv.events.push(ev("cam2", "low", T0 + 3000));
  await w.tick();
  srv.events.push(ev("cam1", "high", T0 + 1000));   // another camera's frame, stored after cam2's
  await w.tick();
  if (!got.includes("cam1")) return "an event with an earlier frame time, stored later, was lost";
  return null;
};

S.watch_loses_nothing_while_the_server_is_away = async () => {
  const srv = fakeServer();
  const got = [];
  const w = createWatch({ fetchJson: srv.fetchJson, onEvents: (events, unseen) => got.push(...unseen.map((e) => e.id)) });
  srv.events.push(ev("a", "low", T0));
  await w.tick();
  srv.fail = true;
  srv.events.push(ev("b", "high", T0 + 1000));
  await w.tick();
  await w.tick();
  srv.fail = false;
  await w.tick();
  if (got.join() !== "a,b") return "after the outage: " + got.join();
  return null;
};

S.watch_does_not_overlap_a_slow_answer = async () => {
  let release;
  let calls = 0;
  const w = createWatch({
    fetchJson: () => { calls++; return new Promise((r) => { release = () => r([]); }); },
    onEvents: () => {},
  });
  const first = w.tick();
  const second = await w.tick();
  release();
  await first;
  if (second !== null || calls !== 1) return `a second look started while the first hung (calls ${calls}, answer ${second})`;
  return null;
};

S.watch_looks_again_at_once_after_a_slow_answer = async () => {
  let local = 0;
  const waits = [];
  const w = createWatch({
    fetchJson: async () => { local += 1100; return []; },   // each answer takes 1.1 s
    clock: () => local,
    onEvents: () => {},
  });
  w.run((fn, ms) => waits.push(ms));
  await new Promise((r) => setTimeout(r, 10));
  if (waits[0] !== 0) return `after a 1.1 s answer it waits ${waits[0]} ms, want 0`;
  const fast = [];
  createWatch({ fetchJson: async () => { local += 50; return []; }, clock: () => local, onEvents: () => {} })
    .run((fn, ms) => fast.push(ms));
  await new Promise((r) => setTimeout(r, 10));
  if (fast[0] !== 950) return `after a 50 ms answer it waits ${fast[0]} ms, want 950`;
  return null;
};

S.watch_looks_quickly_while_a_hard_hat_verdict_is_awaited = async () => {
  let local = 0;
  let verified = null;
  const srv = { fetchJson: async () => { local += 20; return [ev("h", "high", T0, { rule_type: "no_helmet", verified, verify_note: verified == null ? "" : "probe" })]; } };
  const waits = [];
  let next = null;
  const w = createWatch({ fetchJson: srv.fetchJson, clock: () => local, quick: true, onEvents: () => {} });
  w.run((fn, ms) => { waits.push(ms); next = fn; });
  await new Promise((r) => setTimeout(r, 10));
  verified = true;                                       // the verdict is in by the next look
  await next();
  if (waits[0] !== 230 || waits[1] !== 980) return `waits ${JSON.stringify(waits)}, want [230, 980]`;
  return null;
};

S.watch_looks_quickly_only_when_asked = async () => {
  let local = 0;
  const waits = [];
  createWatch({
    fetchJson: async () => { local += 20; return [ev("h", "high", T0, { rule_type: "no_helmet", verified: null, verify_note: "" })]; },
    serverNow: () => T0, clock: () => local, onEvents: () => {},   // quick not given: the double-check is not followed
  }).run((fn, ms) => waits.push(ms));
  await new Promise((r) => setTimeout(r, 10));
  if (waits[0] !== 980) return `waits ${waits[0]} ms without quick looks, want 980`;
  return null;
};

S.watch_stops_looking_quickly_for_a_verdict_that_never_comes = async () => {
  let local = 0;
  const waits = [];
  const w = createWatch({
    fetchJson: async () => { local += 20; return [ev("h", "high", T0, { rule_type: "no_helmet", verified: null, verify_note: "" })]; },
    serverNow: () => T0 + 60_000,             // the alert is a minute old and was never sent to the check
    clock: () => local,
    quick: true,
    onEvents: () => {},
  });
  w.run((fn, ms) => waits.push(ms));
  await new Promise((r) => setTimeout(r, 10));
  if (waits[0] !== 980) return `waits ${waits[0]} ms after an answer with a minute-old unjudged alert, want 980`;
  return null;
};

S.event_to_first_beep_stays_inside_two_seconds = async () => {
  // a small discrete-event simulation of the real watch, relay and alarm: an event is stored at
  // every 50 ms phase of the look cycle, each /api/events answer takes L ms, and a hard-hat alert
  // never gets a verdict (the slowest case with followDoubleCheck: true)
  async function worst(L, hardHat) {
    let max = 0;
    for (let phase = 0; phase < 1000; phase += 50) {
      const sim = { now: 0, q: [] };
      const at = (t, fn) => { sim.q.push({ t, fn }); sim.q.sort((a, b) => a.t - b.t); };
      const stored = [];
      const insertAt = 5000 + phase;
      at(insertAt, () => stored.push(hardHat
        ? { id: "x", severity: "high", ts: insertAt / 1000, rule_type: "no_helmet", verified: null, verify_note: "" }
        : { id: "x", severity: "high", ts: insertAt / 1000, rule_type: "person_present" }));
      let firstBeep = null;
      const alarm = createAlarm({
        store: makeStore(), now: () => sim.now, openedAt: () => 0, clock: () => sim.now,
        beep: () => { if (firstBeep == null) firstBeep = sim.now; }, changed: () => {},
        setInterval: () => 1, clearInterval: () => {}, setTimeout: (fn, ms) => at(sim.now + ms, fn), ...CHECK,
      });
      const relay = createRelay({ alarm, now: () => sim.now });
      const watch = createWatch({
        fetchJson: (url) => new Promise((resolve) => {
          const since = Number(new URLSearchParams(url.split("?")[1]).get("since") || -Infinity);
          const answer = stored.filter((e) => e.ts >= since).map((e) => ({ ...e }));
          at(sim.now + L, () => resolve(answer));
        }),
        serverNow: () => sim.now, clock: () => sim.now, quick: true, onEvents: (events, unseen) => relay.onEvents(events, unseen),
      });
      watch.run((fn, ms) => at(sim.now + ms, fn));
      while (sim.q.length && sim.q[0].t <= 9000) {
        const { t, fn } = sim.q.shift();
        sim.now = t;
        fn();
        await new Promise((r) => setImmediate(r));
      }
      if (firstBeep == null) return Infinity;
      max = Math.max(max, firstBeep - insertAt);
    }
    return max;
  }
  const out = [];
  for (const L of [15, 300, 600]) {
    const plain = await worst(L, false), hard = await worst(L, true);
    out.push({ L, plain, hard });
    if (plain > 1000 + L + 10) return `ordinary high event, answers ${L} ms: worst ${plain} ms (want <= ${1000 + L + 10})`;
    if (hard > 1000 + Math.max(250, L) + L + 10) return `hard-hat alert without a verdict, answers ${L} ms: worst ${hard} ms`;
    if (plain >= 2000 || hard >= 2000) return `over 2 s: ${JSON.stringify(out)}`;
  }
  return null;
};

S.watch_is_not_blinded_by_an_event_from_the_future = async () => {
  const srv = fakeServer();
  const got = [];
  let server = T0;
  const w = createWatch({ fetchJson: srv.fetchJson, serverNow: () => server, onEvents: (events, unseen) => got.push(...unseen.map((e) => e.id)) });
  srv.events.push(ev("ahead", "low", T0 + 3600_000));    // stored before the clock was set back an hour
  await w.tick();
  server += 2000;
  srv.events.push(ev("now", "high", T0 + 1500));
  await w.tick();
  if (!got.includes("now")) return "a new event after one from the future was not handed over: " + got.join();
  return null;
};

// the worker file in a vm with fake worker globals; its first answer holds a hard-hat alert without a verdict
function fakeWorker() {
  const w = { posted: [], loops: [], urls: [] };
  const ctx = {
    console, AbortController, URLSearchParams, Date,
    setTimeout: (fn, ms) => { if (ms <= 1000) w.loops.push({ fn, ms }); return 1; },   // the 5 s abort timers are not run
    clearTimeout: () => {},
    postMessage: (m) => w.posted.push(m),
    fetch: async (url) => {
      w.urls.push(url);
      return { ok: true, status: 200, headers: { get: (h) => (h === "date" ? new Date(T0).toUTCString() : null) },
               json: async () => (url.includes("since") ? [] : [ev("w1", "high", T0 + 3600_000),
                 ev("h1", "high", T0, { rule_type: "no_helmet", verified: null, verify_note: "" })]) };
    },
  };
  ctx.self = ctx;
  ctx.importScripts = (name) => vm.runInContext(fs.readFileSync(path.join(WEB, name), "utf8"), ctx);
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(WEB, "alarm_watch.js"), "utf8"), ctx);
  w.send = (data) => ctx.onmessage({ data });
  return w;
}

S.worker_glue_posts_what_the_watch_finds = async () => {
  const w = fakeWorker();
  w.send({ hello: true });                              // not a start
  await new Promise((r) => setTimeout(r, 20));
  if (w.urls.length) return "the worker looked before the page said start";
  w.send({ start: true, quick: false });
  w.send({ start: true, quick: false });                // a second start is ignored
  await new Promise((r) => setTimeout(r, 50));
  if (w.loops.length !== 1) return "the worker does not look again (or started twice)";
  if (w.loops[0].ms < 500) return `told quick: false, it looks again after ${w.loops[0].ms} ms`;
  await w.loops[0].fn();
  const first = w.posted[0];
  if (!first || first.unseen.map((e) => e.id).join() !== "w1,h1") return "the worker did not post the events: " + JSON.stringify(w.posted);
  if (!(Math.abs(first.serverNow - T0) < 3000)) return "the worker did not pass on the server's time: " + first.serverNow;
  if (w.posted.length !== 2 || w.posted[1].unseen.length) return "the second look posted again: " + JSON.stringify(w.posted);
  // w1 is an hour ahead of the server's Date header: the second look must not start from w1's time
  const since = Number(new URLSearchParams(w.urls[1].split("?")[1]).get("since"));
  if (!(Math.abs(since - (T0 / 1000 - 10)) < 3)) return "the worker ignored the server's clock: " + w.urls[1];
  const q = fakeWorker();
  q.send({ start: true, quick: true });
  await new Promise((r) => setTimeout(r, 50));
  if (!q.loops.length || q.loops[0].ms > 250) return "told quick: true, it did not look again quickly";
  return null;
};

// ---- the relay between a watch and the alarm

S.relay_hands_each_event_over_once_when_the_watch_starts_again = () => {
  const clock = { now: T0 };
  const got = [];
  const relay = createRelay({ alarm: { fromEvents: (events, unseen) => got.push(unseen.map((e) => e.id)) }, now: () => clock.now });
  if (relay.lastAnswer !== null) return "an answer before any look";
  const a = ev("a", "high", T0 - 300_000), b = ev("b", "high", T0);
  relay.onEvents([b, a], [b, a]);          // the worker's first look
  clock.now += 1000;
  relay.onEvents([b, a], [b, a]);          // the page's watch took over and starts from scratch
  if (JSON.stringify(got) !== JSON.stringify([["b", "a"], []])) return "handed over: " + JSON.stringify(got);
  if (relay.lastAnswer !== T0 + 1000) return "lastAnswer " + relay.lastAnswer;
  return null;
};

// ---- the beep, on a fake AudioContext

function fakeContext(state) {
  const log = [];
  const node = (name) => ({
    name, type: null,
    frequency: { setValueAtTime: (v, t) => log.push([name + ".freq", v, t]), exponentialRampToValueAtTime: (v, t) => log.push([name + ".ramp", v, t]) },
    gain: { setValueAtTime: (v, t) => log.push([name + ".gain", v, t]), exponentialRampToValueAtTime: (v, t) => log.push([name + ".gainRamp", v, t]) },
    connect: (to) => log.push([name + ".connect", to.name]),
    start: (t) => log.push([name + ".start", t]),
    stop: (t) => log.push([name + ".stop", t]),
  });
  return {
    log, state, currentTime: 12.5, destination: { name: "destination" }, resumed: 0,
    createOscillator: () => node("osc"), createGain: () => node("gain"),
    resume() { this.resumed += 1; return Promise.resolve(); },
  };
}

S.beeper_plays_a_tone_into_the_speakers = () => {
  const ctx = fakeContext("running");
  const beep = createBeeper({ context: () => ctx, muted: () => false, clicked: () => true });
  if (beep() !== true) return "beep() did not play";
  const has = (entry) => ctx.log.some((x) => JSON.stringify(x) === JSON.stringify(entry));
  for (const want of [["osc.connect", "gain"], ["gain.connect", "destination"], ["osc.start", 12.5], ["osc.stop", 12.78], ["osc.freq", 880, 12.5]]) {
    if (!has(want)) return "missing " + JSON.stringify(want) + " in " + JSON.stringify(ctx.log);
  }
  return null;
};

S.beeper_is_silent_when_muted_or_held_back = () => {
  const ctx = fakeContext("running");
  let muted = true;
  const beep = createBeeper({ context: () => ctx, muted: () => muted, clicked: () => false });
  if (beep() !== false || ctx.log.length) return "played while muted";
  muted = false;
  ctx.state = "suspended";
  if (beep() !== false || ctx.log.length || ctx.resumed) return "a never-clicked page tried to play or resume";
  if (createBeeper({ context: () => null, muted: () => false, clicked: () => true })() !== false) return "played without a context";
  return null;
};

S.beeper_resumes_a_context_suspended_again_on_a_clicked_page = () => {
  const ctx = fakeContext("suspended");
  const beep = createBeeper({ context: () => ctx, muted: () => false, clicked: () => true });
  if (beep() !== false || ctx.resumed !== 1 || ctx.log.length) return `resumed ${ctx.resumed} times, log ${JSON.stringify(ctx.log)}`;
  return null;
};

(async () => {
  const out = {};
  for (const [name, fn] of Object.entries(S)) {
    try { out[name] = await fn(); } catch (e) { out[name] = "threw: " + (e && e.stack || e); }
  }
  process.stdout.write(JSON.stringify(out));
})();
"""

SCENARIOS = [
    "first_list_is_history",
    "first_list_rings_an_event_stored_after_the_page_opened",
    "new_high_event_rings_at_once_and_repeats",
    "camera_offline_rings_and_camera_online_does_not",
    "a_camera_alarm_keeps_its_rule_id_across_a_reload",
    "low_and_medium_events_do_not_ring",
    "acknowledge_stops_it",
    "hard_hat_false_alarm_judged_before_it_rings_never_rings",
    "hard_hat_confirmed_rings_at_once",
    "hard_hat_without_a_verdict_rings_after_the_wait",
    "hard_hat_timer_that_fires_early_sets_itself_again",
    "hard_hat_judged_false_while_ringing_stops_in_every_tab",
    "hard_hat_wait_is_timed_by_the_local_clock",
    "hard_hat_check_undecided_or_off_rings_at_once",
    "by_default_a_hard_hat_alert_rings_until_acknowledged_whatever_the_check_says",
    "other_rule_types_do_not_wait_for_a_verdict",
    "a_hundred_alarms_are_kept",
    "the_last_list_time_is_stored_at_most_every_five_seconds",
    "muted_does_not_beep_but_keeps_the_alarm",
    "mute_survives_a_reload_and_reaches_other_tabs",
    "an_alarm_not_acknowledged_survives_a_reload",
    "an_alarm_left_for_half_a_day_is_dropped",
    "reload_does_not_miss_an_event_from_just_before_it",
    "reload_after_an_outage_rings_what_came_in_meanwhile",
    "old_events_after_an_outage_do_not_ring",
    "acknowledge_in_one_tab_stops_the_other",
    "a_slower_tab_does_not_bring_an_acknowledged_alarm_back",
    "acknowledge_keeps_another_tabs_newer_alarm",
    "garbage_in_storage_starts_clean",
    "storage_blocked_still_rings_and_stops",
    "watch_asks_since_the_newest_event_and_hands_each_one_over_once",
    "watch_does_not_cut_a_burst_at_thirty",
    "watch_keeps_an_event_stored_late_with_an_earlier_time",
    "watch_loses_nothing_while_the_server_is_away",
    "watch_does_not_overlap_a_slow_answer",
    "watch_looks_again_at_once_after_a_slow_answer",
    "watch_looks_quickly_while_a_hard_hat_verdict_is_awaited",
    "watch_looks_quickly_only_when_asked",
    "watch_stops_looking_quickly_for_a_verdict_that_never_comes",
    "event_to_first_beep_stays_inside_two_seconds",
    "watch_is_not_blinded_by_an_event_from_the_future",
    "worker_glue_posts_what_the_watch_finds",
    "relay_hands_each_event_over_once_when_the_watch_starts_again",
    "beeper_plays_a_tone_into_the_speakers",
    "beeper_is_silent_when_muted_or_held_back",
    "beeper_resumes_a_context_suspended_again_on_a_clicked_page",
]


def node_or_skip() -> str:
    node = shutil.which("node")
    if node:
        return node
    if os.environ.get("CI"):
        pytest.fail("node is not installed on the CI runner: the alarm tests would not run")
    pytest.skip("node is not installed")


@pytest.fixture(scope="module")
def scenario_results(tmp_path_factory):
    node = node_or_skip()
    script = tmp_path_factory.mktemp("alarm") / "scenarios.js"
    script.write_text(SCENARIOS_JS, encoding="utf-8")
    r = subprocess.run([node, str(script), str(WEB)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_every_scenario_is_listed(scenario_results):
    assert sorted(scenario_results) == sorted(SCENARIOS)


@pytest.mark.parametrize("name", SCENARIOS)
def test_alarm_behaviour(scenario_results, name):
    assert scenario_results[name] is None, scenario_results[name]


# ---- the dashboard stays wired to alarm.js and the worker (the browser run in the PR report covers the rest)

def test_index_loads_alarm_js_before_app_js():
    a, b = HTML.find('src="/static/alarm.js"'), HTML.find('src="/static/app.js"')
    assert 0 <= a < b


def test_every_alarm_element_is_in_the_page_and_used_by_the_script():
    for el in ("alarmDock", "alarmBar", "alarmText", "alarmMore", "alarmAck", "alarmUnlock", "alarmWarn", "btnAlarmSound"):
        assert f'id="{el}"' in HTML, f"index.html has no #{el}"
        assert f'$("{el}")' in APP or f'setText("{el}"' in APP, f"app.js never looks up #{el}"
    # until alarm.js has loaded there is no mute button to suggest a sound
    assert re.search(r'<button[^>]*id="btnAlarmSound"[^>]*\bhidden\b', HTML)


def test_the_watch_and_the_buttons_reach_the_alarm():
    # (the browser run in the PR report is what shows these lines work; here they must stay present)
    assert 'new Worker("/static/alarm_watch.js")' in APP
    assert "alarmRelay.onEvents(e.data.events, e.data.unseen || [])" in APP          # worker -> relay
    assert "onEvents: (events, unseen) => alarmRelay.onEvents(events, unseen)" in APP  # page watch -> relay
    assert "createRelay({ alarm," in APP
    assert "window.SayGuardAlarm.createWatch(" in APP and "watch.run(" in APP   # the fallback without a worker
    assert "watch.run(setTimeout)" in WATCH_JS and 'headers.get("date")' in WATCH_JS
    # no automatic reload at all (B6, #33): a config change redraws in place, and a reloaded page would be silent
    # until a click (before B6: no reload while an alarm waited for "Acknowledge")
    assert "location.reload" not in APP and "function userBusy" not in APP
    # #31's behaviour until lead decides (web/alarm.js: followDoubleCheck)
    assert "const ALARM_FOLLOWS_DOUBLE_CHECK = false;" in APP
    assert "followDoubleCheck: ALARM_FOLLOWS_DOUBLE_CHECK," in APP
    assert "A.createBeeper({" in APP and "beep: () => alarmBeep()" in APP
    assert 'importScripts("alarm.js")' in WATCH_JS and "createWatch(" in WATCH_JS
    # the watch starts with the page (bindAlarm), not after /api/state; the worker is told the mode
    # and its answers carry the server's time
    bind = APP[APP.index("function bindAlarm"):APP.index("// ------------------------------------------------------------------ Stage II")]
    assert "startAlarmWatch();" in bind
    assert "startAlarmWatch();" not in APP[APP.index("async function pollState"):APP.index("function setOffline")]
    # and nowhere else: pollState now reaches refreshConfig / applyConfig, which must not start a second watch
    assert APP.count("startAlarmWatch();") == 1
    assert "worker.postMessage({ start: true, quick: ALARM_FOLLOWS_DOUBLE_CHECK });" in APP
    assert "quick: ALARM_FOLLOWS_DOUBLE_CHECK," in APP
    assert "alarmSkewMs = e.data.serverNow - Date.now();" in APP
    assert "alarm.ack()" in APP and "alarm.setMuted(!alarm.muted)" in APP
    # after Acknowledge the keyboard focus goes to the mute button (read before the bar hides)
    assert "const hadFocus = document.activeElement === ack;" in APP and "if (hadFocus && bell && !bell.hidden) bell.focus();" in APP
    assert "alarm.onStorage(e.key)" in APP
    assert "A.createAlarm({" in APP and "bindAlarm();" in APP


def test_storage_goes_through_the_wrapped_helper():
    # localStorage throws in some private windows and when site data is blocked: app.js touches it
    # only inside the try/catch `store` helper, and alarm.js only through the store it is given
    code_lines = [ln for ln in APP.splitlines() if "localStorage." in ln and not ln.lstrip().startswith("//")]
    assert len(code_lines) == 2 and all("try {" in ln and "catch" in ln for ln in code_lines), code_lines
    assert "localStorage" not in ALARM_JS and "localStorage" not in WATCH_JS
    assert re.search(r"createAlarm\(\{\s*store,", APP)


def test_alarm_texts_exist_in_both_languages():
    keys = ("alarm_unlock", "alarm_unsupported", "alarm_unlock_failed", "alarm_failed", "alarm_watch_down",
            "alarm_unlocked", "alarm_unlocked_muted",
            "alarm_title", "alarm_ack", "alarm_more", "alarm_muted_note", "sound_on", "sound_off",
            "btn_alarm_sound", "btn_alarm_muted")
    for key in keys:
        assert len(re.findall(rf"^\s+{key}: \"", APP, re.M)) == 2, f"{key}: needs one English and one Chinese text"
        assert f'"{key}"' in APP or f"data-i18n=\"{key}\"" in HTML, f"{key} is never used"


@pytest.mark.parametrize("name", ["app.js", "alarm.js", "alarm_watch.js"])
def test_scripts_parse(name):
    r = subprocess.run([node_or_skip(), "--check", str(WEB / name)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr

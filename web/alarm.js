/* SayGuard dashboard alarm sound (B3, #31): which events ring, and when the ringing stops.

   This file decides, and makes the beep on an AudioContext it is given.  app.js owns the
   AudioContext, the bar and the buttons; web/alarm_watch.js runs the watch below in a worker.
   There is no DOM code here, so tests/test_alarm_sound.py runs it under Node.  In a page or a
   worker it sets SayGuardAlarm.

   createAlarm:
   - A new event whose severity is in SEVERITIES (a rule, or a camera going offline) rings: one
     beep at once, then one every repeatMs, until someone presses "Acknowledge".  "low" (a camera
     back online) never rings.
   - followDoubleCheck: true (lead decides on #31; app.js passes false until then, which is what
     #31 says): hard-hat alerts (rule_type CHECKED_TYPE) follow the double-check, as the alert
     outputs do (docs/INTERFACES.md, "When to send"), with a shorter wait because the alarm has
     2 s.  A false alarm never rings; "could not decide" (verified null with a verify_note, which
     is also what a disabled check writes) rings at once; one not judged yet waits until it is
     HOLD_MS old (by its own time), then rings; a ringing one the check later calls false ends.
   - Mute is per browser, like the language.  A muted page still lists the alarm, without sound.
   - Alarms not acknowledged yet, and the ids already acknowledged, are kept in storage.  A reload
     is not an "Acknowledge", and acknowledging in one tab stops the others (the storage event)
     without a slower tab adding the same event back.  An alarm left unacknowledged for
     PENDING_MAX_AGE_MS is dropped.
   - The page's first event list is history, except events up to INSERT_SLACK_MS older than the
     page (a rule event carries its frame's time, a little before it is stored) or, after a
     reload, than the last list this browser fetched within MAX_AGE_MS (a reload after an outage
     still rings what came in meanwhile).

   createWatch: the alarm's own look at /api/events, apart from the dashboard's /api/state poll
   (that one also waits for slower checks, such as whether the language model answers, so a new
   event would reach the alarm seconds late).  Each look asks only for events since the newest one
   seen (never later than the server's clock), so a burst of events between two looks is not cut
   off at the dashboard's 30; the first look takes the latest WATCH_LIMIT.  run() looks once a
   second, right after a slow answer, and, with quick: true (the double-check followed), every
   QUICK_MS while a hard-hat alert at most QUICK_FOR_S seconds old (by the server's clock) has no
   verdict yet, so the alarm sees the verdict, or the end of the wait, within QUICK_MS.
   The 2 s from an event being stored to the first beep needs /api/events to answer quickly: the
   worst case is about 1 s plus one answer time (simulated up to 600 ms answers in
   event_to_first_beep_stays_inside_two_seconds; at about 1 s answers it reaches 2 s).

   createRelay: between a watch and the alarm.  It hands each event over once even when the watch
   starts again from scratch (the page takes over from a worker that failed), and remembers when
   the watch last had an answer.

   createBeeper: one 0.28 s falling tone, or nothing when muted or the browser holds sound back. */
"use strict";

(function (root) {
  const SEVERITIES = new Set(["high"]);
  const CHECKED_TYPE = "no_helmet";    // the rule type the double-check judges (sayguard/events.py)
  const HOLD_MS = 1000;                // a hard-hat alert not judged yet rings when it is this old (its ts)
  const QUICK_MS = 250;                // the watch looks this often while such an alert waits
  const QUICK_FOR_S = 3;               // ... if it is at most this old
  const MAX_AGE_MS = 10 * 60 * 1000;   // an event a page missed (server restart, lost link) still rings if this recent
  const PENDING_MAX_AGE_MS = 12 * 3600 * 1000;   // an alarm nobody acknowledged for half a day is dropped
  const KEEP = 100;                    // alarms not acknowledged yet, newest first
  const ACKED_KEEP = 500;              // acknowledged ids remembered
  const INSERT_SLACK_MS = 10 * 1000;   // a rule event's ts is its frame's time, before it is stored (more under load)
  const SEEN_WRITE_MS = 5000;          // how often the time of the last list is stored (other tabs get a storage event)
  const WATCH_LIMIT = 500;             // the server's cap
  const RELAY_KEEP = 5000;             // event ids a relay remembers
  const KEYS = {
    muted: "sayguard.alarm.muted",
    pending: "sayguard.alarm.pending",
    acked: "sayguard.alarm.acked",
    seen: "sayguard.alarm.seen_until",
  };

  const isNum = (v) => typeof v === "number" && Number.isFinite(v);

  /* opts:
     store      {get(key) -> string | null, set(key, value)}; must not throw (the dashboard's try/catch helper)
     now()      server time in ms (compared with event times)
     openedAt() server time in ms when the page opened
     beep()     plays one beep (createBeeper's)
     changed()  the alarm state changed: redraw
     clock()    a local steady clock in ms for the hard-hat wait (the server time moves with each
                new estimate of the skew); default Date.now
     followDoubleCheck   default false (see above)
     repeatMs, setInterval, clearInterval, setTimeout: optional, for tests */
  function createAlarm(opts) {
    const store = opts.store;
    const repeatMs = opts.repeatMs || 1000;
    const setIv = opts.setInterval || ((fn, ms) => setInterval(fn, ms));
    const clearIv = opts.clearInterval || ((id) => clearInterval(id));
    const later = opts.setTimeout || ((fn, ms) => setTimeout(fn, ms));
    const clock = opts.clock || (() => Date.now());
    const followCheck = opts.followDoubleCheck === true;

    function readList(key) {
      try {
        const v = JSON.parse(store.get(key) || "[]");
        return Array.isArray(v) ? v : [];
      } catch {
        return [];   // unreadable: start clean rather than break the page
      }
    }

    function readAcked() {
      return new Set(readList(KEYS.acked).filter((id) => typeof id === "string").slice(-ACKED_KEEP));
    }

    function readPending() {
      return readList(KEYS.pending).filter((p) => p && typeof p.id === "string").map((p) => ({
        id: p.id,
        ts: isNum(p.ts) ? p.ts : null,
        cam: typeof p.cam === "string" ? p.cam : "",
        title: typeof p.title === "string" ? p.title : "",
        rule: typeof p.rule === "string" ? p.rule : "",
      }));
    }

    const st = {
      muted: store.get(KEYS.muted) === "1", acked: readAcked(), pending: [], timer: null, primed: false,
      held: new Map(),        // id -> {item, localDue}: hard-hat alerts waiting for their verdict
      seenWritten: -Infinity,
    };

    // one list: newest first, each id once, nothing acknowledged, nothing older than PENDING_MAX_AGE_MS
    function merge(...lists) {
      const oldest = opts.now() - PENDING_MAX_AGE_MS;
      const ids = new Set();
      const out = [];
      for (const p of lists.flat()) {
        if (ids.has(p.id) || st.acked.has(p.id) || (p.ts != null && p.ts * 1000 < oldest)) continue;
        ids.add(p.id);
        out.push(p);
      }
      out.sort((a, b) => (b.ts || 0) - (a.ts || 0));
      return out.slice(0, KEEP);
    }

    function savePending() {
      store.set(KEYS.pending, JSON.stringify(st.pending));
    }

    function saveAcked() {
      const ids = [...st.acked].slice(-ACKED_KEEP);
      st.acked = new Set(ids);
      store.set(KEYS.acked, JSON.stringify(ids));
    }

    function sync() {
      const ring = st.pending.length > 0 && !st.muted;
      if (ring && st.timer == null) {
        st.timer = setIv(() => opts.beep(), repeatMs);
        opts.beep();
      } else if (!ring && st.timer != null) {
        clearIv(st.timer);
        st.timer = null;
      }
      opts.changed();
    }

    function item(ev) {
      return {
        id: ev.id,
        ts: isNum(ev.ts) ? ev.ts : null,
        cam: typeof ev.cam_id === "string" ? ev.cam_id : "",
        title: String(ev.message || ev.rule_name || ""),
        rule: typeof ev.rule_id === "string" ? ev.rule_id : "",   // the page shows a system event's title in its language
      };
    }

    function add(items) {
      st.pending = merge(items, st.pending, readPending());
      savePending();
      sync();
    }

    // A held hard-hat alert is due when it is HOLD_MS old by its own time: when first seen, that is
    // turned into a deadline on the local steady clock.  The watch's quick looks check it (a
    // worker's timers are not slowed in a hidden tab); a local timer backs them up in case no look
    // comes, and sets itself again if it fired a little early.
    const isDue = (h) => clock() >= h.localDue;

    function releaseDue() {
      const due = [];
      let next = Infinity;
      for (const [id, h] of st.held) {
        if (isDue(h)) {
          st.held.delete(id);
          due.push(h.item);
        } else {
          next = Math.min(next, h.localDue - clock());
        }
      }
      if (next < Infinity) later(releaseDue, Math.max(1, next));
      if (due.length) add(due);
    }

    /* events: the latest event list (newest first), with the double-check's verdicts; unseen: the
       ones not handed over before.  The watch calls it after every look at /api/events. */
    function fromEvents(events, unseen) {
      const now = opts.now();
      let since = now - MAX_AGE_MS;
      const first = !st.primed;
      if (first) {
        st.primed = true;
        const opened = opts.openedAt();
        const last = Number(store.get(KEYS.seen));
        const from = isNum(last) && last > 0 && opened - last < MAX_AGE_MS ? Math.min(last, opened) : opened;
        since = Math.max(since, from - INSERT_SLACK_MS);
      }
      if (now - st.seenWritten >= SEEN_WRITE_MS) {
        store.set(KEYS.seen, String(now));
        st.seenWritten = now;
      }
      readAcked().forEach((id) => st.acked.add(id));   // another tab may have acknowledged before its storage event came

      // the double-check's state of each listed event: "false", "true", "undecided" or "waiting"
      const check = new Map();
      for (const e of events || []) {
        if (!e || typeof e.id !== "string") continue;
        check.set(e.id, e.verified === false ? "false" : e.verified === true ? "true" : e.verify_note ? "undecided" : "waiting");
      }
      const t = clock();
      // the double-check called a ringing alarm false: it ends, in every tab
      const judgedFalse = followCheck ? st.pending.filter((p) => check.get(p.id) === "false") : [];
      for (const p of judgedFalse) st.acked.add(p.id);
      const released = [];
      for (const [id, h] of st.held) {
        const c = check.get(id);
        if (c === "false") st.held.delete(id);
        else if (c === "true" || c === "undecided" || isDue(h)) {
          st.held.delete(id);
          released.push(h.item);
        }
      }

      const known = new Set(st.pending.map((p) => p.id));
      const fresh = (unseen || []).filter((ev) => ev && typeof ev.id === "string" && SEVERITIES.has(ev.severity)
        && !(followCheck && ev.verified === false) && !known.has(ev.id) && !st.acked.has(ev.id) && !st.held.has(ev.id)
        && (isNum(ev.ts) ? ev.ts * 1000 >= since : !first));
      const ringNow = [];
      for (const ev of fresh) {
        if (followCheck && ev.rule_type === CHECKED_TYPE && ev.verified == null && !ev.verify_note) {
          // not judged yet: wait for the verdict until the alert is HOLD_MS old
          const due = (isNum(ev.ts) ? ev.ts * 1000 : now) + HOLD_MS;
          const h = { item: item(ev), localDue: t + Math.max(0, due - now) };
          if (isDue(h)) {
            ringNow.push(h.item);
            continue;
          }
          st.held.set(ev.id, h);
          later(releaseDue, Math.max(1, h.localDue - t));
        } else {
          ringNow.push(item(ev));
        }
      }
      if (judgedFalse.length) saveAcked();
      if (!ringNow.length && !released.length && !judgedFalse.length) return;
      add(ringNow.concat(released));
    }

    function ack() {
      for (const p of st.pending) st.acked.add(p.id);
      saveAcked();
      st.pending = merge(readPending());   // what other tabs still hold, minus what was just acknowledged
      savePending();
      sync();
    }

    function setMuted(muted) {
      st.muted = !!muted;
      store.set(KEYS.muted, st.muted ? "1" : "0");
      sync();
    }

    // the `storage` event: another tab of this dashboard changed a key.  Reads only, so tabs never ping-pong.
    function onStorage(key) {
      if (key === KEYS.acked) {
        readAcked().forEach((id) => st.acked.add(id));
        st.pending = merge(st.pending);
      } else if (key === KEYS.pending) {
        st.pending = merge(st.pending, readPending());
      } else if (key === KEYS.muted) {
        st.muted = store.get(KEYS.muted) === "1";
      } else {
        return;
      }
      sync();
    }

    st.pending = merge(readPending());

    return {
      fromEvents, ack, setMuted, onStorage, sync,
      get muted() { return st.muted; },
      get pending() { return st.pending.slice(); },
      get ringing() { return st.timer != null; },
    };
  }

  /* opts:
     fetchJson(url) -> Promise of the parsed body; rejects on an HTTP error or a timeout
     onEvents(events, unseen)   events: this look's list, newest first; unseen: the ones not handed over before
     slackMs    how far before the newest ts seen to ask again (events are not stored in ts order:
                cameras are processed in batches, and a rule event carries its frame's time)
     serverNow()  the server's time in ms, when known: an event stored with a time ahead of the
                clock (the clock was set back) must not move the next look into the future
     clock()    a local steady clock in ms for run(); default Date.now
     quick      look every QUICK_MS while a verdict is awaited (only useful with followDoubleCheck)
     tick() resolves to true (an answer), false (no answer: the next look asks again from the same
     point) or null (skipped: the last look has not answered yet). */
  function createWatch(opts) {
    const slackS = (opts.slackMs == null ? INSERT_SLACK_MS : opts.slackMs) / 1000;
    const clock = opts.clock || (() => Date.now());
    const seen = new Map();   // id -> ts
    let newest = null;        // ts (s) of the newest event seen
    let busy = false;
    let quick = false;        // the last answer had a hard-hat alert waiting for its verdict

    function point() {          // ts (s) the next look starts from, before the slack
      const server = opts.serverNow ? opts.serverNow() : null;
      return isNum(server) ? Math.min(newest, server / 1000) : newest;
    }

    async function tick() {
      if (busy) return null;
      busy = true;
      try {
        const q = newest == null ? `limit=${WATCH_LIMIT}` : `limit=${WATCH_LIMIT}&since=${point() - slackS}`;
        const list = await opts.fetchJson(`/api/events?${q}`);
        if (!Array.isArray(list)) return false;
        const events = list.filter((e) => e && typeof e.id === "string");
        const unseen = events.filter((e) => !seen.has(e.id));
        for (const e of events) {
          const ts = isNum(e.ts) ? e.ts : null;
          seen.set(e.id, ts);
          if (ts != null && (newest == null || ts > newest)) newest = ts;
        }
        if (newest != null) {   // ids older than the window cannot come back in a `since` answer
          const from = point();
          for (const [id, ts] of seen) if (ts == null || ts < from - 2 * slackS) seen.delete(id);
        }
        const nowS = opts.serverNow && isNum(opts.serverNow()) ? opts.serverNow() / 1000 : newest;
        quick = !!opts.quick && events.some((e) => e.rule_type === CHECKED_TYPE && e.verified == null && !e.verify_note
          && isNum(e.ts) && e.ts >= nowS - QUICK_FOR_S);
        opts.onEvents(events, unseen);
        return true;
      } catch {
        return false;           // the server is away
      } finally {
        busy = false;
      }
    }

    // Looks once a second (every QUICK_MS while a verdict is awaited); after an answer that took
    // longer, looks again at once.  later: setTimeout.
    function run(later, intervalMs = 1000) {
      const loop = async () => {
        const t0 = clock();
        await tick();
        later(loop, Math.max(0, (quick ? QUICK_MS : intervalMs) - (clock() - t0)));
      };
      loop();
    }

    return { tick, run };
  }

  // opts: alarm (createAlarm's), now() in ms
  function createRelay(opts) {
    const handed = new Set();
    let lastAnswer = null;
    return {
      onEvents(events, unseen) {
        lastAnswer = opts.now();
        const fresh = (unseen || []).filter((e) => e && typeof e.id === "string" && !handed.has(e.id));
        for (const e of fresh) handed.add(e.id);
        if (handed.size > RELAY_KEEP) {   // oldest first: a Set keeps insertion order
          let n = handed.size - RELAY_KEEP;
          for (const id of handed) { if (n-- <= 0) break; handed.delete(id); }
        }
        opts.alarm.fromEvents(events || [], fresh);
      },
      get lastAnswer() { return lastAnswer; },
    };
  }

  /* opts: context() -> the AudioContext or null; muted() -> bool; clicked() -> bool: the page has
     had a click or a key (then a browser lets a suspended context resume without a new one).
     The returned beep() says whether it played. */
  function createBeeper(opts) {
    return function beep() {
      const ctx = opts.context();
      if (!ctx || opts.muted()) return false;
      if (ctx.state !== "running") {
        // suspended again (an audio device change) on a page clicked before: resume, and the page's
        // statechange handler beeps once it runs.  Never clicked: the page shows its prompt instead.
        if (opts.clicked()) {
          try { Promise.resolve(ctx.resume()).catch(() => {}); } catch { /* a closed context */ }
        }
        return false;
      }
      try {
        const t0 = ctx.currentTime;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(880, t0);
        osc.frequency.exponentialRampToValueAtTime(440, t0 + 0.28);
        gain.gain.setValueAtTime(0.35, t0);
        gain.gain.exponentialRampToValueAtTime(0.01, t0 + 0.28);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(t0);
        osc.stop(t0 + 0.28);
        return true;
      } catch (e) {
        if (typeof console !== "undefined") console.warn("Audio alarm failed", e);
        return false;
      }
    };
  }

  const api = { createAlarm, createWatch, createRelay, createBeeper, SEVERITIES, CHECKED_TYPE, HOLD_MS, KEYS };
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else root.SayGuardAlarm = api;
})(typeof window !== "undefined" ? window : globalThis);

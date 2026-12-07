/* SayGuard alarm watch (B3, #31): a dedicated worker that looks at /api/events once a second and
   posts what it finds to the dashboard page, where alarm.js decides whether to ring.

   A worker because browsers slow down the timers of a page that has been hidden for a while (a
   guard's dashboard is often behind the NVR window), and the page itself only polls /api/state.
   app.js runs the same watch on the page when a worker cannot start.

   It starts when the page posts {start: true, quick}.  Each answer is posted as
   {events, unseen, serverNow}; a look without an answer posts nothing (the page notices the
   silence). */
"use strict";

importScripts("alarm.js");

const TIMEOUT_MS = 5000;
let serverOffsetMs = null;   // from the answers' Date header (whole seconds; the watch allows 10 s)

function fetchJson(url) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
  return fetch(url, { cache: "no-store", signal: ctl.signal })
    .then((r) => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const date = Date.parse(r.headers.get("date") || "");
      if (Number.isFinite(date)) serverOffsetMs = date - Date.now();
      return r.json();
    })
    .finally(() => clearTimeout(timer));
}

const serverNow = () => (serverOffsetMs == null ? null : Date.now() + serverOffsetMs);

let started = false;
self.onmessage = (e) => {
  if (started || !e.data || !e.data.start) return;
  started = true;
  const watch = self.SayGuardAlarm.createWatch({
    fetchJson,
    serverNow,
    quick: !!e.data.quick,
    onEvents: (events, unseen) => self.postMessage({ events, unseen, serverNow: serverNow() }),
  });
  watch.run(setTimeout);
};

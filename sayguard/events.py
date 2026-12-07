"""Alert store: SQLite (stdlib) + anonymised JPEG snapshots on disk.

One connection is shared by the camera thread (add), the verifier (set_verified), the offline
watch (camera system events) and the API (reads), serialised by one lock.  Anything the
dashboard polls or a report scans must therefore keep that lock short: counts() aggregates in
SQL instead of decoding rows, and between() reads in keyset pages, taking the lock per page.
Nothing is kept forever but a camera's open offline event: purge_older_than() drops old rows
together with their snapshot files (a day of demo alerts is 0.6-0.9 GB of JPEGs).

Every event has a kind (docs/INTERFACES.md section 10): "violation" (a safety rule fired) or
"system" (something about SayGuard itself, such as a camera going offline; its rule_id starts
with "system_").  Only violations are alerts: counts() leaves system events out.  Every change
actually written (an add() that stores the event, a set_verified() that changes a row) gives the
event the next change number (seq); a refused add() and a set_verified() that changes nothing take
none.  subscribe() hands each change to its callbacks on a thread of its own, so a slow subscriber
(C6's webhook) never holds up the camera thread.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path

import cv2
import numpy as np

from .types import Event

log = logging.getLogger("sayguard.events")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, ts REAL, cam_id TEXT, cam_name TEXT, zone TEXT,
  rule_id TEXT, rule_name TEXT, rule_type TEXT, severity TEXT, message TEXT,
  track_id INTEGER, box TEXT, snapshot TEXT, verified INTEGER, verify_note TEXT, extra TEXT,
  kind TEXT NOT NULL DEFAULT 'violation', seq INTEGER
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v INTEGER NOT NULL);
"""
# made after the upgrade: an older database gets the columns first
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_events_seq ON events(seq);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events(kind, ts);
"""
COLUMNS = ("id", "ts", "cam_id", "cam_name", "zone", "rule_id", "rule_name", "rule_type", "severity", "message",
           "track_id", "box", "snapshot", "verified", "verify_note", "extra", "kind", "seq")
PAGE_ROWS = 5000
# Only hard-hat alerts are double-checked; every other rule type keeps verified=NULL for good.
CHECKED_TYPE = "no_helmet"

VIOLATION, SYSTEM = "violation", "system"
KINDS = (VIOLATION, SYSTEM)
SYSTEM_PREFIX = "system_"           # reserved: an event whose rule_id starts with it is a system event
CAMERA_OFFLINE, CAMERA_ONLINE = "system_camera_offline", "system_camera_online"
SUBSCRIBER_QUEUE = 1000             # changes waiting for the subscribers; beyond it the oldest is dropped
DROP_LOG_EVERY_S = 30.0

_INSERT = (f"INSERT OR REPLACE INTO events ({', '.join(COLUMNS)}) "
           f"VALUES ({', '.join(':' + c for c in COLUMNS)})")

_shared: dict[str, EventStore] = {}
_shared_lock = threading.Lock()


def kind_of(rule_id: str | None) -> str:
    return SYSTEM if str(rule_id or "").startswith(SYSTEM_PREFIX) else VIOLATION


class EventStore:
    def __init__(self, db_path: Path, snapshots_dir: Path):
        db_path, snapshots_dir = Path(db_path), Path(snapshots_dir)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.snap_dir = snapshots_dir
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self.version = 0
        self._migrate()
        # cam_id -> (id, ts) of the camera's open offline event: the last system_camera_* event of each camera
        self._open = self._load_open_offline()
        # subscribers: (token, callback); replaced, never edited, so add() can read it without a lock
        self._subs: list[tuple[object, Callable[[dict, str], None]]] = []
        self._subq: deque[tuple[dict, str]] = deque()
        self._sub_cv = threading.Condition()
        self._sub_thread: threading.Thread | None = None
        self._dropped = 0
        self._drop_logged = -DROP_LOG_EVERY_S

    @classmethod
    def shared(cls, db_path: Path, snapshots_dir: Path) -> EventStore:
        """The one store of this process for this database file (docs/INTERFACES.md section 10).  A pipeline
        rebuild gets the same object back, so subscriptions and the pairing of camera events survive it.  The
        snapshots folder is the one the first caller gave."""
        key = os.path.normcase(str(Path(db_path).resolve()))
        with _shared_lock:
            store = _shared.get(key)
            if store is None:
                store = _shared[key] = cls(db_path, snapshots_dir)
            elif os.path.normcase(str(Path(snapshots_dir).resolve())) != os.path.normcase(str(store.snap_dir.resolve())):
                log.warning("events: this database's store keeps its first snapshots folder; another one given "
                            "now is not used until SayGuard restarts")
            return store

    # ------------------------------------------------------------ schema
    def _migrate(self) -> None:
        """Brings a database from before B7 up to date, in one transaction.  kind and seq are new columns.
        Rows whose rule_id starts with system_ become system events, and their verified is cleared: the PR #5
        draft stored camera events as verified, which a system event never is.  Existing rows are numbered
        in time order, so seq covers them too.  meta.seq is the last change number given out; it lives
        apart from the rows so that a purge of the newest rows never hands a number out twice."""
        db = self._db
        db.executescript(SCHEMA)
        cols = {r[1] for r in db.execute("PRAGMA table_info(events)")}
        db.execute("BEGIN IMMEDIATE")
        try:
            if "kind" not in cols:
                db.execute("ALTER TABLE events ADD COLUMN kind TEXT NOT NULL DEFAULT 'violation'")
                n = db.execute("UPDATE events SET kind = ?, verified = NULL WHERE substr(rule_id, 1, ?) = ?",
                               (SYSTEM, len(SYSTEM_PREFIX), SYSTEM_PREFIX)).rowcount
                if n:
                    log.info("events: %d older camera event(s) marked as system events", n)
            if "seq" not in cols:
                db.execute("ALTER TABLE events ADD COLUMN seq INTEGER")
                rowids = [r[0] for r in db.execute("SELECT rowid FROM events ORDER BY ts, id")]
                db.executemany("UPDATE events SET seq = ? WHERE rowid = ?",
                               ((i, r) for i, r in enumerate(rowids, start=1)))
            db.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('seq', 0)")
            db.execute("UPDATE meta SET v = max(v, (SELECT COALESCE(MAX(seq), 0) FROM events)) WHERE k = 'seq'")
            db.commit()
        except BaseException:
            db.rollback()
            raise
        db.executescript(INDEXES)

    def _load_open_offline(self) -> dict[str, tuple[str, float]]:
        out: dict[str, tuple[str, float]] = {}
        for r in self._db.execute("SELECT id, ts, cam_id, rule_id FROM events WHERE kind = ? AND rule_id IN (?, ?) "
                                  "ORDER BY seq", (SYSTEM, CAMERA_OFFLINE, CAMERA_ONLINE)):
            if r["rule_id"] == CAMERA_OFFLINE:
                out[r["cam_id"]] = (r["id"], r["ts"])
            else:
                out.pop(r["cam_id"], None)
        return out

    # ------------------------------------------------------------ writes
    def save_snapshot(self, ev: Event, img: np.ndarray) -> str:
        day = time.strftime("%Y%m%d", time.localtime(ev.ts))
        d = self.snap_dir / day
        d.mkdir(parents=True, exist_ok=True)   # parents: the snapshots folder itself may have been cleared
        p = d / f"{ev.id}.jpg"
        # imencode + write_bytes instead of cv2.imwrite: imwrite cannot open a non-ASCII Windows path
        # (a work dir under a Chinese user name) and reports failure only as a False nobody checked
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok:
            raise ValueError("snapshot could not be encoded as JPEG")
        p.write_bytes(buf.tobytes())
        return str(p)

    def add(self, ev: Event) -> bool:
        """Stores the event under the next change number and hands it to the subscribers.

        A system event (rule_id system_...) is never double-checked and has no snapshot, whatever the caller
        set.  A camera event that would not change the camera's state is not stored, and False is returned: a
        second system_camera_offline while the camera's offline event is still open, or a system_camera_online
        without one.  That is checked under the store lock, so two offline watches (an old and a new pipeline
        during a rebuild) cannot both record one outage.  An online event gets extra.offline_s, the seconds
        since its offline event's ts, unless the caller set it."""
        kind = kind_of(ev.rule_id)
        if kind == SYSTEM:
            ev.verified, ev.snapshot = None, None
        with self._lock:
            opened = self._open.get(ev.cam_id)
            if ev.rule_id == CAMERA_OFFLINE and opened is not None:
                return False
            if ev.rule_id == CAMERA_ONLINE:
                if opened is None:
                    return False
                ev.extra = {**(ev.extra or {})}
                ev.extra.setdefault("offline_s", round(max(0.0, ev.ts - opened[1]), 1))
            row = self._write(_INSERT, {
                "id": ev.id, "ts": ev.ts, "cam_id": ev.cam_id, "cam_name": ev.cam_name, "zone": ev.zone,
                "rule_id": ev.rule_id, "rule_name": ev.rule_name, "rule_type": ev.rule_type,
                "severity": ev.severity, "message": ev.message, "track_id": ev.track_id,
                "box": json.dumps(ev.box), "snapshot": ev.snapshot,
                "verified": None if ev.verified is None else int(ev.verified), "verify_note": ev.verify_note,
                "extra": json.dumps(ev.extra), "kind": kind}, ev.id)
            if ev.rule_id == CAMERA_OFFLINE:
                self._open[ev.cam_id] = (ev.id, ev.ts)
            elif ev.rule_id == CAMERA_ONLINE:
                self._open.pop(ev.cam_id, None)
            self._publish(row, "added")
        return True

    def set_verified(self, event_id: str, verified: bool | None, note: str) -> None:
        """The double-check's verdict.  Only violations take one: a system event's verified stays null."""
        with self._lock:
            row = self._write("UPDATE events SET verified = :verified, verify_note = :note, seq = :seq "
                              "WHERE id = :id AND kind = 'violation'",
                              {"verified": None if verified is None else int(verified), "note": note,
                               "id": event_id}, event_id)
            self._publish(row, "verified")

    def _write(self, sql: str, params: dict, event_id: str) -> dict | None:
        """One change in one transaction: the next seq (the database's last one plus one), the write, and
        the changed row read back as /api/events shows it.  Call it with self._lock held.  None when the
        write changed nothing (the verdict of an event purged meanwhile); the seq is then not used up."""
        db = self._db
        if db.in_transaction:           # left open by a write that failed half-way: never write on top of it
            log.warning("events: a transaction was left open; rolling it back before this write")
            db.rollback()
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("UPDATE meta SET v = v + 1 WHERE k = 'seq'")
            seq = db.execute("SELECT v FROM meta WHERE k = 'seq'").fetchone()[0]
            if db.execute(sql, {**params, "seq": seq}).rowcount == 0:
                db.rollback()
                return None
            row = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            db.commit()
        except BaseException:
            db.rollback()
            raise
        self.version += 1
        return self._row(row)

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: Callable[[dict, str], None]) -> Callable[[], None]:
        """callback(event, change) for every change from now on; returns unsubscribe().  docs/INTERFACES.md
        section 10.  event is the row as /api/events returns it (kind and seq included; each callback gets
        its own copy); change is "added" or "verified".  Callbacks run on one thread of the store's own, in
        seq order, after the write is committed: add() and set_verified() never wait for them.  A callback
        that raises is logged and stays subscribed.  A full queue (SUBSCRIBER_QUEUE) drops its oldest change
        with a warning; a subscriber sees the gap in seq and catches up with changes_since()."""
        token = object()
        with self._sub_cv:
            self._subs = [*self._subs, (token, callback)]
            self._ensure_delivery()

        def unsubscribe() -> None:
            with self._sub_cv:
                self._subs = [s for s in self._subs if s[0] is not token]

        return unsubscribe

    def _ensure_delivery(self) -> None:
        """Start the delivery thread, or a new one if it died (call with self._sub_cv held)."""
        if self._sub_thread is None or not self._sub_thread.is_alive():
            if self._sub_thread is not None:
                log.error("the event subscribers' thread had ended; starting it again")
            self._sub_thread = threading.Thread(target=self._deliver, name="event-subscribers", daemon=True)
            self._sub_thread.start()

    def _publish(self, row: dict | None, change: str) -> None:
        """Queue one change for the subscribers.  Called under self._lock, right after the commit, so the
        queue is in seq order; it never waits for a subscriber."""
        if row is None or not self._subs:
            return
        with self._sub_cv:
            self._ensure_delivery()
            if len(self._subq) >= SUBSCRIBER_QUEUE:
                self._subq.popleft()
                self._dropped += 1
                now = time.monotonic()
                if now - self._drop_logged >= DROP_LOG_EVERY_S:
                    self._drop_logged = now
                    log.warning("event subscribers are behind: %d change(s) dropped so far (they catch up "
                                "with changes_since)", self._dropped)
            self._subq.append((row, change))
            self._sub_cv.notify()

    def _deliver(self) -> None:
        while True:
            with self._sub_cv:
                while not self._subq:
                    self._sub_cv.wait()
                row, change = self._subq.popleft()
            for token, callback in self._subs:
                if not any(t is token for t, _ in self._subs):      # unsubscribed during this round
                    continue
                try:
                    callback(copy.deepcopy(row), change)
                except BaseException:   # SystemExit too: one subscriber must never end delivery for all
                    log.exception("an event subscriber failed on change %s (%s)", row.get("seq"), change)

    # ------------------------------------------------------------ reads
    def _row(self, r: sqlite3.Row) -> dict:
        d = dict(r)
        if "box" in d:
            d["box"] = json.loads(d["box"]) if d["box"] else None
        if "extra" in d:
            d["extra"] = json.loads(d["extra"]) if d["extra"] else {}
        if "verified" in d:
            d["verified"] = None if d["verified"] is None else bool(d["verified"])
        return d

    def recent(self, limit: int = 50, since: float | None = None, kind: str | None = None) -> list[dict]:
        """The newest events first; kind ("violation" | "system") keeps one kind only."""
        where, args = [], []
        if since is not None:
            where.append("ts>=?")
            args.append(since)
        if kind is not None:
            if kind not in KINDS:
                raise ValueError(f"unknown event kind {kind!r}")
            where.append("kind=?")
            args.append(kind)
        sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY ts DESC LIMIT ?"
        with self._lock:
            rows = self._db.execute(sql, (*args, limit)).fetchall()
        return [self._row(r) for r in rows]

    def get(self, event_id: str) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return self._row(r) if r else None

    def changes_since(self, seq: int, limit: int = 500) -> list[dict]:
        """The events whose last change (add or verdict) came after change number `seq`, in seq order, at most
        `limit` (1..PAGE_ROWS) of them.  A subscriber that missed changes catches up with it."""
        limit = max(1, min(int(limit), PAGE_ROWS))
        with self._lock:
            rows = self._db.execute("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                                    (int(seq), limit)).fetchall()
        return [self._row(r) for r in rows]

    def between(self, t0: float, t1: float, columns: Iterable[str] | None = None,
                page: int = PAGE_ROWS, kind: str | None = None) -> list[dict]:
        """Rows with t0 <= ts < t1, oldest first, of one kind if `kind` is given.  `columns` limits what is
        read and decoded (a report needs 9 of 18); pages continue from the last (ts, id) so the lock is
        released between pages and add() from the camera thread never waits long."""
        cols = tuple(columns) if columns is not None else COLUMNS
        unknown = set(cols) - set(COLUMNS)
        if unknown:
            raise ValueError(f"unknown event columns: {sorted(unknown)}")
        if kind is not None and kind not in KINDS:
            raise ValueError(f"unknown event kind {kind!r}")
        select = ", ".join(dict.fromkeys(("ts", "id", *cols)))   # ts/id are the paging key
        of_kind, kind_args = (" AND kind=?", (kind,)) if kind is not None else ("", ())
        out: list[dict] = []
        last: tuple[float, str] | None = None
        while True:
            with self._lock:
                if last is None:
                    rows = self._db.execute(f"SELECT {select} FROM events WHERE ts>=? AND ts<?{of_kind} "
                                            "ORDER BY ts, id LIMIT ?", (t0, t1, *kind_args, page)).fetchall()
                else:
                    rows = self._db.execute(f"SELECT {select} FROM events WHERE ts>=? AND (ts, id) > (?, ?) "
                                            f"AND ts<?{of_kind} ORDER BY ts, id LIMIT ?",
                                            (last[0], *last, t1, *kind_args, page)).fetchall()
            for r in rows:
                d = self._row(r)
                out.append(d if columns is None else {k: d[k] for k in cols})
            if len(rows) < page:
                return out
            last = (rows[-1]["ts"], rows[-1]["id"])

    def counts(self, t0: float, t1: float) -> dict[str, int]:
        """Alert totals for t0 <= ts < t1 in one aggregate query (the dashboard polls this every
        second).  Violations only: system events are not alerts (system_count).  pending = hard-hat
        alerts not double-checked yet; not_applicable = alerts of rule types that are never checked.
        COALESCE because SUM over zero rows is NULL."""
        with self._lock:
            r = self._db.execute(
                "SELECT COUNT(*), COALESCE(SUM(verified = 1), 0), COALESCE(SUM(verified = 0), 0), "
                "COALESCE(SUM(verified IS NULL AND rule_type = ?), 0), "
                "COALESCE(SUM(verified IS NULL AND IFNULL(rule_type, '') != ?), 0) "
                "FROM events WHERE kind = ? AND ts>=? AND ts<?",
                (CHECKED_TYPE, CHECKED_TYPE, VIOLATION, t0, t1)).fetchone()
        return dict(zip(("total", "confirmed", "false_alarms", "pending", "not_applicable"), map(int, r)))

    def system_count(self, t0: float, t1: float) -> int:
        """System events with t0 <= ts < t1 (/api/state's system_24h)."""
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM events WHERE kind = ? AND ts>=? AND ts<?",
                                        (SYSTEM, t0, t1)).fetchone()[0])

    def offline_since(self) -> dict[str, float]:
        """cam_id -> ts of the camera's open offline event, for every camera that has one: its last
        system_camera_* event is an offline event (docs/INTERFACES.md sections 7 and 10)."""
        with self._lock:
            return {cam: ts for cam, (_, ts) in self._open.items()}

    # ------------------------------------------------------------ retention
    def purge_older_than(self, ts: float) -> int:
        """Delete events with ts < `ts` and their snapshots; returns the number of rows.  An open offline
        event is kept however old it is: it is what says the camera is still down.  Files are removed
        after the lock is released, and only inside snap_dir (the path comes from the database).  Day
        folders are only removed when empty and older than the cutoff's day, so today's folder is never
        pulled from under save_snapshot."""
        with self._lock:
            keep = [i for i, _ in self._open.values()]
            spare = f" AND id NOT IN ({', '.join('?' * len(keep))})" if keep else ""
            try:
                snaps = [r[0] for r in self._db.execute(
                    f"SELECT snapshot FROM events WHERE ts<? AND snapshot IS NOT NULL{spare}", (ts, *keep)).fetchall()]
                n = self._db.execute(f"DELETE FROM events WHERE ts<?{spare}", (ts, *keep)).rowcount
                self._db.commit()
            except BaseException:
                self._db.rollback()     # a lock held too long, a full disk: leave no transaction open
                raise
            if n:
                self.version += 1
        root = self.snap_dir.resolve()
        for s in snaps:
            p = Path(s)
            try:
                if p.resolve().is_relative_to(root):
                    p.unlink(missing_ok=True)
            except OSError as e:
                log.warning("could not delete snapshot %s: %s", p, e)
        cutoff_day = time.strftime("%Y%m%d", time.localtime(ts))
        if not self.snap_dir.is_dir():   # cleared by hand: save_snapshot recreates it on the next alert
            return max(n, 0)
        for d in self.snap_dir.iterdir():
            if d.is_dir() and len(d.name) == 8 and d.name.isdigit() and d.name < cutoff_day:
                try:
                    d.rmdir()   # fails (and is skipped) while anything is still inside
                except OSError:
                    pass
        return max(n, 0)

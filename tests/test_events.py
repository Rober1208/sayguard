"""EventStore aggregates and retention on a temporary database with real snapshot files
(no models): the dashboard's 1 Hz counts must match what a row scan would give, and a
retention pass must delete old rows, their JPEGs and the emptied day folders only."""
from __future__ import annotations

import logging
import sqlite3
import threading
import time

import numpy as np
import pytest

from sayguard import events as events_mod
from sayguard.events import CAMERA_OFFLINE, CAMERA_ONLINE, EventStore
from sayguard.types import Event

DAY = 86400.0


def at(day: int, h: int, m: int = 0) -> float:
    """Local wall-clock time on 2026-10-<day>, so day folders do not depend on the timezone."""
    return time.mktime((2026, 10, day, h, m, 0, 0, 0, -1))


def ev(i: int, ts: float, rule_type: str = "no_helmet", verified: bool | None = None) -> Event:
    return Event(id=f"e{i:03d}", ts=ts, cam_id="cam01", cam_name="Gate A", zone="entrance", rule_id="r1",
                 rule_name="rule", rule_type=rule_type, severity="high", message="msg", verified=verified,
                 box=(1, 2, 3, 4), extra={"detail": "x"})


@pytest.fixture()
def store(tmp_path) -> EventStore:
    return EventStore(tmp_path / "db" / "events.db", tmp_path / "snaps")


def add_with_snapshot(store: EventStore, e: Event) -> None:
    e.snapshot = store.save_snapshot(e, np.zeros((8, 8, 3), np.uint8))
    store.add(e)


def test_counts_empty_window_is_all_zero(store):
    assert store.counts(0, time.time()) == {"total": 0, "confirmed": 0, "false_alarms": 0,
                                            "pending": 0, "not_applicable": 0}


def test_counts_split_by_vlm_state(store):
    t = at(18, 12)
    rows = [("no_helmet", True), ("no_helmet", True), ("no_helmet", False), ("no_helmet", None),
            ("object_near_person", None), ("person_present", None), ("person_count_over", None)]
    for i, (rt, v) in enumerate(rows):
        store.add(ev(i, t + i, rt, v))
    store.add(ev(50, t - 2 * DAY))                                 # outside the window
    c = store.counts(t - DAY, t + 60)
    assert c == {"total": 7, "confirmed": 2, "false_alarms": 1, "pending": 1, "not_applicable": 3}
    assert all(type(v) is int for v in c.values())
    assert c["total"] == c["confirmed"] + c["false_alarms"] + c["pending"] + c["not_applicable"]
    store.set_verified("e003", False, "VLM: helmet visible")
    assert store.counts(t - DAY, t + 60)["pending"] == 0
    assert store.counts(t, t + 1)["total"] == 1                     # t1 is exclusive


def test_between_pages_and_columns(store):
    t = at(18, 8)
    for i in range(23):
        store.add(ev(i, t + (i // 2)))                              # pairs share a timestamp
    full = store.between(t, t + 100, page=5)
    assert [e["id"] for e in full] == [f"e{i:03d}" for i in range(23)]
    assert full[0]["box"] == [1, 2, 3, 4] and full[0]["extra"] == {"detail": "x"} and full[0]["verified"] is None
    slim = store.between(t, t + 100, ("id", "verified", "rule_type"), page=4)
    assert len(slim) == 23 and set(slim[0]) == {"id", "verified", "rule_type"}
    with pytest.raises(ValueError):
        store.between(t, t + 1, ("id; DROP TABLE events",))


def test_save_snapshot_recreates_a_deleted_snapshots_folder(store, tmp_path):
    store.snap_dir.rmdir()
    e = ev(1, at(18, 9))
    add_with_snapshot(store, e)
    assert (tmp_path / "snaps" / "20261018" / "e001.jpg").is_file()


def test_purge_deletes_old_rows_files_and_empty_day_folders(store, tmp_path):
    old = [ev(1, at(10, 9)), ev(2, at(10, 17)), ev(3, at(12, 8))]
    keep = [ev(4, at(17, 23)), ev(5, at(18, 7))]
    for e in old + keep:
        add_with_snapshot(store, e)
    unrelated = tmp_path / "snaps" / "20261011"                     # an old folder with a stray file
    unrelated.mkdir()
    (unrelated / "notes.txt").write_text("keep me")
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"x")
    rogue = ev(6, at(11, 9))
    rogue.snapshot = str(outside)                                   # a path outside the snapshots folder
    store.add(rogue)
    v0 = store.version

    assert store.purge_older_than(at(16, 0)) == 4
    assert store.version == v0 + 1
    assert sorted(e["id"] for e in store.between(0, at(19, 0))) == ["e004", "e005"]
    for e in old:
        assert not (tmp_path / "snaps" / time.strftime("%Y%m%d", time.localtime(e.ts)) / f"{e.id}.jpg").exists()
    days = sorted(p.name for p in (tmp_path / "snaps").iterdir())
    assert days == ["20261011", "20261017", "20261018"]             # emptied 10th/12th removed, stray kept
    assert outside.exists()
    for e in keep:
        assert (tmp_path / "snaps" / time.strftime("%Y%m%d", time.localtime(e.ts)) / f"{e.id}.jpg").is_file()

    assert store.purge_older_than(at(16, 0)) == 0                   # idempotent
    assert store.version == v0 + 1


def test_purge_keeps_the_cutoff_day_folder(store, tmp_path):
    e = ev(1, at(18, 6))
    add_with_snapshot(store, e)
    assert store.purge_older_than(at(18, 12)) == 1
    assert (tmp_path / "snaps" / "20261018").is_dir()               # may still receive today's snapshots


def test_snapshot_is_written_under_a_non_ascii_folder(tmp_path):
    # cv2.imwrite cannot open such a path on Windows and only returned False; the event then
    # pointed at a file that did not exist
    import cv2
    s = EventStore(tmp_path / "db" / "events.db", tmp_path / "工安快照")
    p = s.save_snapshot(ev(1, at(20, 9)), np.full((48, 64, 3), 127, np.uint8))
    img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and img.shape == (48, 64, 3)


# ------------------------------------------------------------------ B7 (#34): kind, change numbers, subscribe
# docs/INTERFACES.md section 10.

def sys_ev(i: int, ts: float, rule_id: str = CAMERA_OFFLINE, cam: str = "cam01", verified: bool | None = None,
           extra: dict | None = None) -> Event:
    online = rule_id == CAMERA_ONLINE
    return Event(id=f"s{i:03d}", ts=ts, cam_id=cam, cam_name="Gate A", zone="entrance", rule_id=rule_id,
                 rule_name="攝影機連線恢復" if online else "攝影機斷線警報",
                 rule_type="camera_online" if online else "camera_offline", severity="low" if online else "high",
                 message="msg", verified=verified, extra=extra or {})


def wait_for(cond, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def test_counts_and_alerts_count_violations_only(store):
    """Acceptance 2: 3 violations and 2 system events give a total of 3, and confirmed leaves the system
    events out, even when a caller marks them verified (the PR #5 draft did)."""
    t = at(18, 12)
    for i, v in enumerate([True, False, None]):
        store.add(ev(i, t + i, "no_helmet", v))
    assert store.add(sys_ev(1, t + 10, CAMERA_OFFLINE, verified=True))
    assert store.add(sys_ev(2, t + 40, CAMERA_ONLINE, verified=True))
    assert store.counts(t - DAY, t + 60) == {"total": 3, "confirmed": 1, "false_alarms": 1, "pending": 1,
                                             "not_applicable": 0}
    assert store.system_count(t - DAY, t + 60) == 2
    rows = store.recent(50)
    assert {r["id"]: r["kind"] for r in rows} == {"e000": "violation", "e001": "violation", "e002": "violation",
                                                  "s001": "system", "s002": "system"}
    system = store.recent(50, kind="system")
    assert [r["id"] for r in system] == ["s002", "s001"]
    assert all(r["verified"] is None and r["snapshot"] is None for r in system)
    assert [r["id"] for r in store.recent(50, kind="violation")] == ["e002", "e001", "e000"]
    store.set_verified("s001", True, "x")                         # a system event never takes a verdict
    assert store.get("s001")["verified"] is None and store.counts(t - DAY, t + 60)["confirmed"] == 1
    assert [r["id"] for r in store.between(t - DAY, t + 60, ("id",), kind="system")] == ["s001", "s002"]
    with pytest.raises(ValueError):
        store.recent(5, kind="alerts")


def test_a_database_from_before_b7_is_upgraded(tmp_path):
    """kind and seq are new columns.  The PR #5 draft's camera events (rule_id system_..., verified 1) become
    system events with verified cleared, existing rows are numbered in time order, and opening the upgraded
    database again changes nothing."""
    db = tmp_path / "events.db"
    con = sqlite3.connect(db)
    con.executescript("""
CREATE TABLE events (
  id TEXT PRIMARY KEY, ts REAL, cam_id TEXT, cam_name TEXT, zone TEXT,
  rule_id TEXT, rule_name TEXT, rule_type TEXT, severity TEXT, message TEXT,
  track_id INTEGER, box TEXT, snapshot TEXT, verified INTEGER, verify_note TEXT, extra TEXT
);
CREATE INDEX idx_events_ts ON events(ts);""")
    old = [("v1", 100.0, "cam01", "r1"), ("s1", 200.0, "cam01", CAMERA_OFFLINE), ("s2", 300.0, "cam01", CAMERA_ONLINE),
           ("s3", 400.0, "cam02", CAMERA_OFFLINE)]
    con.executemany("INSERT INTO events (id, ts, cam_id, cam_name, zone, rule_id, rule_name, rule_type, severity, "
                    "message, verified, extra) VALUES (?, ?, ?, 'n', 'z', ?, 'r', 't', 'high', 'm', 1, '{}')", old)
    con.commit()
    con.close()

    s = EventStore(db, tmp_path / "snaps")
    assert {r["id"]: (r["kind"], r["verified"], r["seq"]) for r in s.recent(10)} == {
        "v1": ("violation", True, 1), "s1": ("system", None, 2), "s2": ("system", None, 3), "s3": ("system", None, 4)}
    assert s.counts(0, 1000)["total"] == 1 and s.counts(0, 1000)["confirmed"] == 1
    assert s.offline_since() == {"cam02": 400.0}                   # cam01's last camera event is its online one
    s.add(ev(5, 500.0))
    again = EventStore(db, tmp_path / "snaps")
    assert again.get("s1")["seq"] == 2 and again.get("e005")["seq"] == 5
    again.add(ev(6, 600.0))
    assert again.get("e006")["seq"] == 6


def test_every_add_and_verdict_takes_the_next_change_number(store):
    t = at(18, 12)
    store.add(ev(1, t))
    store.add(ev(2, t + 1))
    store.set_verified("e001", True, "ok")
    assert [(r["id"], r["seq"]) for r in store.changes_since(0)] == [("e002", 2), ("e001", 3)]
    assert [r["id"] for r in store.changes_since(2)] == ["e001"] and store.changes_since(3) == []
    store.set_verified("gone", True, "x")                         # an event purged meanwhile uses no number
    store.add(ev(3, t + 2))
    assert store.get("e003")["seq"] == 4
    assert [r["seq"] for r in store.changes_since(0, limit=2)] == [2, 3]


def test_change_numbers_never_go_back_after_a_purge(store):
    t = at(18, 12)
    store.add(ev(1, t))
    store.add(ev(2, t + 1))
    assert store.purge_older_than(t + 10) == 2
    store.add(ev(3, t + 20))
    assert store.get("e003")["seq"] == 3                           # not 1: a subscriber's last seq stays valid


def test_camera_events_pair_through_the_table(tmp_path):
    db, snaps = tmp_path / "e.db", tmp_path / "snaps"
    s = EventStore(db, snaps)
    assert not s.add(sys_ev(1, 100.0, CAMERA_ONLINE))              # no offline event to close
    assert s.add(sys_ev(2, 100.0, CAMERA_OFFLINE, extra={"reason": "lost"}))
    assert not s.add(sys_ev(3, 110.0, CAMERA_OFFLINE))             # the outage is still open
    assert s.offline_since() == {"cam01": 100.0}
    assert EventStore(db, snaps).offline_since() == {"cam01": 100.0}   # a restart reads it from the table
    assert s.add(sys_ev(4, 142.0, CAMERA_ONLINE))
    assert s.get("s004")["extra"] == {"offline_s": 42.0}
    assert s.offline_since() == {} and EventStore(db, snaps).offline_since() == {}
    assert [r["id"] for r in s.recent(10)] == ["s004", "s002"]


def test_purge_keeps_an_open_offline_event(store):
    store.add(sys_ev(1, 100.0, CAMERA_OFFLINE))
    store.add(sys_ev(2, 100.0, CAMERA_OFFLINE, cam="cam02"))
    store.add(sys_ev(3, 150.0, CAMERA_ONLINE, cam="cam02"))
    store.add(ev(4, 120.0))
    assert store.purge_older_than(1000.0) == 3
    assert [r["id"] for r in store.recent(10)] == ["s001"]         # it still says cam01 is down
    assert store.offline_since() == {"cam01": 100.0}


def test_a_failed_purge_leaves_no_transaction_open(store):
    """Review round 1: a purge whose DELETE fails (a lock held too long, a full disk) left Python's implicit
    transaction open, and every add() after it failed ('cannot start a transaction within a transaction')
    until a purge succeeded, an hour later."""
    t = at(18, 12)
    store.add(ev(1, t))
    store._db.execute("CREATE TEMP TRIGGER no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.DatabaseError):
        store.purge_older_than(t + 10)
    assert not store._db.in_transaction
    store._db.execute("DROP TRIGGER no_delete")
    store.add(ev(2, t + 1))
    store.set_verified("e002", True, "ok")
    assert [(r["id"], r["seq"]) for r in store.recent(10)] == [("e002", 3), ("e001", 1)]


def test_a_write_after_a_transaction_left_open_still_lands(store, caplog):
    t = at(18, 12)
    store._db.execute("DELETE FROM events WHERE 0")      # opens Python's implicit transaction and leaves it
    assert store._db.in_transaction
    with caplog.at_level(logging.WARNING, logger="sayguard.events"):
        store.add(ev(1, t))
    assert store.get("e001")["seq"] == 1 and any("left open" in r.getMessage() for r in caplog.records)


def test_shared_returns_one_store_per_database_file(tmp_path):
    a = EventStore.shared(tmp_path / "db" / "events.db", tmp_path / "snaps")
    b = EventStore.shared(tmp_path / "db" / ".." / "db" / "events.db", tmp_path / "snaps")
    c = EventStore.shared(tmp_path / "other.db", tmp_path / "snaps")
    assert a is b and a is not c


def test_subscribers_get_every_change_in_seq_order(store):
    """Acceptance 3: the callback gets new events (and verdicts), as /api/events shows them."""
    got = []
    unsubscribe = store.subscribe(lambda e, change: got.append((e["id"], change, e["seq"], e["kind"], e["verified"])))
    t = at(18, 12)
    store.add(ev(1, t))
    store.add(sys_ev(2, t + 1))
    store.set_verified("e001", False, "helmet visible")
    assert wait_for(lambda: len(got) == 3)
    assert got == [("e001", "added", 1, "violation", None), ("s002", "added", 2, "system", None),
                   ("e001", "verified", 3, "violation", False)]
    unsubscribe()
    store.add(ev(3, t + 2))
    time.sleep(0.3)
    assert len(got) == 3                                           # no call after unsubscribe()


def test_a_slow_subscriber_does_not_slow_add(store):
    """Acceptance 3, timed: the subscriber takes 0.5 s per change, so 10 adds that waited for it would take
    5 s; they take a fraction of that, and the subscriber still gets all 10, in order."""
    got = []

    def slow(e, change):
        time.sleep(0.5)
        got.append(e["id"])

    store.subscribe(slow)
    t = at(18, 12)
    t0 = time.perf_counter()
    for i in range(10):
        store.add(ev(i, t + i))
    took = time.perf_counter() - t0
    assert took < 1.0, f"10 adds took {took:.2f} s with a slow subscriber"
    assert wait_for(lambda: len(got) == 10, timeout=20)
    assert got == [f"e{i:03d}" for i in range(10)]


def test_a_stuck_subscriber_does_not_block_add_or_set_verified(store):
    release, entered = threading.Event(), threading.Event()

    def stuck(e, change):
        entered.set()
        release.wait(30)

    store.subscribe(stuck)
    done = threading.Event()

    def writer():
        t = at(18, 12)
        for i in range(5):
            store.add(ev(i, t + i))
        store.set_verified("e000", True, "ok")
        done.set()

    threading.Thread(target=writer, daemon=True).start()
    try:
        assert done.wait(10) and entered.is_set()                 # every write returned while it was stuck
    finally:
        release.set()


def test_a_failing_subscriber_is_logged_and_stays_subscribed(store, caplog):
    calls = []

    def boom(e, change):
        calls.append(e["id"])
        raise RuntimeError("receiver down")

    store.subscribe(boom)
    t = at(18, 12)
    with caplog.at_level(logging.ERROR, logger="sayguard.events"):
        store.add(ev(1, t))
        store.add(ev(2, t + 1))
        assert wait_for(lambda: sum("subscriber failed" in r.getMessage() for r in caplog.records) == 2)
    assert calls == ["e001", "e002"]


def test_a_subscriber_that_exits_does_not_end_delivery(store, caplog):
    """Review round 2: only Exception was caught, so a callback raising SystemExit ended the delivery thread for
    good and every subscriber went silent."""
    got = []

    def bye(e, change):
        if e["id"] == "e001":
            raise SystemExit("subscriber quits")

    store.subscribe(bye)
    store.subscribe(lambda e, change: got.append(e["id"]))
    t = at(18, 12)
    with caplog.at_level(logging.ERROR, logger="sayguard.events"):
        store.add(ev(1, t))
        store.add(ev(2, t + 1))
        assert wait_for(lambda: got == ["e001", "e002"])
    assert store._sub_thread.is_alive()


def test_shared_says_when_a_second_snapshots_folder_is_not_used(tmp_path, caplog):
    a = EventStore.shared(tmp_path / "w.db", tmp_path / "snaps")
    with caplog.at_level(logging.WARNING, logger="sayguard.events"):
        b = EventStore.shared(tmp_path / "w.db", tmp_path / "other")
    assert a is b and b.snap_dir == tmp_path / "snaps"
    assert any("first snapshots folder" in r.getMessage() for r in caplog.records)


def test_a_full_queue_drops_the_oldest_change_and_the_gap_shows_in_seq(store, monkeypatch, caplog):
    monkeypatch.setattr(events_mod, "SUBSCRIBER_QUEUE", 3)
    release, entered, got = threading.Event(), threading.Event(), []

    def sub(e, change):
        entered.set()
        release.wait(10)
        got.append(e["seq"])

    store.subscribe(sub)
    t = at(18, 12)
    with caplog.at_level(logging.WARNING, logger="sayguard.events"):
        store.add(ev(0, t))
        assert entered.wait(5)                                     # change 1 is being delivered
        for i in range(1, 8):
            store.add(ev(i, t + i))                                # changes 2..8: only the newest 3 stay queued
        release.set()
        assert wait_for(lambda: len(got) == 4)
    assert got == [1, 6, 7, 8]
    assert any("dropped" in r.getMessage() for r in caplog.records)
    assert [r["seq"] for r in store.changes_since(1)][:4] == [2, 3, 4, 5]    # what the subscriber catches up on


def test_api_events_returns_kind_on_every_row(tmp_path, monkeypatch):
    """Acceptance 2, over HTTP, on a real Pipeline's store: every row has kind, and ?kind= keeps one kind."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    yaml = pytest.importorskip("yaml")
    from fastapi.testclient import TestClient

    from sayguard import pipeline
    from sayguard.config import load_config
    from sayguard.server import create_app

    class Detector:
        name = "fake"

        def infer(self, frames):
            return [[] for _ in frames]

        def status(self):
            return {"ok": True, "error": None, "retry_in_s": None}

        def close(self):
            pass

    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: Detector())
    monkeypatch.setattr(pipeline.LLMClient, "available", lambda self: False)
    cfg = {"site_name": "T", "detector": {"backend": "fake"}, "llm": {"base_url": "http://127.0.0.1:9", "model": "m"},
           "verifier": {"enabled": False}, "open_vocab": {"enabled": False}, "streams": {"fps": 10},
           "server": {"allowed_hosts": ["testserver", "127.0.0.1"]}, "zones": {}, "cameras": [],
           "rules_file": "@work/s/rules.json", "events_db": "@work/s/events.db", "snapshots_dir": "@work/s/snaps"}
    path = tmp_path / "t.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    p = pipeline.make_pipeline(load_config(path))
    try:
        t = time.time()
        for i in range(3):
            p.store.add(ev(i, t - 60 + i, "no_helmet", True))
        p.store.add(sys_ev(1, t - 30, CAMERA_OFFLINE, extra={"reason": "lost"}))
        p.store.add(sys_ev(2, t - 10, CAMERA_ONLINE))
        client = TestClient(create_app(p), base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
        rows = client.get("/api/events").json()
        assert len(rows) == 5 and all(r.get("kind") in ("violation", "system") for r in rows)
        assert [r["id"] for r in client.get("/api/events?kind=system").json()] == ["s002", "s001"]
        assert {r["kind"] for r in client.get("/api/events?kind=violation").json()} == {"violation"}
        assert client.get("/api/events?kind=alerts").status_code == 422
        st = client.get("/api/state").json()
        assert st["alerts_24h"]["total"] == 3 and st["alerts_24h"]["confirmed"] == 3 and st["system_24h"] == 2
        # review round 1: a rule id starting with system_ would turn its alerts into system events
        bad = client.post("/api/rules", json={"rule": {"id": "system_gate", "name": "Gate", "type": "person_present",
                                                       "cameras": ["*"]}})
        assert bad.status_code == 422 and "reserved" in bad.json()["detail"]
        assert all(r.id != "system_gate" for r in p.engine.list())
    finally:
        p.stop()

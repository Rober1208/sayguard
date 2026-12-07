"""B7 (#34): camera outages become system events only once they last streams.offline_after_s.

The real VideoSource reader runs synchronously on fake captures under a fake clock: each read is one
frame (0.1 s), each open and each back-off wait moves the clock, and the real OfflineWatch looks at the
camera after every 0.1 s step (its thread looks every 0.5 s: watch_for(every=5) runs a test at that pace, which
matters for gaps just over offline_after_s).  So a 15 s outage takes milliseconds, and the
outcome does not depend on how busy the machine is.  The events go to a real EventStore on a
temporary database.  Addresses are from the documentation range (RFC 5737).
"""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
yaml = pytest.importorskip("yaml")

from sayguard import pipeline, sources  # noqa: E402
from sayguard.events import CAMERA_OFFLINE, CAMERA_ONLINE, EventStore  # noqa: E402
from sayguard.rules import CameraInfo  # noqa: E402
from sayguard.sources import OfflineWatch, VideoSource  # noqa: E402

URL = "rtsp://192.0.2.10:554/live"
WALL0 = 1_794_000_000.0         # wall time at fake time 0
STEP = 0.1                      # one frame at 10 fps


class Clock:
    """Fake monotonic time; advance() moves it in frame-sized steps and runs the watch after each."""

    def __init__(self):
        self.t = 0.0
        self.on_step = []

    def __call__(self) -> float:
        return self.t

    def wall(self) -> float:
        return WALL0 + self.t

    def advance(self, seconds: float) -> None:
        end = round(self.t + seconds, 6)            # like each step: no float drift in the frame times
        while self.t < end - 1e-9:
            self.t = min(end, round(self.t + STEP, 6))
            for f in self.on_step:
                f()


class World:
    """When the camera delivers: `down` is a list of (start, end) fake-time spans without a picture."""

    def __init__(self, clock: Clock, down=(), end: float = 60.0):
        self.clock, self.down, self.end = clock, list(down), end
        self.src: VideoSource | None = None

    def up(self) -> bool:
        return not any(a <= self.clock.t < b for a, b in self.down)

    def over(self) -> bool:
        if self.clock.t >= self.end:
            self.src.stop()
            return True
        return False


class LiveCap:
    """A network stream: opening takes 0.2 s and works while the camera is up; each read is one frame,
    and the stream breaks when the camera goes down."""

    def __init__(self, world: World):
        self.world = world
        world.clock.advance(0.2)
        self.opened = world.up()

    def isOpened(self):
        return self.opened

    def read(self):
        if self.world.over():
            return False, None
        self.world.clock.advance(STEP)
        if not self.world.up():
            return False, None
        return True, np.zeros((2, 2, 3), np.uint8)

    def get(self, prop):
        return 10.0

    def set(self, prop, value):
        return False

    def release(self):
        pass


class FileCap(LiveCap):
    """A demo video of `frames` frames.  At its end a read fails; rewinding works when `rewinds`, otherwise
    the reader reopens the file (0.2 s here)."""

    def __init__(self, world: World, frames: int, rewinds: bool):
        super().__init__(world)
        self.frames, self.rewinds, self.pos = frames, rewinds, 0

    def read(self):
        if self.world.over():
            return False, None
        self.world.clock.advance(STEP)
        if self.pos >= self.frames:
            return False, None
        self.pos += 1
        return True, np.zeros((2, 2, 3), np.uint8)

    def set(self, prop, value):
        if self.rewinds:
            self.pos = 0
        return self.rewinds


def camera(world: World, clock: Clock, source: str = URL, make_cap=None) -> VideoSource:
    src = VideoSource("cam01", source, clock=clock)
    src._open = make_cap or (lambda: LiveCap(world))
    src._wait = lambda seconds: None if world.over() else clock.advance(seconds)   # back-off on the fake clock
    world.src = src
    return src


def watch_for(store: EventStore, src, clock: Clock, after_s: float = 10.0, every: int = 1, phase: int = 0) -> OfflineWatch:
    """The watch looks after every 0.1 s step, or with every=5 after every fifth one (the thread's real pace,
    WATCH_EVERY_S), on the steps whose number is `phase` modulo 5."""
    states = {"cam01": SimpleNamespace(info=CameraInfo("cam01", "Gate A", "gate"), source=src)}
    w = OfflineWatch(store, states, after_s, clock=clock, wall=clock.wall)
    if every == 1:
        clock.on_step.append(w.check)
    else:
        steps = {"n": 0}

        def look():
            steps["n"] += 1
            if steps["n"] % every == phase:
                w.check()
        clock.on_step.append(look)
    return w


def system_events(store: EventStore) -> list[dict]:
    return sorted(store.recent(500, kind="system"), key=lambda e: e["seq"])


@pytest.fixture()
def store(tmp_path) -> EventStore:
    return EventStore(tmp_path / "events.db", tmp_path / "snaps")


@pytest.fixture()
def no_pacing(monkeypatch):
    """A video file is played at its own frame rate with time.sleep; on the fake clock that wait is not needed."""
    monkeypatch.setattr(sources, "time", SimpleNamespace(perf_counter=time.perf_counter, sleep=lambda s: None,
                                                         time=time.time, monotonic=time.monotonic))


# ------------------------------------------------------------------ acceptance 1
def test_a_3_s_outage_records_nothing(store):
    clock = Clock()
    world = World(clock, down=[(20.0, 23.0)])
    src = camera(world, clock)
    watch_for(store, src, clock)
    src._run()
    assert clock.t >= 60.0                              # it ran the whole script, outage included
    assert src.last_frame_at > 50.0                     # and was delivering again after the outage
    assert system_events(store) == []
    assert store.counts(0, 2 * WALL0)["total"] == 0


def test_a_15_s_outage_records_one_offline_and_one_online(store):
    clock = Clock()
    world = World(clock, down=[(20.0, 35.0)])
    src = camera(world, clock)
    watch_for(store, src, clock)
    src._run()
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE, CAMERA_ONLINE]
    off, on = evs
    assert off["kind"] == on["kind"] == "system" and off["verified"] is None and on["verified"] is None
    assert off["extra"] == {"reason": "lost"} and off["severity"] == "high" and on["severity"] == "low"
    # dated when recorded, 10 s after the last frame (20 s), never back-dated: the dashboard's alarm reads new
    # events by ts with 10 s of slack (web/alarm.js INSERT_SLACK_MS), so a back-dated one could be missed
    assert abs(off["ts"] - (WALL0 + 30.0)) <= 0.2
    # back at 35 s; after 10 s of retries every second the reader backs off 1, 2, 4 s: reconnected at about 38.6 s,
    # recorded back once it has delivered for RECOVER_AFTER_S (3 s)
    assert WALL0 + 38.0 <= on["ts"] <= WALL0 + 43.0
    assert on["extra"]["offline_s"] == pytest.approx(on["ts"] - off["ts"], abs=0.1)     # since the offline event
    assert 8.0 <= on["extra"]["offline_s"] <= 13.0
    assert (off["cam_id"], off["cam_name"], off["zone"]) == ("cam01", "Gate A", "gate")
    assert store.counts(0, 2 * WALL0)["total"] == 0     # not an alert
    assert store.offline_since() == {}                  # closed by the online event


def test_an_8_s_outage_reconnects_in_time_and_records_nothing(store):
    """The reader tries every second for the first 10 s of an outage, so a camera back after 8 s is read again
    about a second later, before the 10 s are up.  Before: with the 1, 2, 4, 8 s back-off from the start it
    was reconnected only after 15 s, and recorded offline (as a 3 s stop of a fake camera was in a real run)."""
    clock = Clock()
    world = World(clock, down=[(20.0, 28.0)])
    src = camera(world, clock)
    watch_for(store, src, clock)
    src._run()
    assert src.last_frame_at > 50.0
    assert system_events(store) == []


def test_the_reader_backs_off_once_an_outage_has_lasted_10_s(store):
    """Every second for the first 10 s without a frame, then 1, 2, 4, 8, 10, 10 ... s, so a camera that stays
    away is not hammered (an open can hold OpenCV's FFmpeg lock for the 5 s open timeout)."""
    clock = Clock()
    world = World(clock, down=[(0.0, 1000.0)], end=90.0)
    src = camera(world, clock)
    waits: list[float] = []

    def wait(seconds):
        waits.append(seconds)
        if not world.over():
            clock.advance(seconds)
    src._wait = wait
    src._run()
    assert waits[:9] == [1.0] * 9                       # opens at 0.2, 1.4, ... 9.8 s: still within 10 s
    assert waits[9:13] == [1.0, 2.0, 4.0, 8.0] and set(waits[13:]) == {10.0} and len(waits) > 14


def test_the_offline_event_waits_the_full_offline_after_s(store):
    """Recorded on the first look once 10 s have passed, not before (looked at every 0.1 s)."""
    clock = Clock()
    world = World(clock, down=[(20.0, 60.0)], end=60.0)
    src = camera(world, clock)
    seen: list[float] = []
    w = watch_for(store, src, clock)

    def note_first_offline():
        if not seen and store.offline_since():
            seen.append(clock.t)
    clock.on_step.append(note_first_offline)
    src._run()
    assert len(seen) == 1 and 29.9 <= seen[0] <= 30.2   # last frame at 20.0 -> offline at 30.0
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    assert w.check() == []                              # still down: never a second offline


@pytest.mark.parametrize("rewinds", [True, False], ids=["rewind", "reopen"])
def test_a_demo_video_that_ends_and_starts_over_is_not_offline(store, no_pacing, rewinds):
    """A 5 s video played for 60 s ends and starts over 11 times; the second case is a file whose position
    cannot be set, so it is reopened each time (0.2 s on the fake clock)."""
    clock = Clock()
    world = World(clock, end=60.0)
    src = camera(world, clock, source="demo/gate.mp4", make_cap=lambda: FileCap(world, frames=50, rewinds=rewinds))
    assert src.kind == "file"
    watch_for(store, src, clock)
    src._run()
    assert clock.t >= 60.0 and src.last_frame_at > 59.0
    assert system_events(store) == []
    assert src.reason is None


class GappyFile(FileCap):
    """A video file that gives no frame and cannot be opened while the world is "down" (a USB disk pulled)."""

    def __init__(self, world: World):
        super().__init__(world, frames=10_000, rewinds=True)    # opens only while up (LiveCap)

    def read(self):
        ok, frame = super().read()
        return (ok, frame) if self.world.up() else (False, None)


def test_a_demo_video_with_a_long_gap_is_offline_like_a_camera(store, no_pacing):
    """The other side of the same rule: a file that gives no frame for 15 s is an outage."""
    clock = Clock()
    world = World(clock, down=[(20.0, 35.0)])
    src = camera(world, clock, source="demo/gate.mp4", make_cap=lambda: GappyFile(world))
    watch_for(store, src, clock)
    src._run()
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE, CAMERA_ONLINE]


# ------------------------------------------------------------------ other paths
def test_a_camera_that_never_connects_is_offline_after_10_s_with_its_reason(store):
    clock = Clock()
    world = World(clock, down=[(0.0, 100.0)], end=30.0)
    src = camera(world, clock)
    watch_for(store, src, clock)
    assert src.reason == "connecting"
    src._run()
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE]
    assert evs[0]["extra"] == {"reason": "cannot_open"}
    assert src.first_open_at == pytest.approx(0.2)      # its first open (0.2 s here) returned, failing
    assert abs(evs[0]["ts"] - (WALL0 + 10.2)) <= 0.21  # recorded 10 s after that
    assert store.offline_since() == {"cam01": evs[0]["ts"]}


def test_a_hung_reader_still_turns_offline(store):
    """A reader stuck inside an open or a read reports nothing; the watch reads the frame times instead."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=5.0, reason=None)     # last frame at 5 s, then silence
    w = watch_for(store, src, clock)
    clock.advance(14.9)
    assert system_events(store) == []
    clock.advance(0.2)
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE] and evs[0]["extra"] == {"reason": "lost"}
    assert w.check() == []


def test_a_source_not_started_or_without_frame_times_is_not_watched(store):
    clock = Clock()
    for src in (SimpleNamespace(started_at=None, last_frame_at=None, reason="connecting"), SimpleNamespace()):
        w = watch_for(store, src, clock)
        clock.advance(30.0)
        assert w.check() == [] and system_events(store) == []
        clock.on_step.clear()


def test_a_reader_without_frame_times_is_named_in_the_log_once(store, caplog):
    """Review round 2: a reader kind without started_at/last_frame_at was skipped without a word."""
    clock = Clock()
    w = watch_for(store, SimpleNamespace(), clock)
    with caplog.at_level(logging.WARNING, logger="sayguard.sources"):
        clock.advance(30.0)
    assert system_events(store) == [] and w.check() == []
    assert sum("keeps no frame times" in r.getMessage() for r in caplog.records) == 1


def write_video(path, frames: int, fps: float = 20.0) -> bool:
    """A small real video file (Motion JPEG in AVI, which every OpenCV build can write); False if it cannot."""
    import cv2
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (64, 48))
    if not out.isOpened():
        return False
    for i in range(frames):
        img = np.full((48, 64, 3), (i * 25) % 255, np.uint8)
        out.write(img)
    out.release()
    return path.is_file() and path.stat().st_size > 0


def test_real_video_files_that_loop_are_never_offline(store, tmp_path):
    """No fake capture: OpenCV decodes real files.  A 0.5 s file played by a VideoSource and two 0.5 s files
    played frame-locked by a SyncedFileGroup (warehouse mode) loop for 3 s, about 6 times each, under a real
    OfflineWatch with offline_after_s = 2 s: nothing is recorded, and frames keep coming."""
    a, b, c = tmp_path / "a.avi", tmp_path / "b.avi", tmp_path / "c.avi"
    if not all(write_video(p, 10) for p in (a, b, c)):
        pytest.skip("this OpenCV build cannot write MJPG/AVI")
    from sayguard.sources import SyncedFileGroup
    single = VideoSource("cam01", str(a))
    group = SyncedFileGroup({"cam02": str(b), "cam03": str(c)}, fps=20.0)
    states = {"cam01": SimpleNamespace(info=CameraInfo("cam01", "A", "gate"), source=single),
              **{cam: SimpleNamespace(info=CameraInfo(cam, cam, "gate"), source=v) for cam, v in group.views.items()}}
    w = OfflineWatch(store, states, 2.0, every_s=0.05)
    single.start()
    group.start()
    w.start()
    gaps: dict[str, float] = {cam: 0.0 for cam in states}
    seen: dict[str, float] = {}
    try:
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            for cam, st in states.items():
                last = st.source.last_frame_at
                if last is not None:
                    if cam in seen:
                        gaps[cam] = max(gaps[cam], time.monotonic() - last)
                    seen[cam] = last
            time.sleep(0.01)
    finally:
        w.stop()
        single.stop()
        group.stop()
    assert set(seen) == set(states)                     # every camera delivered
    assert max(gaps.values()) < 1.0, gaps               # never a second without a frame, rewinds included
    # (the threshold is 2 s and the gap 1 s, so a busy test machine has room either way)
    assert system_events(store) == []


def test_a_restart_during_an_outage_neither_repeats_it_nor_loses_the_recovery(tmp_path):
    """The open offline event is read from the events table: a second store on the same file (a restart)
    and a new reader for the camera (a rebuild) see the camera as already offline."""
    db, snaps = tmp_path / "events.db", tmp_path / "snaps"
    first = EventStore(db, snaps)
    clock = Clock()
    world = World(clock, down=[(5.0, 1000.0)], end=20.0)
    src = camera(world, clock)
    watch_for(first, src, clock)
    src._run()
    assert [e["rule_id"] for e in system_events(first)] == [CAMERA_OFFLINE]

    second = EventStore(db, snaps)                      # SayGuard restarted; the camera is still down
    clock2 = Clock()
    world2 = World(clock2, down=[(0.0, 25.0)], end=40.0)
    src2 = camera(world2, clock2)
    watch_for(second, src2, clock2)
    src2._run()
    evs = system_events(second)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE, CAMERA_ONLINE]   # no second offline
    assert evs[1]["extra"]["offline_s"] == pytest.approx(evs[1]["ts"] - evs[0]["ts"], abs=0.1)


def test_two_watches_on_one_store_record_an_outage_once(store):
    """During a rebuild the old pipeline's watch may still be looking while the new one starts."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=1.0, reason="lost")
    a, b = watch_for(store, src, clock), watch_for(store, src, clock)
    clock.advance(12.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    clock.on_step.insert(0, lambda: setattr(src, "last_frame_at", clock.t))   # frames again, from now on
    clock.advance(4.0)                                  # both watches look on every step
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE, CAMERA_ONLINE]
    assert a.check() == [] and b.check() == []


def test_a_camera_that_flaps_stays_one_outage(store):
    """Review round 7: a camera that sends a second of frames every 11 s was recorded offline (high: the alarm
    rings) and back on every cycle, about 100 events in 10 minutes.  It is back only once it has delivered
    steadily for RECOVER_AFTER_S (3 s)."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=0.0, reason="lost")
    watch_for(store, src, clock)
    clock.advance(10.5)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    burst = {"until": 0.0}
    clock.on_step.insert(0, lambda: setattr(src, "last_frame_at", clock.t) if clock.t < burst["until"] else None)
    for _ in range(10):                                 # 10 cycles: frames for 1 s, then 10 s without
        burst["until"] = clock.t + 1.0
        clock.advance(11.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # one outage, no flood
    burst["until"] = clock.t + 1000.0                   # then it delivers steadily
    clock.advance(2.5)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # not yet 3 s
    clock.advance(1.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE, CAMERA_ONLINE]


@pytest.mark.parametrize("cycle", [11.3, 12.0])
def test_a_1_fps_camera_is_recorded_back_and_two_lone_frames_are_not(store, cycle):
    """Review round 8: the 1 s gap allowed while a camera proves it is back is shorter than a slow camera's frame
    interval, so a camera at about 1 fps (frames 1.3 s apart: its reader's native_fps is 1, plus network jitter)
    was never recorded back.  A camera slower than 2.5 fps may leave 2.5 frame periods between frames, and must
    deliver for two frame periods longer than that, so a burst of two frames is still no recovery.  (The bursts
    were 11.3 s apart, which leaves silences of about offline_after_s (float rounding puts some just under or just
    over 10 s), the edge of the fallback added in lead's #84 review; 12.0 s, a silence of 10.7 s, is the same case
    clear of that edge.)"""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=0.0, reason="lost", native_fps=1.0)
    watch_for(store, src, clock)
    clock.advance(10.5)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    frames = {"next": None, "left": 0}

    def frame():
        if frames["left"] and clock.t >= frames["next"] - 1e-9:
            src.last_frame_at, frames["next"], frames["left"] = clock.t, clock.t + 1.3, frames["left"] - 1
    clock.on_step.insert(0, frame)
    for _ in range(5):                                  # two frames 1.3 s apart, then 10 s or more without: 5 cycles
        frames.update(next=clock.t + 0.1, left=2)
        clock.advance(cycle)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # still one outage
    frames.update(next=clock.t + 0.1, left=1000)        # then frames 1.3 s apart for good
    clock.advance(4.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # not yet 4.5 s
    clock.advance(1.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE, CAMERA_ONLINE]


def test_a_camera_that_reports_a_faster_rate_than_it_sends_is_back_within_30_s(store):
    """Lead's review of #84 (11/17): a stream that reports 25 fps but sends a frame every 2 s (a camera in the dark,
    an HTTP MJPEG stream) never passed the gap test, so its outage never ended, and the store refused its later
    outages: no alarm, no webhook.  The fallback: frames newer than the outage, never offline_after_s apart, for
    max(the steady time, 3 x offline_after_s), 30 s here.  After that it can go offline again."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=0.0, reason="lost", native_fps=25.0)
    watch_for(store, src, clock)
    clock.advance(10.5)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    back = clock.t
    frames = {"next": back + 0.1, "on": True}

    def frame():
        if frames["on"] and clock.t >= frames["next"] - 1e-9:
            src.last_frame_at, frames["next"] = clock.t, clock.t + 2.0
    clock.on_step.insert(0, frame)
    clock.advance(29.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # the gap test never passes
    clock.advance(2.0)
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE, CAMERA_ONLINE]
    assert WALL0 + back + 30.0 <= evs[1]["ts"] <= WALL0 + back + 30.5           # 30 s after its first frame back
    frames["on"] = False                                # then it goes down again: recorded, so the alarm rings
    clock.advance(10.5)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE, CAMERA_ONLINE, CAMERA_OFFLINE]


@pytest.mark.parametrize("cycle", [11.0, 11.1])
@pytest.mark.parametrize("phase", range(5))
def test_a_flapping_camera_stays_one_outage_at_the_watch_s_real_pace(store, cycle, phase):
    """Review round 11: the watch's thread looks every 0.5 s, not after every 0.1 s step as most tests here have
    it.  Looking that rarely, the fallback missed most gaps of 10.0-10.5 s (now - last sampled at the wrong
    moment), so a camera that sends a second of frames every 11 s was recorded back after 30 s and then offline
    again, 7 or 8 times each in 10 minutes.  The gap is now also measured between the frames the watch saw."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=0.0, reason="lost")
    watch_for(store, src, clock, every=5, phase=phase)
    clock.advance(10.6)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    burst = {"until": 0.0}
    clock.on_step.insert(0, lambda: setattr(src, "last_frame_at", clock.t) if clock.t < burst["until"] else None)
    for _ in range(12):                                 # 12 cycles: frames for 1 s, then about 10.2 s without
        burst["until"] = clock.t + 1.0
        clock.advance(cycle)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # one outage, no flood


class SlowCap(LiveCap):
    """A stream that reports 25 fps but sends a frame every 2 s (a camera in the dark, an HTTP MJPEG stream)."""

    def read(self):
        if self.world.over():
            return False, None
        self.world.clock.advance(2.0)
        if not self.world.up():
            return False, None
        return True, np.zeros((2, 2, 3), np.uint8)

    def get(self, prop):
        return 25.0


def test_a_real_reader_slower_than_it_reports_is_back_and_can_go_offline_again(store):
    """Lead's review of #84, through the real VideoSource: its native_fps comes from the capture (25), so the gap
    test allows 1 s, and the frames come every 2 s.  Down from 5 s to 20 s: recorded offline, then back by the
    fallback 30 s after its first frame back (its frames are 2 s apart, so one comes exactly then), then offline
    again when it goes down at 75 s.  (Lead's second review: the bound was 30-45 s after 20 s, looser than the
    rule; review round 14: the fake clock's float drift then hid the frame that makes 30 s.)"""
    clock = Clock()
    world = World(clock, down=[(5.0, 20.0), (75.0, 200.0)], end=110.0)
    src = camera(world, clock, make_cap=lambda: SlowCap(world))
    back = []                                           # the time of its first frame after the outage
    clock.on_step.append(lambda: back.append(src.last_frame_at) if not back and (src.last_frame_at or 0) > 20.0 else None)
    watch_for(store, src, clock, every=5)               # at the thread's real pace
    src._run()
    assert src.native_fps == 25.0
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE, CAMERA_ONLINE, CAMERA_OFFLINE]
    assert 20.0 < back[0] <= 25.0                       # it reconnected soon after the camera came back
    on = evs[1]
    # 30 s of frames from the first one back: the frame that makes 30 s, recorded at the watch's next look.  The watch
    # compares last - first >= 30 in floats: 52.4 - 22.4 is exactly 30.0 (the first frame back is at 22.4 s here),
    # but from a first frame at x.3 or x.8 s it comes out 1 ulp short and the next frame (+32 s) would count instead,
    # so a change to the reader's open or back-off timing can fail this bound without breaking the rule (review 15).
    assert WALL0 + back[0] + 30.0 <= on["ts"] <= WALL0 + back[0] + 30.0 + 0.5
    assert evs[2]["ts"] >= WALL0 + 75.0 - 2.0 + 10.0    # 10 s after its last frame, at most 2 s before the stop


@pytest.mark.parametrize("phase", range(5))
def test_the_fallback_needs_30_s_of_frames_not_30_s_since_the_first(store, phase):
    """Review round 12: the fallback counted its 30 s from when the watch first saw a frame, and then only asked
    for a frame newer than offline_after_s.  So a slow camera that sent frames for 25 s and then stopped was
    recorded back at 30 s, from frames 5 s old, and offline again 4 s later: the alarm rang again.  The 30 s are now
    counted between the frames (first to newest), so 25 s of frames is no recovery."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=0.0, reason="lost", native_fps=25.0)
    watch_for(store, src, clock, every=5, phase=phase)
    clock.advance(10.6)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    back = clock.t
    frames = {"next": back + 0.1}

    def frame():                                        # a frame every 2 s for 25 s, then none
        if clock.t < back + 25.0 and clock.t >= frames["next"] - 1e-9:
            src.last_frame_at, frames["next"] = clock.t, clock.t + 2.0
    clock.on_step.insert(0, frame)
    clock.advance(85.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]


def test_the_fallback_records_nothing_from_frames_that_stopped_long_ago(store):
    """Review round 12: the fallback also needs the newest frame to be younger than offline_after_s when it would
    record.  Here the frames reach 30 s just as the watch is held up for 11 s, and they stop: no recovery from
    frames that stopped 11 s before the watch looks."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=0.0, reason="lost", native_fps=25.0)
    w = OfflineWatch(store, {"cam01": SimpleNamespace(info=CameraInfo("cam01", "Gate A", "gate"), source=src)},
                     10.0, clock=clock, wall=clock.wall)
    clock.t = 10.5
    w.check()
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    for k in range(60):                                 # frames every 2 s from 20 s to 48 s; the watch every 0.5 s
        clock.t = 20.0 + 0.5 * k
        src.last_frame_at = 20.0 + 2.0 * int(k / 4)
        w.check()
    assert src.last_frame_at == 48.0 and [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    src.last_frame_at = 50.0                            # the frame that makes 30 s, and then none
    clock.t = 61.0                                      # the watch looks 11.5 s after its last look
    w.check()
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]


def test_a_rebuild_to_a_longer_offline_after_s_counts_the_fallback_from_new_frames(store):
    """Lead's second review of #84 (point 7 of the 11/17 correction): the fallback counts only frames newer than
    the outage, and no test showed why.  The old watch (10 s) recorded the outage; the rebuilt pipeline's watch
    (60 s) took over while the camera's last frame, from 5 s, was still younger than its 60 s.  Counted from that
    old frame, the fallback recorded the camera back at about 186 s (5 s + 3 x 60 s, at the next frame); counted
    from the frames back at 50 s, it is 230 s."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=5.0, reason="lost", native_fps=25.0)
    watch_for(store, src, clock)
    clock.advance(15.5)                                 # the old watch records the outage at 15 s
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    clock.on_step.clear()
    watch_for(store, src, clock, after_s=60.0)          # the rebuilt pipeline's watch
    frames = {"next": 50.0}

    def frame():                                        # a frame every 2 s from 50 s: never steady at 25 fps
        if clock.t >= frames["next"] - 1e-9:
            src.last_frame_at, frames["next"] = clock.t, clock.t + 2.0
    clock.on_step.insert(0, frame)
    clock.advance(225.0 - clock.t)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]     # not back from the old frame
    clock.advance(10.0)
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE, CAMERA_ONLINE]
    assert WALL0 + 50.0 + 180.0 <= evs[1]["ts"] <= WALL0 + 50.0 + 180.0 + 2.0 + 0.1


def test_nothing_is_recorded_once_the_watch_is_stopped(store):
    """Lead (#34): Pipeline.stop() stops the watch before the cameras.  A pass still running when the cameras
    stop, or one after, must not take the stopped cameras for an outage."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=5.0, reason=None)
    w = watch_for(store, src, clock)
    clock.on_step.clear()
    w.stop()                                            # then the cameras stop: no more frames
    clock.advance(30.0)
    assert w.check() == [] and system_events(store) == []


def test_the_10_s_count_from_the_watch_start_at_the_earliest(store):
    """Lead (#34): a camera that has had no frame since before the watch started gets its 10 s from the watch's
    start; the event is dated when it is recorded.  Its reader is still in its first open ("connecting"), which
    after that long is recorded as cannot_open (review round 3: section 7 keeps "connecting" for a camera with
    no offline event)."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=None, reason="connecting")
    w = watch_for(store, src, clock)
    clock.on_step.clear()
    clock.t = 8.0
    w._started_at = clock()                             # what start() records (without starting the thread)
    clock.t = 17.9
    assert w.check() == []                              # 17.9 s without a frame, but only 9.9 s watched
    clock.t = 18.0
    [ev] = w.check()
    assert ev.rule_id == CAMERA_OFFLINE and ev.ts == pytest.approx(WALL0 + 18.0) and ev.extra == {"reason": "cannot_open"}


def test_api_state_reason_follows_the_reader():
    """Review round 1: /api/state said 'connecting' for every camera the pipeline showed as not online.  A reader
    stuck in a read after it delivered is 'lost' (docs/INTERFACES.md section 7); one that delivers while the
    pipeline does not process its frames (a broken detector) has no camera reason."""
    from sayguard.state import _reason
    now = time.monotonic()
    assert _reason(SimpleNamespace(reason="cannot_open", last_frame_at=None), 2.0) == "cannot_open"
    assert _reason(SimpleNamespace(reason=None, last_frame_at=None), 2.0) == "connecting"
    assert _reason(SimpleNamespace(reason=None, last_frame_at=now - 30), 2.0) == "lost"
    assert _reason(SimpleNamespace(reason=None, last_frame_at=now), 2.0) is None
    assert _reason(None, 2.0) == "connecting"


def test_a_higher_offline_after_s_after_a_rebuild_is_no_recovery(store):
    """Review round 3: an old watch (10 s) recorded the outage; the rebuilt pipeline's watch (60 s) took the
    same reader, still without a frame, for back because its last frame was less than 60 s old."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=5.0, reason="lost")
    old = watch_for(store, src, clock)
    clock.advance(15.5)                                 # the old watch records the outage at 15 s
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    clock.on_step.clear()
    new = OfflineWatch(store, {"cam01": SimpleNamespace(info=CameraInfo("cam01", "Gate A", "gate"), source=src)}, 60.0,
                       clock=clock, wall=clock.wall)
    clock.on_step.append(new.check)
    clock.advance(5.0)                                  # no new frame: still down
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]
    clock.on_step.insert(0, lambda: setattr(src, "last_frame_at", clock.t))   # frames at last, from now on
    clock.advance(4.0)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE, CAMERA_ONLINE]
    assert old.check() == []


def test_a_pc_that_slept_is_no_outage(store):
    """Review round 3: time.monotonic() counts a sleep on Windows, so after waking every camera looked silent for
    hours on the watch's first pass.  A pass that starts more than about 2 s after the previous one ended counts
    again from then: the cameras get 10 s to deliver; one that does not is recorded."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, last_frame_at=5.0, reason=None)
    w = watch_for(store, src, clock)
    clock.advance(5.0)
    clock.on_step.clear()
    clock.t = 3600.0                                    # the PC slept for an hour
    assert w.check() == []                              # every frame is an hour old, but nothing is recorded
    src.last_frame_at = 3600.3                          # the reader delivers again soon after waking
    clock.on_step.append(w.check)
    clock.advance(5.0)
    assert system_events(store) == []
    clock.advance(6.0)                                  # then silent for over 10 s: a real outage is recorded
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]


def test_a_camera_waiting_in_line_for_its_first_open_is_not_offline(store):
    """Review round 5: OpenCV opens one FFmpeg stream at a time, and an unreachable camera holds that line for the
    5 s open timeout on every try.  A good camera behind three of them got its first frame 10.1 s after the start,
    was recorded offline (high: the alarm rings) and back half a second later.  Its time now counts from when its
    first open returned."""
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, first_open_at=None, last_frame_at=None, reason="connecting")
    watch_for(store, src, clock)
    clock.advance(25.0)                                 # 25 s in line behind other cameras' opens
    assert system_events(store) == []
    src.first_open_at = clock.t                         # its open returns ...
    clock.advance(0.5)
    clock.on_step.insert(0, lambda: setattr(src, "last_frame_at", clock.t))   # ... and frames come from then on
    clock.advance(15.0)
    assert system_events(store) == []


def test_a_first_open_that_never_returns_is_offline_after_60_s(store):
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, first_open_at=None, last_frame_at=None, reason="connecting")
    watch_for(store, src, clock)
    clock.advance(59.8)
    assert system_events(store) == []
    clock.advance(0.4)
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE] and evs[0]["extra"] == {"reason": "cannot_open"}


def test_a_failed_first_open_counts_10_s_from_when_it_returned(store):
    clock = Clock()
    src = SimpleNamespace(started_at=0.0, first_open_at=25.0, last_frame_at=None, reason="cannot_open")
    watch_for(store, src, clock)
    clock.advance(34.8)
    assert system_events(store) == []
    clock.advance(0.4)
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]


def test_a_reader_that_crashes_in_its_first_open_is_offline_after_10_s(store):
    """Review round 6: an exception out of the first open ended the reader with first_open_at unset, so the watch
    took it for a reader still waiting in line and gave it 60 s, whatever offline_after_s was."""
    clock = Clock()
    src = VideoSource("cam01", URL, clock=clock)

    def crash():
        raise RuntimeError("decoder crashed")
    src._open = crash
    with pytest.raises(RuntimeError, match="decoder crashed"):
        src._run()
    assert src.first_open_at == 0.0
    watch_for(store, src, clock)
    clock.advance(10.2)
    evs = system_events(store)
    assert [e["rule_id"] for e in evs] == [CAMERA_OFFLINE] and evs[0]["extra"] == {"reason": "cannot_open"}


class SleepyCap(LiveCap):
    """A stream that breaks while the PC sleeps: at 99.5 s the clock jumps 3500 s with no watch pass in between."""

    def read(self):
        if self.world.over():
            return False, None
        self.world.clock.advance(STEP)
        if not self.world.slept and self.world.clock.t >= 99.5:
            self.world.slept = True
            self.world.clock.t += 3500.0                # asleep: no watch pass, no read
            return False, None                          # the stream broke meanwhile
        if not self.world.up():
            return False, None
        return True, np.zeros((2, 2, 3), np.uint8)


def test_a_camera_back_8_s_after_a_wake_is_not_offline(store):
    """Review round 6: after a sleep the reader counted its every-second retries from its last frame (an hour
    old), so it backed off 1, 2, 4, 8 s at once; a network back 8 s after the wake reconnected only at about 15 s
    and the camera was recorded offline.  The retries now count from when the reader found the outage."""
    clock = Clock()
    world = World(clock, down=[(99.5, 3608.0)], end=3640.0)   # back 8.5 s after the wake (at 3599.5)
    world.slept = False
    src = camera(world, clock, make_cap=lambda: SleepyCap(world))
    watch_for(store, src, clock)
    src._run()
    assert src.last_frame_at > 3630.0                   # delivering again after the wake
    assert system_events(store) == []


def test_a_store_held_up_inside_a_pass_is_no_sleep(store):
    """Review round 5: the gap was measured from the start of the previous pass, so a pass held up 3 s by the
    store (a long purge holding its lock) looked like a sleep every time, and a real outage was never recorded."""
    clock = Clock()

    class Slow:
        def offline_since(self):
            clock.t += 3.0                              # held up behind the store lock
            return store.offline_since()

        def add(self, ev):
            return store.add(ev)

    src = SimpleNamespace(started_at=0.0, first_open_at=0.0, last_frame_at=0.5, reason=None)
    w = OfflineWatch(Slow(), {"cam01": SimpleNamespace(info=CameraInfo("cam01", "Gate A", "gate"), source=src)}, 10.0,
                     clock=clock, wall=clock.wall)
    for _ in range(8):
        clock.t += 0.5
        w.check()
    assert [e["rule_id"] for e in system_events(store)] == [CAMERA_OFFLINE]


def test_api_state_never_says_connecting_for_a_camera_with_an_open_outage():
    """Review round 3: docs/INTERFACES.md section 7 keeps offline_since null while a camera is "connecting".  A
    camera offline since before a restart, whose new reader is still in its first open, is cannot_open."""
    pytest.importorskip("fastapi")
    from fastapi import FastAPI

    from sayguard.runtime import Runtime
    from sayguard.state import build_state

    down = {"fps": 0.0, "online": False, "people": 0, "no_helmet": 0}
    pipe = SimpleNamespace(
        status=lambda: {"cameras": {"cam01": dict(down), "cam02": dict(down)}},
        llm=SimpleNamespace(status=lambda: {"online": False}), stale_s=2.0,
        store=SimpleNamespace(offline_since=lambda: {"cam01": 123.0}, system_count=lambda t0, t1: 1),
        states={c: SimpleNamespace(source=SimpleNamespace(reason="connecting", last_frame_at=None))
                for c in ("cam01", "cam02")})
    app = FastAPI()
    app.state.runtime = Runtime(pipe=pipe, cfg={"cameras": []}, config_id="c", boot_id="b")
    cams = build_state(app)["cameras"]
    assert (cams["cam01"]["reason"], cams["cam01"]["offline_since"]) == ("cannot_open", 123.0)
    assert (cams["cam02"]["reason"], cams["cam02"]["offline_since"]) == ("connecting", None)


def test_offline_after_s_must_be_positive(store):
    with pytest.raises(ValueError):
        OfflineWatch(store, {}, 0)
    assert OfflineWatch(store, {}, None).after_s == 10.0


def test_a_failing_store_does_not_stop_the_watch(caplog):
    class Broken:
        calls = 0

        def offline_since(self):
            Broken.calls += 1
            raise RuntimeError("disk full")

    w = OfflineWatch(Broken(), {}, 10, every_s=0.01)
    with caplog.at_level(logging.ERROR, logger="sayguard.sources"):
        w.start()
        deadline = time.monotonic() + 5
        while Broken.calls < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        w.stop()
        w._thread.join(5)
    assert Broken.calls >= 3 and not w._thread.is_alive()
    assert sum("could not record a camera status event" in r.getMessage() for r in caplog.records) == 1


# ------------------------------------------------------------------ the real Pipeline, end to end
class FakeDetector:
    name = "fake-detector"

    def infer(self, frames):
        return [[] for _ in frames]

    def status(self):
        return {"ok": True, "error": None, "retry_in_s": None}

    def close(self):
        pass


class NeverOpens:
    def isOpened(self):
        return False

    def release(self):
        pass


class DeadCamera(VideoSource):
    """The real reader on a camera that never opens, retrying every 20 ms."""

    def _open(self):
        return NeverOpens()

    def _wait(self, seconds):
        self._stop.wait(0.02)


class Frames:
    """A stream that keeps delivering small frames at about 30 fps."""

    def isOpened(self):
        return True

    def read(self):
        time.sleep(0.03)
        return True, np.zeros((48, 64, 3), np.uint8)

    def get(self, prop):
        return 30.0

    def set(self, prop, value):
        return False

    def release(self):
        pass


class LiveCamera(VideoSource):
    """The real reader on a camera that works."""

    def _open(self):
        return Frames()


def write_cfg_file(tmp_path, **streams):
    cfg = {
        "site_name": "Test Plant", "detector": {"backend": "fake"},
        "llm": {"base_url": "http://127.0.0.1:9", "model": "test-llm", "timeout_s": 1},
        "verifier": {"enabled": False}, "open_vocab": {"enabled": False},
        "streams": {"fps": 10, **streams}, "privacy": {"blur_faces": True},
        "server": {"allowed_hosts": ["testserver", "127.0.0.1"]},
        "zones": {"gate": {"en": "Gate", "zh": "大門"}},
        "cameras": [{"id": "cam01", "name": "Gate A", "zone": "gate", "source": URL}],
        "rules_file": "@work/state/rules.json", "events_db": "@work/state/events.db",
        "snapshots_dir": "@work/state/snapshots", "local_file": "@work/state/local.yaml",
    }
    p = tmp_path / "t.yaml"
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return p


def write_cfg(tmp_path, **streams) -> dict:
    from sayguard.config import load_config
    return load_config(write_cfg_file(tmp_path, **streams))


def wait_until(cond, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: FakeDetector())
    monkeypatch.setattr(pipeline.LLMClient, "available", lambda self: False)
    return tmp_path


def test_the_pipeline_records_an_outage_through_its_watch_thread(env, monkeypatch):
    """Nothing stubbed between the reader and the store: Pipeline.start() starts the watch thread, the dead
    camera's reader pokes it, and the offline event lands in the pipeline's (shared) store once
    streams.offline_after_s has passed; /api/state then shows it."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from sayguard.server import create_app

    monkeypatch.setattr(pipeline, "VideoSource", DeadCamera)
    cfg = write_cfg(env, offline_after_s=0.3)
    p = pipeline.make_pipeline(cfg)
    assert p.offline_watch.store is p.store and p.offline_watch.states is p.states
    assert p.offline_watch.after_s == 0.3
    assert p.store is EventStore.shared(env / "state" / "events.db", env / "state" / "snapshots")
    app = create_app(p)
    client = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))   # reads only
    p.start()
    try:
        assert client.get("/api/state").json()["cameras"]["cam01"]["reason"] in ("connecting", "cannot_open")
        deadline = time.monotonic() + 10
        while not p.store.offline_since() and time.monotonic() < deadline:
            time.sleep(0.02)
        state = client.get("/api/state").json()
        rows = client.get("/api/events").json()
    finally:
        p.stop()
    assert [r["rule_id"] for r in rows] == [CAMERA_OFFLINE] and rows[0]["kind"] == "system"
    assert rows[0]["extra"] == {"reason": "cannot_open"}
    assert state["cameras"]["cam01"]["reason"] == "cannot_open"
    assert state["cameras"]["cam01"]["offline_since"] == rows[0]["ts"]
    assert state["system_24h"] == 1 and state["alerts_24h"]["total"] == 0
    p.offline_watch._thread.join(5)
    assert not p.offline_watch._thread.is_alive()          # Pipeline.stop() stops the watch


def test_pipeline_starts_the_watch_after_the_cameras_and_stops_it_before_them(monkeypatch):
    """Lead (#34) point 1: start(): cameras, then the watch; stop(): the watch, then the cameras."""
    from sayguard import resources
    from sayguard.pipeline import Pipeline

    monkeypatch.setattr(resources, "keep_full_speed", lambda: False)
    order: list[str] = []
    rec = lambda what: (lambda *a, **k: order.append(what))     # noqa: E731
    fake = SimpleNamespace(
        states={"cam01": SimpleNamespace(source=SimpleNamespace(start=rec("camera start"), stop=rec("camera stop")))},
        offline_watch=SimpleNamespace(start=rec("watch start"), stop=rec("watch stop")),
        verifier=SimpleNamespace(start=rec("verifier start"), stop=rec("verifier stop")),
        _thread=SimpleNamespace(start=rec("loop start"), is_alive=lambda: False),
        _stop=SimpleNamespace(set=rec("loop stop")), detector=SimpleNamespace(close=rec("detector close")))
    Pipeline.start(fake)
    assert order.index("camera start") < order.index("watch start")
    order.clear()
    Pipeline.stop(fake)
    assert order.index("watch stop") < order.index("camera stop")


def test_a_normal_stop_records_no_outage(env, monkeypatch):
    """Lead (#34) point 1: stop() stops the watch (and waits for it) before the cameras, so cameras stopped on
    purpose are no outage, however long after that someone looks.  Before: without offline_watch.stop() in
    Pipeline.stop(), the watch went on and recorded the stopped camera 1 s later.  Only what comes after the
    stop is asserted, so a busy test machine stalling the reader before it cannot fail this."""
    monkeypatch.setattr(pipeline, "VideoSource", LiveCamera)
    p = pipeline.make_pipeline(write_cfg(env, offline_after_s=1.0))
    p.start()
    assert wait_until(lambda: p.states["cam01"].source.last_frame_at is not None)
    time.sleep(0.5)
    before = p.store.recent(50, kind="system")
    p.stop()
    assert not p.offline_watch._thread.is_alive()       # stopped and joined before the cameras stopped
    time.sleep(2.5)                                     # well over offline_after_s with no frame
    assert p.store.recent(50, kind="system") == before


def test_a_b4_rebuild_records_no_outage(env, monkeypatch):
    """Lead (#34) point 1, through B4's real rebuild: renaming cam01 hands its reader to the new pipeline,
    and adding then deleting cam02 stops cam02's reader in a rebuild.  Neither is an outage."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from sayguard import cameras
    from sayguard.config import load_and_build
    from sayguard.runtime import current
    from sayguard.server import create_app
    from tests.test_cameras import owner_client

    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    monkeypatch.setattr(pipeline, "VideoSource", LiveCamera)
    path = write_cfg_file(env, offline_after_s=3.0)
    cfg, pipe = load_and_build(path)
    app = create_app(pipe)
    client = owner_client(app)                          # since B5 (#32) a camera change needs a session
    pipe.start()
    try:
        assert wait_until(lambda: pipe.states["cam01"].source.last_frame_at is not None)
        reader = pipe.states["cam01"].source
        assert client.post("/api/cameras", json={"name": "Dock", "zone": "gate", "brand": "custom",
                                                 "source": "rtsp://192.0.2.9/live"}).status_code == 201
        second = current(app).pipe.states["cam02"].source
        assert wait_until(lambda: second.last_frame_at is not None)
        assert client.patch("/api/cameras/cam01", json={"name": "Gate B"}).status_code == 200
        assert current(app).pipe.states["cam01"].source is reader                   # handed over, not reopened
        assert client.delete("/api/cameras/cam02").status_code in (200, 204)
        assert "cam02" not in current(app).pipe.states and second._stop.is_set()    # its reader was stopped
        time.sleep(4.0)                                                             # over offline_after_s
        store = current(app).pipe.store
        assert store is pipe.store
        assert store.recent(50, kind="system") == []
        assert current(app).pipe.offline_watch._thread.is_alive()                  # the new pipeline's watch runs
    finally:
        cameras.stop_current(app, wait_s=5)


def test_a_camera_that_is_not_started_is_not_watched(env, monkeypatch):
    """Lead (#34) point 2: a camera whose stored password cannot be decrypted on this PC is not started
    (needs_password); the watch neither takes it for an outage nor records anything for it."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from sayguard import cameras
    from sayguard.config import load_and_build, load_config
    from sayguard.server import create_app
    from tests.test_cameras import owner_client

    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    monkeypatch.setattr(pipeline, "VideoSource", LiveCamera)
    path = write_cfg_file(env, offline_after_s=1.0)
    cfg, pipe = load_and_build(path)
    app = create_app(pipe)
    client = owner_client(app)                          # since B5 (#32) adding a camera needs a session
    assert client.post("/api/cameras", json={"name": "Dock", "zone": "gate", "brand": "hikvision",
                                             "ip": "192.0.2.10", "user": "admin", "password": "Zq7pw"}).status_code == 201
    cameras.stop_current(app, wait_s=5)
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS")         # as if local.yaml came from another PC
    assert next(c for c in load_config(path)["cameras"] if c["id"] == "cam02")["needs_password"] is True
    cfg2, pipe2 = load_and_build(path)
    app2 = create_app(pipe2)
    client2 = TestClient(app2, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))   # reads only
    pipe2.start()
    try:
        assert "cam02" not in pipe2.states and "cam02" not in pipe2.offline_watch.states
        time.sleep(1.5)                                 # over offline_after_s
        cam = client2.get("/api/state").json()["cameras"]["cam02"]
        assert cam["reason"] == "needs_password" and cam["offline_since"] is None
        assert [e for e in pipe2.store.recent(50, kind="system") if e["cam_id"] == "cam02"] == []
    finally:
        cameras.stop_current(app2, wait_s=5)


def test_the_default_offline_after_s_is_10_s_and_a_rebuild_shares_the_store(env, monkeypatch):
    monkeypatch.setattr(pipeline, "VideoSource", DeadCamera)
    cfg = write_cfg(env)
    a, b = pipeline.make_pipeline(cfg), pipeline.make_pipeline(cfg)
    try:
        assert a.offline_watch.after_s == 10.0
        assert a.store is b.store                       # subscriptions survive B4's rebuild
    finally:
        a.stop()
        b.stop()

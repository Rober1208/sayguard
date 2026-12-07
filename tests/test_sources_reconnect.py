"""VideoSource reconnect loop: what it logs and what it reports to on_status_change.

The reader runs synchronously on scripted fake captures (no camera, no FFmpeg, no sleeping).
Addresses are from the documentation range (RFC 5737)."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

from sayguard.sources import VideoSource

URL = "rtsp://admin:Zq7secretpw@192.0.2.10:554/live"


class FakeCap:
    def __init__(self, opened: bool, frames: int = 0):
        self._opened, self._frames = opened, frames

    def isOpened(self):
        return self._opened

    def read(self):
        if self._frames > 0:
            self._frames -= 1
            return True, np.zeros((2, 2, 3), np.uint8)
        return False, None

    def get(self, prop):
        return 10.0

    def set(self, prop, value):
        return False

    def release(self):
        pass


class ScriptedSource(VideoSource):
    """Each reopen takes the next capture; it stops once the script is used up."""

    def __init__(self, caps, on_status_change=None, url=URL):
        super().__init__("cam01", url, on_status_change=on_status_change)
        self._caps = list(caps)

    def _open(self):
        return self._caps.pop(0)

    def _wait(self, seconds):
        if not self._caps:
            self._stop.set()


class StoppedWhileOpening(ScriptedSource):
    """stop() arrives from another thread (Pipeline.stop, a rebuild) while an open is under way."""

    def _open(self):
        cap = super()._open()
        self.stop()
        return cap


def _run(caps, caplog, callback=None, url=URL):
    events: list[tuple[str, bool, str]] = []
    src = ScriptedSource(caps, callback or (lambda *a: events.append(a)), url=url)
    with caplog.at_level(logging.INFO, logger="sayguard.sources"):
        src._run()
    return events, [r.getMessage() for r in caplog.records if r.name == "sayguard.sources"]


def test_a_failing_reopen_after_a_stop_is_still_logged_once(caplog):
    """The stream delivers, stops, and then cannot be reopened (twice).  The 'cannot open'
    warning is what tells the cause in the service log; it must not be swallowed because an
    offline status was already reported."""
    events, logs = _run([FakeCap(True, 1), FakeCap(False), FakeCap(False)], caplog)
    assert sum("stopped delivering frames" in m for m in logs) == 1
    assert sum("cannot open" in m for m in logs) == 1           # once, not on every retry
    assert events == [("cam01", False, "stream_stopped")]       # one offline report, not two
    assert not any("Zq7secretpw" in m for m in logs)            # the URL is redacted in the log


def test_offline_then_online_is_reported_once_each(caplog):
    events, _ = _run([FakeCap(True, 1), FakeCap(False), FakeCap(True, 2)], caplog)
    assert events == [("cam01", False, "stream_stopped"), ("cam01", True, "reconnected"),
                      ("cam01", False, "stream_stopped")]


def test_a_source_that_never_opens_is_reported_and_logged_once(caplog):
    events, logs = _run([FakeCap(False), FakeCap(False), FakeCap(False)], caplog)
    assert events == [("cam01", False, "cannot_open")]
    assert sum("cannot open" in m for m in logs) == 1


def test_a_stream_that_opens_but_gives_no_frame_is_reported_and_logged_once(caplog):
    """The open succeeds but no frame ever comes (an XMEye box on a wrong channel, or past its
    stream limit), three times in a row.  The 'got == 0' path had no test at all."""
    xmeye = "rtsp://192.0.2.10:554/user=admin&password=Zq7secretpw&channel=1&stream=1.sdp"
    events, logs = _run([FakeCap(True, 0), FakeCap(True, 0), FakeCap(True, 0)], caplog, url=xmeye)
    assert events == [("cam01", False, "no_frames")]               # once, not on every retry
    assert len(logs) == 1 and "yields no frame" in logs[0]          # one line, not one per retry
    assert "Zq7secretpw" not in logs[0] and "password=***" in logs[0]


@pytest.mark.parametrize("cap", [FakeCap(False), FakeCap(True, 0)], ids=["cannot-open", "no-frame"])
def test_a_source_stopped_while_opening_reports_no_outage(caplog, cap):
    """stop() lands while an open is under way, so no 'back online' could follow a report.
    cannot-open: before, the failed open was still logged and recorded as a camera outage.
    no-frame: the open succeeds; this guarded case pins the stop check after the read loop.
    Either way the stopped source does not stay 'online' (the no-frame open had set it)."""
    events: list[tuple[str, bool, str]] = []
    src = StoppedWhileOpening([cap, FakeCap(False)], lambda *a: events.append(a))
    with caplog.at_level(logging.INFO, logger="sayguard.sources"):
        src._run()
    assert events == []
    assert [r.getMessage() for r in caplog.records if r.name == "sayguard.sources"] == []
    assert src.online is False


def test_a_stop_that_lands_while_the_outage_is_logged_reports_nothing(caplog):
    """stop() can also land after that check and before the report: the log line in between
    writes to disk.  Stopping from inside the log call reproduces it deterministically."""
    events: list[tuple[str, bool, str]] = []
    src = ScriptedSource([FakeCap(False), FakeCap(False)], lambda *a: events.append(a))

    class StopOnLog(logging.Handler):
        def emit(self, record):
            src.stop()

    logger, handler = logging.getLogger("sayguard.sources"), StopOnLog()
    logger.addHandler(handler)
    try:
        with caplog.at_level(logging.INFO, logger="sayguard.sources"):
            src._run()
    finally:
        logger.removeHandler(handler)
    assert any("cannot open" in r.getMessage() for r in caplog.records)    # it did get that far
    assert events == []


def test_a_failing_callback_does_not_stop_the_reader(caplog):
    def boom(*args):
        raise RuntimeError("store is gone")

    _, logs = _run([FakeCap(False), FakeCap(True, 3)], caplog, callback=boom)
    # offline (cannot open), online, offline again (the 3 frames ran out): each call failed
    assert sum("on_status_change error" in m for m in logs) == 3
    assert any("delivering frames again" in m for m in logs)          # the reader went on


# ---- the Pipeline end: _make_source wires the callback, which wakes the offline watch ----
# Since B7 (#34) a reader's report records nothing by itself: OfflineWatch records an outage
# only once it has lasted streams.offline_after_s (tests/test_sources_status.py).

class RecordingStore:
    def __init__(self):
        self.added = []

    def add(self, ev):
        self.added.append(ev)
        return True


class CountingWatch:
    def __init__(self):
        self.pokes = 0

    def poke(self):
        self.pokes += 1


def test_pipeline_sources_report_their_status_to_the_pipeline():
    """Before: removing on_status_change= from Pipeline._make_source left every test green."""
    from sayguard.pipeline import Pipeline
    from sayguard.rules import CameraInfo

    p = Pipeline.__new__(Pipeline)            # no detector, models or cameras: only what the path uses
    p.states = {"cam01": SimpleNamespace(info=CameraInfo("cam01", "Entrance", "gate"))}
    p.store, p.offline_watch = RecordingStore(), CountingWatch()

    src = p._make_source({"id": "cam01", "source": URL})
    assert src._on_status_change == p._on_source_status_change
    caps = [FakeCap(False), FakeCap(False)]
    src._open = lambda: caps.pop(0)           # the real reader loop on scripted captures
    src._wait = lambda seconds: None if caps else src._stop.set()
    src._run()

    assert p.offline_watch.pokes == 1         # one outage report (not one per retry) wakes the watch
    assert p.store.added == []                # and records nothing: the watch decides once 10 s have passed
    assert src.reason == "cannot_open"        # what /api/state shows meanwhile


def test_site_pipeline_live_sources_report_their_status_too():
    """Site (warehouse) mode builds its own live sources; they used to have no status callback,
    so an unplugged camera there was never recorded."""
    from sayguard.site_pipeline import SitePipeline

    p = SitePipeline.__new__(SitePipeline)    # live cameras: no recorded-file group
    p._group = None
    src = p._make_source({"id": "cam01", "source": URL})
    assert src._on_status_change == p._on_source_status_change


class StopOnRead(FakeCap):
    """A capture whose first read delivers a frame while stop() arrives (a rebuild stopping the
    source on the very read that brings the camera back)."""

    def __init__(self, src_ref: list, frames: int = 1):
        super().__init__(True, frames)
        self._src_ref = src_ref

    def read(self):
        self._src_ref[0].stop()
        return super().read()


def test_a_stop_on_the_first_read_after_an_outage_still_reports_the_recovery(caplog):
    """Issue #19 (from PR #5 review round 3): the stop check blocked every status report, so a
    camera whose outage was recorded never got its "back online" when stop() landed on the read
    that brought it back.  Only outage reports are dropped after a stop now."""
    events: list[tuple[str, bool, str]] = []
    ref: list = []
    src = ScriptedSource([FakeCap(True, 1), FakeCap(False), StopOnRead(ref)], lambda *a: events.append(a))
    ref.append(src)
    with caplog.at_level(logging.INFO, logger="sayguard.sources"):
        src._run()
    assert events == [("cam01", False, "stream_stopped"), ("cam01", True, "reconnected")]
    assert src.online is False          # stopped: the reader has ended


def test_a_reader_that_crashes_while_online_is_not_online():
    """Issue #19: pins _run()'s try/finally.  An exception out of the read loop, raised while the
    source is online (the read after a delivered frame), must not leave a dead reader online."""
    class CrashAfterOne(FakeCap):
        def read(self):
            if self._frames == 0:
                raise RuntimeError("decoder crashed")
            return super().read()

    src = ScriptedSource([CrashAfterOne(True, 1)])
    online_during_read = []
    cap = src._caps[0]
    real_read = cap.read

    def read():
        online_during_read.append(src.online)
        return real_read()

    cap.read = read
    with pytest.raises(RuntimeError, match="decoder crashed"):
        src._run()
    assert online_during_read == [True, True]       # it was online when the reader died
    assert src.online is False

"""B16 (#53): a camera's local copy, for the cable between the demo laptops.

The owner's one click (VideoSource.use_local_copy, POST /api/cameras/local-copy) makes a camera whose network stream
is down play a video file on this PC; the stream's first frame back ends it by itself; the outage stays recorded
(the stream's frame times are untouched).  The file is a real one (a few frames written with OpenCV); the stream is a
scripted fake capture, so no network is used.  Addresses are from the documentation range (RFC 5737)."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

from fastapi.testclient import TestClient  # noqa: E402

from sayguard import cameras, pipeline, sources  # noqa: E402
from sayguard.runtime import current  # noqa: E402
from sayguard.sources import LOST, VideoSource  # noqa: E402
from tests.test_cameras import FakeSource, env, make_app, write_config  # noqa: E402,F401  (env: fixture)

URL = "rtsp://192.0.2.1:8554/Streaming/Channels/102"


def write_clip(path: Path, frames: int = 12) -> Path:
    """A short real video file (MJPG in AVI, which every OpenCV build writes and reads)."""
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (64, 48))
    assert w.isOpened()
    for i in range(frames):
        w.write(np.full((48, 64, 3), 10 * i, np.uint8))
    w.release()
    return path


def wait_for(fn, timeout_s: float = 5.0):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.02)
    return fn()


class FakeCap:
    """A stream that is back: a frame every 10 ms while `up` is set; once it is cleared, the read fails."""

    def __init__(self, up: threading.Event | None = None):
        self.up = up

    def isOpened(self):
        return True

    def read(self):
        time.sleep(0.01)
        if self.up is not None and not self.up.is_set():
            return False, None
        return True, np.zeros((2, 2, 3), np.uint8)

    def get(self, prop):
        return 10.0

    def set(self, prop, value):
        return False

    def release(self):
        pass


class DownStream(VideoSource):
    """A network camera whose stream is down (the cable is out) until `back` is set; then it delivers frames."""

    def __init__(self, local_copy=None, url=URL):
        super().__init__("cam01", url, local_copy=local_copy)
        self.back = threading.Event()

    def _open(self):
        if self.back.is_set():
            return FakeCap(self.back)
        cap = FakeCap()
        cap.isOpened = lambda: False
        return cap

    def _back_off(self, backoff):
        self._wait(0.02)
        return backoff


def test_the_local_copy_stands_in_while_the_stream_is_down_and_ends_when_it_is_back(tmp_path):
    src = DownStream(local_copy=str(write_clip(tmp_path / "cam01.avi"))).start()
    try:
        # opened ahead, before any click: no FFmpeg open has to wait behind the dead stream's reopens then
        assert wait_for(lambda: src._copy.opened)
        assert wait_for(lambda: src.reason == "cannot_open")
        assert src.latest() is None and src.local_copy_active is False         # idle: no frame until played
        assert src.use_local_copy() is True and src.local_copy_active is True
        pkt = wait_for(src.latest)
        assert pkt is not None and pkt.cam_id == "cam01" and pkt.index < 0     # the copy's frames, under this camera
        assert wait_for(lambda: (src.latest() or pkt).index < pkt.index)       # and new ones keep coming
        assert src.last_frame_at is None and src.online is False               # the outage stays: no stream frame
        assert src.use_local_copy() is True                                    # a second click changes nothing
        src.back.set()                                                          # the cable is back
        assert wait_for(lambda: not src.local_copy_active)
        assert wait_for(lambda: (src.latest() or pkt).index > 0)               # the stream's own frames again
        assert src.online is True and src.reason is None
        assert src._copy.opened                                                 # paused, still open for next time
    finally:
        src.stop()


def test_a_second_outage_plays_the_copy_again(tmp_path):
    src = DownStream(local_copy=str(write_clip(tmp_path / "cam01.avi"))).start()
    try:
        assert wait_for(lambda: src.reason == "cannot_open") and src.use_local_copy()
        assert wait_for(src.latest)
        src.back.set()
        assert wait_for(lambda: not src.local_copy_active)
        src.back.clear()                                     # the cable is pulled again: the stream stops
        assert wait_for(lambda: src.reason is not None)
        assert src.use_local_copy() is True
        assert wait_for(lambda: (src.latest() or FakePkt).index < 0)
    finally:
        src.stop()


class FakePkt:
    index = 1


def test_stop_ends_the_local_copy(tmp_path):
    src = DownStream(local_copy=str(write_clip(tmp_path / "cam01.avi"))).start()
    try:
        assert wait_for(lambda: src.reason is not None)
        assert src.use_local_copy() is True
        copy = src._copy
        src.stop()
        assert src.local_copy_active is False and copy._stop.is_set()
        assert wait_for(lambda: not copy._thread.is_alive())                   # its thread ends, the file is closed
        assert src.use_local_copy() is False                                   # stopped: never again
    finally:
        src.stop()


def test_no_local_copy_while_the_stream_delivers_or_without_a_copy(tmp_path):
    clip = str(write_clip(tmp_path / "cam01.avi"))
    delivering = DownStream(local_copy=clip)
    delivering.reason = None                       # frames are coming in
    assert delivering.use_local_copy() is False and delivering.local_copy_active is False
    assert DownStream().use_local_copy() is False                                   # no copy configured
    a_file = VideoSource("cam02", clip, local_copy=clip)
    a_file.reason = LOST
    assert a_file.use_local_copy() is False                                         # only network streams


# ------------------------------------------------------------------ POST /api/cameras/local-copy
class CopySource(FakeSource):
    """The cameras tests' stand-in reader, with the local copy's two calls: the stream is down."""

    def __init__(self, cam_id, source, on_status_change=None, local_copy=None):
        super().__init__(cam_id, source, on_status_change)
        self.local_copy, self.local_copy_active, self.reason = local_copy, False, LOST

    def use_local_copy(self):
        self.local_copy_active = True
        return True


def test_the_one_click_switches_every_camera_with_a_copy_and_says_which(env, monkeypatch):
    monkeypatch.setattr(pipeline, "VideoSource", CopySource)
    write_clip(env / "cam01.avi")
    cams = [
        {"id": "cam01", "name": "Gate", "zone": "gate", "source": URL, "local_copy": "@work/cam01.avi"},
        {"id": "cam02", "name": "Yard", "zone": "yard", "source": "rtsp://192.0.2.1:8554/Streaming/Channels/202",
         "local_copy": "@work/not-there.avi"},
        {"id": "cam03", "name": "Dock", "zone": "yard", "source": "rtsp://192.0.2.1:8554/Streaming/Channels/302"},
    ]
    app, owner = make_app(write_config(env, cameras=cams))
    try:
        reader = TestClient(app, client=("127.0.0.1", 50000))                  # at the PC, not logged in
        listed = {c["id"]: c for c in reader.get("/api/config").json()["cameras"]}
        assert listed["cam01"]["has_local_copy"] is True and listed["cam02"]["has_local_copy"] is True
        assert "has_local_copy" not in listed["cam03"]
        assert "avi" not in reader.get("/api/config").text                     # never the path
        assert reader.post("/api/cameras/local-copy").status_code == 401        # a write: login first
        res = owner.post("/api/cameras/local-copy")
        assert res.status_code == 200, res.text
        assert res.json() == {"local": ["cam01"], "delivering": [], "missing": ["cam02"]}
        assert "avi" not in res.text
        state = reader.get("/api/state").json()["cameras"]
        assert state["cam01"]["local_copy"] is True and state["cam01"]["online"] is False
        assert state["cam02"]["local_copy"] is False and state["cam03"]["local_copy"] is False
    finally:
        cameras.stop_current(app, wait_s=1)


def test_the_pipeline_hands_the_local_copy_to_the_reader(env, monkeypatch):
    made = {}

    def fake(cam_id, source, on_status_change=None, **kw):
        made[cam_id] = kw
        return FakeSource(cam_id, source, on_status_change)

    monkeypatch.setattr(pipeline, "VideoSource", fake)
    cams = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": URL, "local_copy": "@work/videos/streams/cam01.mp4"},
            {"id": "cam02", "name": "Yard", "zone": "yard", "source": "rtsp://192.0.2.1:8554/Streaming/Channels/202"}]
    app, _ = make_app(write_config(env, cameras=cams))
    try:
        assert Path(made["cam01"]["local_copy"]) == env / "videos" / "streams" / "cam01.mp4"   # @work resolved
        assert made["cam02"] == {}           # no copy: the reader is built exactly as before
        assert current(app).pipe.states["cam01"].source is not None
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_rebuild_keeps_the_local_copy_of_an_unchanged_camera(env, monkeypatch):
    """Adding a camera in the wizard (the compatibility example) while a copy plays must not end it."""
    monkeypatch.setattr(pipeline, "VideoSource", CopySource)
    write_clip(env / "cam01.avi")
    cams = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": URL, "local_copy": "@work/cam01.avi"}]
    app, owner = make_app(write_config(env, cameras=cams))
    try:
        assert owner.post("/api/cameras/local-copy").json()["local"] == ["cam01"]
        before = current(app).pipe.states["cam01"].source
        res = owner.post("/api/cameras", json={"name": "Yard", "zone": "yard", "brand": "hikvision",
                                               "ip": "192.0.2.1", "port": 8554, "channel": 5})
        assert res.status_code == 201, res.text
        after = current(app).pipe.states["cam01"].source
        assert after is before and after.local_copy_active is True
    finally:
        cameras.stop_current(app, wait_s=1)


def test_sources_module_keeps_its_names():
    assert callable(sources.VideoSource.use_local_copy)

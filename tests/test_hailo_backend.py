"""HailoDetector against a stand-in for hailo_platform: no chip, no wheel."""
from __future__ import annotations

import gc
import json
import sys
import threading
import time
import types
import weakref

import numpy as np
import pytest

from sayguard import chip_session
from sayguard.detectors import hailo_backend as hb
from sayguard.detectors.hailo_backend import HailoDetector
from sayguard.types import Detection


class HailoRTTimeout(Exception):
    pass


class Chip:
    """Records what the detector does to the chip objects, and plays the chip's side of a job.

    The fakes follow the public HailoRT bindings (v5.3.0, v5.4.0, v5.5.0) where it matters here. This was read from
    the source; the installed 5.3.2 was not compared and none of it is reproduced on the chip:
    - run_async() does not wait for the job, and nothing promises the callback has not run when it returns. The
      fake puts the chip's side of the job (writing the output, calling the completion callback) in job.wait(),
      the latest moment there is, so a check made before wait() finds nothing: the order the tests pin is
      "wait(), then look".
    - A job's outcome reaches only the completion callback.
    - For an NMS_BY_CLASS output the binding runs the job on a buffer of its own and copies it into ours when
      the job ends. 5.3 and 5.4: zeros after a failure, the whole block after a success (`copies_back = True`).
      5.5.0: only after a success, so after a failure our NaN stays and the callback has the error
      (`copies_back = False` with `job_error` set). Either way the NaN our buffer starts with does not survive
      a success, and `copies_back = False` with no `job_error` is a hypothetical binding that does not copy (it
      writes the head of the buffer, or nothing at all).
    - job.wait() raises HailoRTTimeout when the callback did not run.
    What they do not copy: the callback runs on a HailoRT thread there, here it runs inside wait()."""

    def __init__(self):
        self.calls: list[str] = []
        self.models: list = []                       # weak references to every model the chip handed out
        self.models_alive_at_release: int | None = None
        self.params = None                           # what the VDevice was opened with
        self.open_error: Exception | None = None
        self.create_error: Exception | None = None   # create_infer_model() raises (the chip went away while loading)
        self.run_error: Exception | None = None      # the job cannot even be started (chip gone)
        self.job_error: Exception | None = None      # the job fails; only the completion callback is told
        self.wait_error: Exception | None = None     # job.wait() raises (HailoRTTimeout)
        self.bindings_error: Exception | None = None  # create_bindings() raises (the chip went away before the run)
        self.read_error: Exception | None = None      # reading the result raises (the chip went away after it)
        self.copies_back = True                      # False: no copy (5.5 after a failure, or a hypothetical binding)
        self.writes_output = True                    # no copy, no job_error: a success writes the head, or nothing
        self.calls_back = True
        self.strict_wait = True                      # wait() raises HailoRTTimeout if the callback never ran
        self.waited: list[int] = []
        self.output = [np.zeros((0, 5), np.float32), np.zeros((0, 5), np.float32)]


class FakeBindings:
    def __init__(self, chip):
        self.chip = chip
        self.out_buffer = None

    def input(self):
        return types.SimpleNamespace(set_buffer=lambda x: None)

    def _set_output(self, buffer):
        self.out_buffer = buffer

    def _get_output(self, *a):
        if self.chip.read_error:
            raise self.chip.read_error
        return self.chip.output

    def output(self):
        return types.SimpleNamespace(set_buffer=self._set_output, get_buffer=self._get_output)


class FakeJob:
    def __init__(self, chip, bindings, callback):
        self.chip, self.bindings, self.callback = chip, list(bindings), callback

    def _finish(self):
        """The chip's side of the job: the output buffers are written, then the callback is told how it went."""
        chip = self.chip
        for b in self.bindings:
            if chip.copies_back:
                b.out_buffer[...] = 0.0           # 5.3, 5.4: the binding copies its own buffer back, failed job or not
            elif not chip.job_error and chip.writes_output:
                b.out_buffer.flat[0] = 0.0        # no copy: the head, "no detections"; the tail stays NaN
        if self.callback and chip.calls_back:
            self.callback(completion_info=types.SimpleNamespace(exception=chip.job_error))

    def wait(self, timeout_ms):
        self.chip.waited.append(timeout_ms)
        if self.chip.wait_error:
            raise self.chip.wait_error             # the job did not finish in time: nothing was written yet
        self._finish()
        if self.chip.strict_wait and not self.chip.calls_back:
            raise HailoRTTimeout("the callback did not run")


class FakeConfigured:
    def __init__(self, chip):
        self.chip = chip

    def create_bindings(self):
        if self.chip.bindings_error:
            raise self.chip.bindings_error
        return FakeBindings(self.chip)

    def run_async(self, bindings, callback=None):
        """As pyhailort 5.3 does: it returns at once, and the job's outcome goes to the callback, and only there."""
        self.chip.calls.append("run")
        if self.chip.run_error:
            raise self.chip.run_error
        return FakeJob(self.chip, bindings, callback)

    def run(self, bindings, timeout):
        """As pyhailort 5.3 does: no callback, so a failed job goes unnoticed."""
        self.run_async(bindings).wait(timeout)

    def shutdown(self):
        self.chip.calls.append("shutdown")

    def __exit__(self, *a):
        self.chip.calls.append("configured_exit")


class FakeModel:
    def __init__(self, chip):
        self.chip = chip

    def set_batch_size(self, n):
        pass

    def input(self):
        return types.SimpleNamespace(shape=(544, 960, 3))

    def output(self):
        return types.SimpleNamespace(shape=(10,), set_format_type=lambda x: None)

    def configure(self):
        return FakeConfigured(self.chip)


@pytest.fixture
def chip(monkeypatch, tmp_path):
    c = Chip()

    class VDevice:
        def __init__(self, params):
            if c.open_error:
                raise c.open_error
            c.params = params
            c.calls.append("open")

        @staticmethod
        def create_params():
            return types.SimpleNamespace()

        def create_infer_model(self, path):
            if c.create_error:
                raise c.create_error
            model = FakeModel(c)
            c.models.append(weakref.ref(model))
            return model

        def release(self):
            c.models_alive_at_release = sum(1 for r in c.models if r() is not None)
            c.calls.append("release")

    mod = types.SimpleNamespace(VDevice=VDevice, FormatType=types.SimpleNamespace(FLOAT32=1),
                                HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1))
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    c.hef = tmp_path / "m.hef"
    c.hef.write_bytes(b"x")
    yield c
    # tests that only look at status() leave their detector open: close it here (tests/conftest.py then checks
    # that nothing is left)
    session = chip_session._session
    for h in list(session._handles) if session is not None else []:
        h.close()


FRAME = np.zeros((720, 1280, 3), np.uint8)


def test_close_releases_in_order_without_shutdown_and_only_once(chip):
    d = HailoDetector(str(chip.hef))
    d.close()
    d.close()
    assert chip.calls == ["open", "configured_exit", "release"]
    with pytest.raises(RuntimeError):
        d.infer([FRAME])


def test_del_releases_the_chip(chip):
    d = HailoDetector(str(chip.hef))
    del d
    gc.collect()
    assert chip.calls == ["open", "configured_exit", "release"]


def test_chip_absent_at_start_is_reported_then_recovers(chip):
    chip.open_error = RuntimeError("libhailort failed with error: 74 (HAILO_OUT_OF_PHYSICAL_DEVICES)")
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert not s["ok"] and s["code"] == "unplugged" and "HAILO_OUT_OF_PHYSICAL_DEVICES" in s["error"]
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    chip.open_error = None
    assert d.infer([FRAME]) == [[]]
    assert d.status() == {"ok": True, "code": "ok", "error": None, "retry_in_s": None}
    d.close()


def test_missing_hef_does_not_retry(chip, tmp_path):
    d = HailoDetector(str(tmp_path / "nope.hef"))
    s = d.status()
    assert not s["ok"] and s["code"] == "no_model" and "HEF not found" in s["error"] and s["retry_in_s"] is None
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert "open" not in chip.calls


def test_lost_chip_is_released_and_reopened(chip):
    d = HailoDetector(str(chip.hef))
    chip.run_error = RuntimeError("HAILO_LIBUSB_FAILURE")
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert not d.status()["ok"] and d.status()["code"] == "fault"      # it was running, so this is not "loading"
    chip.run_error = None
    assert d.infer([FRAME]) == [[]]
    assert chip.calls == ["open", "run", "configured_exit", "release", "open", "run"]
    assert d.status()["ok"] and d.status()["code"] == "ok"
    d.close()


def test_a_timeout_alone_keeps_the_session(chip):
    d = HailoDetector(str(chip.hef))
    chip.run_error = HailoRTTimeout("busy")
    for _ in range(hb.MAX_TIMEOUTS - 1):
        with pytest.raises(HailoRTTimeout):
            d.infer([FRAME])
    assert d.status()["ok"]
    chip.run_error = None
    d.infer([FRAME])
    assert chip.calls.count("open") == 1
    chip.run_error = HailoRTTimeout("busy")
    for _ in range(hb.MAX_TIMEOUTS):
        with pytest.raises(HailoRTTimeout):
            d.infer([FRAME])
    assert not d.status()["ok"] and d.status()["code"] == "fault"
    d.close()


def _stale_box(chip):
    """Output that would decode to a box, so that a job whose failure goes unnoticed shows up as a false alarm."""
    chip.output = [np.array([[0.2, 0.2, 0.4, 0.4, 0.9]], np.float32), np.zeros((0, 5), np.float32)]


def test_a_job_that_wrote_nothing_and_raised_nothing_is_a_failure_not_a_box(chip):
    """Only a hypothetical binding that does not copy its buffer back can do this: on 5.3 to 5.5 the NaN is
    overwritten and the callback is the check (the next test). It guards against a binding that changes."""
    d = HailoDetector(str(chip.hef))
    _stale_box(chip)
    chip.copies_back = False
    chip.writes_output = False
    with pytest.raises(RuntimeError, match="wrote no output"):
        d.infer([FRAME])
    s = d.status()
    assert not s["ok"] and "wrote no output" in s["error"]
    chip.writes_output = True
    assert len(d.infer([FRAME])[0]) == 1          # the chip is reopened and works again
    assert d.status()["ok"] and chip.calls.count("open") == 2
    d.close()


def test_a_job_the_callback_reports_as_failed_is_not_swallowed(chip):
    """Only the callback knows: the binding has copied zeros over our NaN (nothing left to find), run() would not
    raise. As far as the public source shows, this is what stops a failed job on HailoRT 5.3 and 5.4, and the NaN
    check can not (not reproduced on the chip)."""
    d = HailoDetector(str(chip.hef))
    _stale_box(chip)
    assert chip.copies_back
    chip.job_error = RuntimeError("HAILO_INTERNAL_FAILURE")
    with pytest.raises(RuntimeError, match="HAILO_INTERNAL_FAILURE"):
        d.infer([FRAME])
    assert not d.status()["ok"] and "HAILO_INTERNAL_FAILURE" in d.status()["error"]
    chip.job_error = None
    assert len(d.infer([FRAME])[0]) == 1
    assert chip.calls == ["open", "run", "configured_exit", "release", "open", "run"]
    d.close()


def test_the_callbacks_error_comes_before_the_missing_output_of_a_failed_job(chip):
    """5.5.0 copies only after a success, so a failed job leaves our NaN as it was and the callback has the error.
    The error must be the one raised: a timeout is tolerated a few times, "wrote no output" would fault the session
    at once."""
    d = HailoDetector(str(chip.hef))
    chip.copies_back = False
    chip.job_error = HailoRTTimeout("busy")
    with pytest.raises(HailoRTTimeout):
        d.infer([FRAME])
    assert d.status()["ok"]
    chip.job_error = None
    assert d.infer([FRAME]) == [[]]
    assert chip.calls.count("open") == 1
    d.close()


def test_a_timeout_the_callback_reports_counts_like_a_wait_timeout(chip):
    d = HailoDetector(str(chip.hef))
    chip.job_error = HailoRTTimeout("busy")
    for _ in range(hb.MAX_TIMEOUTS - 1):
        with pytest.raises(HailoRTTimeout):
            d.infer([FRAME])
    assert d.status()["ok"]
    with pytest.raises(HailoRTTimeout):
        d.infer([FRAME])
    assert not d.status()["ok"]
    d.close()


def test_wait_timeout_is_the_detectors_timeout_and_the_session_survives_a_few(chip):
    d = HailoDetector(str(chip.hef), timeout_ms=1)
    _stale_box(chip)
    chip.wait_error = HailoRTTimeout("job did not finish")
    for _ in range(hb.MAX_TIMEOUTS - 1):
        with pytest.raises(HailoRTTimeout):
            d.infer([FRAME])
        assert d.status()["ok"] and d.status()["error"] is None
    assert chip.waited == [1] * (hb.MAX_TIMEOUTS - 1)
    with pytest.raises(HailoRTTimeout):
        d.infer([FRAME])
    assert not d.status()["ok"]
    chip.wait_error = None
    d.timeout_ms = 10000
    assert len(d.infer([FRAME])[0]) == 1          # comes back by itself with the normal timeout
    assert chip.waited[-1] == 10000 and d.status()["ok"]
    d.close()


def test_a_job_that_never_calls_back_is_a_timeout(chip):
    d = HailoDetector(str(chip.hef))
    _stale_box(chip)
    chip.calls_back = False
    with pytest.raises(HailoRTTimeout):        # the real wait() also waits for the callback
        d.infer([FRAME])
    d.close()


def test_a_wait_that_returns_without_a_callback_is_a_failure(chip):
    """Cannot happen with the real wait(); guards against it changing."""
    d = HailoDetector(str(chip.hef))
    _stale_box(chip)
    chip.calls_back = False
    chip.strict_wait = False
    with pytest.raises(RuntimeError, match="without reporting"):
        d.infer([FRAME])
    assert not d.status()["ok"]
    d.close()


def test_a_success_that_wrote_only_the_head_of_the_buffer_is_a_success(chip):
    """A hypothetical binding that does not copy back and fills the buffer from the front, leaving the tail NaN:
    not a failure, because only a buffer that is all NaN counts as nothing having arrived."""
    chip.copies_back = False
    d = HailoDetector(str(chip.hef))
    assert d.infer([FRAME, FRAME]) == [[], []]
    assert d.status()["ok"]
    d.close()


def test_the_buffers_handed_to_the_chip_start_all_nan(chip, monkeypatch):
    """Without the NaN the check for a missing write has nothing to find. np.empty would give whatever memory held
    (sometimes NaN from an earlier test), so it is made to give ones here and the buffers must still be all NaN."""
    handed = []
    real = FakeBindings._set_output
    monkeypatch.setattr(FakeBindings, "_set_output",
                        lambda self, buffer: (handed.append(buffer.copy()), real(self, buffer))[1])
    monkeypatch.setattr(np, "empty", lambda shape, *a, **k: np.ones(shape, np.float32))
    d = HailoDetector(str(chip.hef), batch_size=2)
    d.infer([FRAME, FRAME])
    assert len(handed) == 2 and all(h.size and np.isnan(h).all() for h in handed)
    d.close()


def test_every_frame_of_a_batch_must_have_been_written(chip, monkeypatch):
    """The second frame of a batch stays unwritten although the callback says success (a binding that changes)."""
    d = HailoDetector(str(chip.hef), batch_size=2)
    real = FakeJob._finish

    def skip_the_second_frame(self):
        real(self)
        self.bindings[1].out_buffer[...] = np.nan

    monkeypatch.setattr(FakeJob, "_finish", skip_the_second_frame)
    with pytest.raises(RuntimeError, match="wrote no output"):
        d.infer([FRAME, FRAME])
    d.close()


def test_an_unwritten_buffer_is_never_decoded(chip, monkeypatch):
    chip.copies_back = False
    chip.writes_output = False
    d = HailoDetector(str(chip.hef))
    decoded = []
    monkeypatch.setattr(d, "_decode", lambda *a: decoded.append(a) or [])
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert decoded == []
    d.close()


def _site(chip):
    return HailoDetector(str(chip.hef), conf=0.2, labels=["person", "forklift"])


def test_decode_undoes_the_letterbox_on_a_16_9_input_and_clips(chip):
    d = _site(chip)
    # 1280x720 into 960x544: s=0.75, dx=0, dy=2; [y1, x1, y2, x2, score], normalised to the input
    chip.output = [np.array([[0.5, 0.25, 1.0, 0.5, 0.9]], np.float32), np.zeros((0, 5), np.float32)]
    [[det]] = d.infer([FRAME])
    assert det.label == "person"
    assert det.xyxy == pytest.approx((320.0, (272 - 2) / 0.75, 640.0, 720.0))
    d.close()


def test_merge_applies_across_classes_in_site_mode_like_the_pc(chip):
    d = _site(chip)
    box = [0.2, 0.2, 0.4, 0.4]
    chip.output = [np.array([box + [0.6]], np.float32), np.array([box + [0.9]], np.float32)]
    [[det]] = d.infer([FRAME])
    assert (det.label, round(det.conf, 1)) == ("forklift", 0.9)
    d.close()


def test_busy_chip_names_the_holder_and_the_lock_follows_the_session(chip, tmp_path, monkeypatch):
    from sayguard.chiplock import ChipLock, holder
    monkeypatch.setenv("SAYGUARD_USER", "alice")
    other = ChipLock(tmp_path / "chip.lock")
    assert other.acquire("python other.py")
    monkeypatch.setenv("SAYGUARD_USER", "bob")
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert s["code"] == "busy" and not s["ok"] and "open" not in chip.calls
    assert isinstance(s["holder"]["since"], float)
    assert set(s["holder"]) == {"since"}
    assert "who" not in s["holder"]
    other.release()
    d.infer([FRAME])
    assert "holder" not in d.status() and d.status()["code"] == "ok"
    assert holder(tmp_path / "chip.lock")["who"] == "bob"
    d.close()
    assert holder(tmp_path / "chip.lock") is None


def test_wait_ready_rides_out_a_reset_but_not_a_missing_file(chip, tmp_path):
    chip.open_error = RuntimeError("libhailort failed with error: 74 (HAILO_OUT_OF_PHYSICAL_DEVICES)")
    d = HailoDetector(str(chip.hef))
    assert not d.wait_ready(0.05)
    chip.open_error = None
    assert d.wait_ready(5)
    d.close()
    assert not HailoDetector(str(tmp_path / "nope.hef")).wait_ready(60)     # returns at once


def test_merge_keeps_different_objects():
    a = Detection((0, 0, 10, 10), "person", 0.9)
    b = Detection((50, 50, 60, 60), "forklift", 0.8)
    assert len(hb.merge_cross_class([a, b], 0.7)) == 2


# --- status()["code"]: one test for each code the detector can report (docs/INTERFACES.md, section 6) ---

def _hailo(name: str) -> RuntimeError:
    """What pyhailort raises: the hailo_status name is in the message."""
    return RuntimeError(f"libhailort failed with error: ({name})")


class Clock:
    """Stands in for the time module inside hailo_backend, so the two-minute loading window can be crossed."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch, chip):
    c = Clock()
    fake_time = types.SimpleNamespace(
        monotonic=c.monotonic, sleep=c.sleep, strftime=time.strftime, localtime=time.localtime)
    monkeypatch.setattr(hb, "time", fake_time)
    monkeypatch.setattr(chip_session, "_time", fake_time)      # the session has its own clock
    return c


def test_code_ok(chip):
    d = HailoDetector(str(chip.hef))
    assert d.status() == {"ok": True, "code": "ok", "error": None, "retry_in_s": None}
    d.infer([FRAME])
    assert d.status()["code"] == "ok"
    d.close()


def test_code_no_runtime_when_hailo_platform_cannot_be_imported(chip, monkeypatch):
    monkeypatch.setitem(sys.modules, "hailo_platform", None)      # what a PC without the HailoRT wheel looks like
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert s["code"] == "no_runtime" and not s["ok"] and "hailo_platform" in s["error"]
    assert s["retry_in_s"] is None                                # a wheel does not install itself
    with pytest.raises(RuntimeError, match="hailo_platform"):
        d.infer([FRAME])
    assert d.status()["code"] == "no_runtime"


def test_code_no_runtime_when_the_wheel_lacks_a_name(chip, monkeypatch):
    monkeypatch.setitem(sys.modules, "hailo_platform", types.SimpleNamespace())      # an older wheel: no VDevice
    assert HailoDetector(str(chip.hef)).status()["code"] == "no_runtime"


def test_code_no_model(chip, tmp_path):
    d = HailoDetector(str(tmp_path / "nope.hef"))
    s = d.status()
    assert s["code"] == "no_model" and not s["ok"] and s["retry_in_s"] is None
    assert "open" not in chip.calls


def test_a_hef_that_hailort_refuses_is_an_error_not_a_missing_model(chip):
    chip.open_error = _hailo("HAILO_HEF_NOT_COMPATIBLE_WITH_DEVICE")
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "error" and "HAILO_HEF_NOT_COMPATIBLE_WITH_DEVICE" in s["error"]
    assert s["retry_in_s"] is not None


@pytest.mark.parametrize("name", ["HAILO_DRIVER_NOT_INSTALLED", "HAILO_INVALID_DRIVER_VERSION",
                                  "HAILO_DRIVER_INVALID_RESPONSE", "HAILO_DRIVER_INVALID_IOCTL"])
def test_code_no_driver(chip, clock, monkeypatch, name):
    chip.open_error = _hailo(name)
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert s["code"] == "no_driver" and not s["ok"] and name in s["error"]
    assert s["retry_in_s"] == 30                                  # slow: somebody has to install something
    chip.open_error = None
    with pytest.raises(RuntimeError):                             # not yet: infer() does not look again before the time is up
        d.infer([FRAME])
    clock.now += 31
    assert d.infer([FRAME]) == [[]]
    assert d.status()["code"] == "ok"
    d.close()


@pytest.mark.parametrize("name", ["HAILO_OUT_OF_PHYSICAL_DEVICES", "HAILO_DEVICE_NOT_CONNECTED"])
def test_code_unplugged(chip, name):
    chip.open_error = _hailo(name)
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "unplugged" and not s["ok"] and name in s["error"] and s["retry_in_s"] is not None


def test_code_busy_when_another_process_holds_the_chip_lock_names_who_but_not_what(chip, tmp_path, monkeypatch):
    import os

    from sayguard.chiplock import ChipLock
    monkeypatch.setenv("SAYGUARD_USER", "alice")
    other = ChipLock(tmp_path / "chip.lock")
    assert other.acquire("python secret_job.py --token 123")
    monkeypatch.setenv("SAYGUARD_USER", "bob")
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "busy" and not s["ok"]
    assert abs(s["holder"]["since"] - time.time()) < 60
    assert set(s["holder"]) == {"since"}
    assert "who" not in s["holder"]
    text = json.dumps(s)               # /api/state can be read over the LAN: no command line, no PID
    assert "alice" not in text and "secret_job" not in text and "token" not in text and "PID" not in text and str(os.getpid()) not in text
    other.release()


def test_code_busy_when_a_program_outside_the_lock_has_the_chip(chip):
    chip.open_error = _hailo("HAILO_DEVICE_IN_USE")
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "busy" and "holder" not in s and "HAILO_DEVICE_IN_USE" in s["error"]   # who is not known: no key


def test_code_loading_for_two_minutes_after_start_then_busy(chip, clock):
    chip.open_error = _hailo("HAILO_LIBUSB_FAILURE")      # the Hailo USB service has the device while it loads
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert s["code"] == "loading" and not s["ok"] and s["retry_in_s"] is not None
    clock.now += hb.LOADING_WINDOW_S - 1
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "loading"                # it keeps trying all that time
    clock.now += 2
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "busy"                   # the same error after the window: someone else has it
    chip.open_error = None
    assert d.infer([FRAME]) == [[]] and d.status()["code"] == "ok"
    d.close()


def test_a_device_that_returns_after_being_unplugged_gets_a_new_loading_window(chip, clock):
    chip.open_error = _hailo("HAILO_OUT_OF_PHYSICAL_DEVICES")
    d = HailoDetector(str(chip.hef))
    clock.now += 3600                                     # unplugged for an hour
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "unplugged"
    chip.open_error = _hailo("HAILO_LIBUSB_FAILURE")      # plugged in, the service is loading it
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "loading"
    clock.now += hb.LOADING_WINDOW_S + 1
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "busy"
    d.close()


def test_code_fault_when_a_run_fails_and_the_reason_for_not_reopening_replaces_it(chip):
    d = HailoDetector(str(chip.hef))
    chip.run_error = _hailo("HAILO_LIBUSB_FAILURE")       # during a run this is a lost chip, never "loading"
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    s = d.status()
    assert s["code"] == "fault" and not s["ok"] and "HAILO_LIBUSB_FAILURE" in s["error"]
    chip.run_error = None
    chip.open_error = _hailo("HAILO_OUT_OF_PHYSICAL_DEVICES")      # and it cannot be opened again
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "unplugged"


def test_a_device_error_while_building_does_not_stick_to_the_detector_status(chip, tmp_path, monkeypatch):
    # the reopen after a fault opens the VDevice, then loading the model finds the chip gone: unplugged. The next
    # try finds the ChipLock taken by another process: the detector says busy, with the holder, as infer() does,
    # not the unplugged of the earlier try.
    d = HailoDetector(str(chip.hef))
    chip.run_error = _hailo("HAILO_LIBUSB_FAILURE")
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    chip.run_error = None
    chip.create_error = _hailo("HAILO_OUT_OF_PHYSICAL_DEVICES")
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "unplugged"
    chip.create_error = None
    other = _hold_the_chip(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError) as ei:
        d.infer([FRAME])
    assert "another process" in str(ei.value)
    s = d.status()
    assert s["code"] == "busy" and not s["ok"]
    assert isinstance(s["holder"]["since"], float)
    other.release()
    d.infer([FRAME])
    assert d.status()["code"] == "ok"
    d.close()


@pytest.mark.parametrize("name", ["HAILO_OUT_OF_PHYSICAL_DEVICES", "HAILO_DEVICE_NOT_CONNECTED"])
def test_a_chip_that_goes_away_during_a_run_is_unplugged_and_is_opened_again(chip, name):
    d = HailoDetector(str(chip.hef))
    d.infer([FRAME])
    chip.run_error = _hailo(name)
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    s = d.status()
    assert s["code"] == "unplugged" and not s["ok"] and name in s["error"] and s["retry_in_s"] is not None
    chip.run_error = None
    assert d.infer([FRAME]) == [[]]
    assert chip.calls.count("open") == 2 and d.status()["code"] == "ok"
    d.close()


@pytest.mark.parametrize("where", ["bindings_error", "read_error"])
def test_a_call_to_the_chip_outside_the_job_that_fails_is_a_failure_of_the_chip_too(chip, where):
    """Making the bindings and reading the result talk to the chip as well: status() must not say "ok" after one
    of them failed, and the session must be opened again."""
    d = HailoDetector(str(chip.hef))
    d.infer([FRAME])
    setattr(chip, where, _hailo("HAILO_OUT_OF_PHYSICAL_DEVICES"))
    for _ in range(2):      # the same on every frame until the chip is back, and never "ok"
        with pytest.raises(RuntimeError):
            d.infer([FRAME])
        assert d.status()["code"] == "unplugged" and not d.status()["ok"]
    setattr(chip, where, None)
    assert d.infer([FRAME]) == [[]]
    assert chip.calls.count("open") == 3 and d.status()["code"] == "ok"      # first open, and one after each failure
    d.close()


def test_an_output_that_cannot_be_decoded_is_not_a_failure_of_the_chip(chip):
    """A bug in the code or an output nobody expected: the frame fails and says so, but the chip is not closed and
    opened again for it on every frame, and the status stays what the chip itself last said."""
    d = HailoDetector(str(chip.hef))
    chip.output = [np.zeros(3, np.float32)]      # cannot be read as [y1, x1, y2, x2, score]
    for _ in range(3):
        with pytest.raises(ValueError):
            d.infer([FRAME])
    assert d.status()["code"] == "ok" and chip.calls.count("open") == 1 and "release" not in chip.calls
    d.close()


def test_a_session_opened_again_counts_its_timeouts_from_zero(chip):
    d = HailoDetector(str(chip.hef))
    chip.run_error = RuntimeError("the chip is gone")
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "fault"
    chip.run_error = HailoRTTimeout("busy")      # the first run on the new session is only slow
    with pytest.raises(HailoRTTimeout):
        d.infer([FRAME])
    assert d.status()["ok"] and chip.calls.count("open") == 2      # one timeout is not a fault yet
    d.close()


def test_code_error_for_anything_nobody_listed(chip):
    chip.open_error = MemoryError("out of memory")
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "error" and not s["ok"] and "out of memory" in s["error"]
    assert s["retry_in_s"] is not None


def test_a_closed_detector_says_so(chip):
    d = HailoDetector(str(chip.hef))
    d.close()
    s = d.status()
    assert (s["code"], s["ok"], s["error"], s["retry_in_s"]) == ("disabled", False, None, None) and "holder" not in s


def test_classify_table():
    """The mapping on its own, for the cases the fake chip cannot make."""
    class HailoRTDriverOperationFailedException(Exception):      # its message leaves the status name out
        pass

    cases = [
        (ImportError("x"), True, False, "no_runtime"),
        (ModuleNotFoundError("hailo_platform"), True, False, "no_runtime"),
        (FileNotFoundError("HEF not found"), True, False, "no_model"),
        (_hailo("HAILO_DRIVER_NOT_INSTALLED"), True, False, "no_driver"),
        (_hailo("HAILO_OUT_OF_PHYSICAL_DEVICES"), True, False, "unplugged"),
        (_hailo("HAILO_LIBUSB_FAILURE"), True, False, "loading"),
        (_hailo("HAILO_LIBUSB_FAILURE"), False, False, "busy"),
        (_hailo("HAILO_LIBUSB_FAILURE"), True, True, "fault"),
        (_hailo("HAILO_DEVICE_IN_USE"), False, False, "busy"),
        # The same names during a run (the chip goes away while frames are coming in): the code names the
        # cause, and only an error that names none of them is a "fault" (docs/INTERFACES.md, section 6)
        (_hailo("HAILO_OUT_OF_PHYSICAL_DEVICES"), True, True, "unplugged"),
        (_hailo("HAILO_OUT_OF_PHYSICAL_DEVICES"), False, True, "unplugged"),
        (_hailo("HAILO_DEVICE_NOT_CONNECTED"), False, True, "unplugged"),
        (_hailo("HAILO_DRIVER_NOT_INSTALLED"), False, True, "no_driver"),
        (_hailo("HAILO_INVALID_DRIVER_VERSION"), False, True, "no_driver"),
        (_hailo("HAILO_DRIVER_INVALID_RESPONSE"), False, True, "no_driver"),
        (_hailo("HAILO_DRIVER_INVALID_IOCTL"), False, True, "no_driver"),
        (_hailo("HAILO_DEVICE_IN_USE"), False, True, "busy"),
        (_hailo("HAILO_LIBUSB_FAILURE"), False, True, "fault"),      # during a run it is never "loading" or "busy"
        (HailoRTDriverOperationFailedException("driver operation failed"), True, False, "error"),
        (HailoRTDriverOperationFailedException("driver operation failed"), True, True, "fault"),
        (RuntimeError(""), False, False, "error"),
    ]
    for e, window, running, want in cases:
        assert hb.classify(e, loading_window=window, running=running)[0] == want, (e, window, running)


# ------------------------------------------------------------------ what status() shows and when
def test_the_loading_window_is_two_minutes():
    assert hb.LOADING_WINDOW_S == 120


def test_loading_turns_into_busy_when_the_window_ends_without_any_frame(chip, clock):
    """Nobody calls infer() while no camera is running (or while the pipeline waits), so the status
    itself has to notice that the two minutes are over."""
    chip.open_error = _hailo("HAILO_LIBUSB_FAILURE")
    d = HailoDetector(str(chip.hef))
    assert d.status()["code"] == "loading"
    clock.now += hb.LOADING_WINDOW_S                      # exactly two minutes: still loading
    assert d.status()["code"] == "loading"
    clock.now += 0.5
    s = d.status()
    assert s["code"] == "busy" and not s["ok"] and "busy or restarting" in s["error"]
    assert "holder" not in s                              # the lock does not know this holder
    chip.open_error = None
    assert d.infer([FRAME]) == [[]] and d.status()["code"] == "ok"
    d.close()


def test_retry_in_s_counts_down_to_the_next_try(chip, clock, monkeypatch):
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 3.0)
    chip.open_error = MemoryError("out of memory")
    d = HailoDetector(str(chip.hef))
    assert d.status()["retry_in_s"] == 3
    clock.now += 1
    assert d.status()["retry_in_s"] == 2
    clock.now += 10                                       # past the time: due now, never negative
    assert d.status()["retry_in_s"] == 0


def test_slow_retry_for_a_missing_driver_is_reported_as_it_is(chip, clock):
    chip.open_error = _hailo("HAILO_DRIVER_NOT_INSTALLED")
    d = HailoDetector(str(chip.hef))
    assert d.status()["retry_in_s"] == round(chip_session.SLOW_REOPEN_EVERY_S)
    clock.now += 10
    assert d.status()["retry_in_s"] == round(chip_session.SLOW_REOPEN_EVERY_S) - 10


def test_status_reads_one_moment_even_while_the_state_changes(chip):
    """code, error and holder are stored as one object: a reader never sees the code of one state with the
    error or holder of the other. Here every read of the state gets the other one, as if another thread had
    stored a new state in between."""
    states = [hb._Status(hb.codes.BUSY, "busy text", {"who": "alice", "since": 1.0}, None),
              hb._Status(hb.codes.ERROR, "error text", None, None)]

    class Changing(HailoDetector):
        reads = 0

        @property
        def _st(self):
            Changing.reads += 1
            return states[Changing.reads % 2]

        @_st.setter
        def _st(self, value):
            pass

    d = Changing(str(chip.hef))
    for _ in range(4):
        s = d.status()
        assert (s["code"], s["error"], "holder" in s) in {("busy", "busy text", True), ("error", "error text", False)}
    d.close()


# ------------------------------------------------------------------ nothing in status() names a folder or a command
def test_the_error_names_the_file_not_its_folder(chip, tmp_path):
    hef = tmp_path / "my models" / "none.hef"
    s = HailoDetector(str(hef)).status()
    assert s["code"] == "no_model" and "none.hef" in s["error"]
    assert str(tmp_path) not in s["error"] and "my models" not in s["error"] and tmp_path.name not in s["error"]


@pytest.mark.parametrize("error, code, kept, gone", [
    (ImportError("DLL load failed while importing _pyhailort: C:\\Program Files\\HailoRT\\bin\\hailort.dll not found"),
     "no_runtime", "hailort.dll", "Program Files"),
    (FileNotFoundError("[Errno 2] No such file or directory: 'C:\\Users\\Jane Doe\\w\\x.hef'"),
     "no_model", "x.hef", "Jane Doe"),
    (RuntimeError("failed to open /dev/hailo0: permission denied"), "error", "hailo0", "/dev"),
])
def test_a_path_inside_a_failure_is_cut_down_to_the_file_name(chip, error, code, kept, gone):
    chip.open_error = error
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == code and kept in s["error"] and gone not in s["error"]


def test_a_running_chip_that_fails_does_not_show_a_folder_either(chip):
    d = HailoDetector(str(chip.hef))
    chip.run_error = RuntimeError("stream failed (C:\\Users\\Jane Doe\\w\\x.hef)")
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    s = d.status()
    assert s["code"] == "fault" and "x.hef" in s["error"] and "Jane Doe" not in s["error"]


def _hold_the_chip(tmp_path, monkeypatch, who="alice"):
    from sayguard.chiplock import ChipLock
    monkeypatch.setenv("SAYGUARD_USER", who)
    other = ChipLock(tmp_path / "chip.lock")
    assert other.acquire("python secret_job.py")
    monkeypatch.setenv("SAYGUARD_USER", "bob")
    return other


@pytest.mark.parametrize("held, since_ok", [
    ({"who": "C:\\Users\\Jane Doe\\run.py", "since": time.time()}, True),      # a name that is a path
    ({"who": "x" * 500, "since": time.time()}, True),                              # a very long name
    ({"who": "alice", "since": float("nan")}, False),
    ({"who": "alice", "since": 1e30}, False),
    ({"who": "alice", "since": "yesterday"}, False),
    ({"who": "alice", "since": True}, False),
    ({"since": time.time()}, True),
])
def test_a_damaged_lock_file_still_gives_a_status_that_can_be_sent_as_json(chip, tmp_path, monkeypatch, held, since_ok):
    other = _hold_the_chip(tmp_path, monkeypatch)
    monkeypatch.setattr(chip_session, "_chiplock_holder", lambda: held)
    s = HailoDetector(str(chip.hef)).status()
    json.dumps(s, allow_nan=False)                        # NaN is not JSON: /api/state would break
    assert s["code"] == "busy"
    if since_ok:
        assert isinstance(s["holder"]["since"], float)
        assert "who" not in s["holder"]
    else:
        assert "holder" not in s or s["holder"] is None
    assert "Jane Doe" not in json.dumps(s)
    other.release()


@pytest.mark.parametrize("held", [
    {"unusable": True, "what": "lock file not usable: C:\\Users\\Jane Doe\\chip.lock (denied)"},
    {},
    {"since": "x"},
    {"who": "", "since": float("nan")},
])
def test_a_lock_that_says_nothing_useful_gives_busy_without_a_holder(chip, tmp_path, monkeypatch, held):
    other = _hold_the_chip(tmp_path, monkeypatch)
    monkeypatch.setattr(chip_session, "_chiplock_holder", lambda: held)
    s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "busy" and "holder" not in s and s["error"] == "UGen300 is in use by another process"
    other.release()


@pytest.mark.parametrize("held", [None, "text", 5, ["who"], {"who": object()}])
def test_chipbusy_never_fails_on_what_it_is_given(held):
    e = chip_session.ChipBusy(held)
    assert isinstance(str(e), str)
    assert e.holder is None or set(e.holder) == {"since"}
    assert hb.classify(e, loading_window=False)[0] == "busy"


# ------------------------------------------------------------------ second round of review
def test_a_closed_detector_never_touches_the_chip_again(chip):
    d = HailoDetector(str(chip.hef))
    d.close()
    opened = chip.calls.count("open")
    assert d.wait_ready(0.5) is False                     # the retry loop of the scripts must not reopen it
    with pytest.raises(RuntimeError, match="closed"):
        d.infer([FRAME])
    assert chip.calls.count("open") == opened
    assert d.status()["code"] == "disabled"


def test_the_loading_window_still_holds_at_exactly_two_minutes_for_a_new_try(chip, clock):
    chip.open_error = _hailo("HAILO_LIBUSB_FAILURE")
    d = HailoDetector(str(chip.hef))
    clock.now += hb.LOADING_WINDOW_S                      # a try at the very end of the window
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "loading"
    clock.now += 0.01
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    assert d.status()["code"] == "busy"


def test_the_busy_message_says_another_process_and_no_who(chip, tmp_path, monkeypatch):
    other = _hold_the_chip(tmp_path, monkeypatch)
    s = HailoDetector(str(chip.hef)).status()
    at = time.strftime("%H:%M", time.localtime(s["holder"]["since"]))
    assert s["error"] == f"UGen300 is in use by another process since {at}"
    assert "alice" not in s["error"]
    assert "who" not in s["holder"]
    other.release()


def test_the_caller_gets_a_copy_of_the_holder(chip, tmp_path, monkeypatch):
    other = _hold_the_chip(tmp_path, monkeypatch)
    d = HailoDetector(str(chip.hef))
    d.status()["holder"]["since"] = 0
    assert d.status()["holder"]["since"] != 0
    other.release()


@pytest.mark.parametrize("since, want", [(1.7e9, 1.7e9), (4e10, None), (10 ** 400, None), (-5, None), (0, None)])
def test_only_a_believable_time_is_kept_as_since(since, want):
    assert chip_session.ChipBusy({"who": "alice", "since": since}).holder == ({"since": want} if want else None)


def test_a_name_of_blanks_is_no_name():
    assert chip_session.ChipBusy({"who": "   "}).holder is None
    assert chip_session.ChipBusy({"who": "   ", "since": 1.7e9}).holder == {"since": 1.7e9}


def test_the_log_keeps_the_whole_text_that_the_status_cuts_down(chip, tmp_path, caplog):
    import logging
    hef = tmp_path / "my models" / "none.hef"
    with caplog.at_level(logging.WARNING, logger="sayguard.hailo"):
        s = HailoDetector(str(hef)).status()
    assert str(hef.parent) in caplog.text                 # whoever reads the log on the machine gets the folder
    assert str(hef.parent) not in json.dumps(s)


def test_a_very_long_failure_is_cut_for_the_status_but_not_for_the_log(chip, caplog):
    import logging
    chip.open_error = RuntimeError("x" * 1_000_000)
    with caplog.at_level(logging.WARNING, logger="sayguard.hailo"):
        s = HailoDetector(str(chip.hef)).status()
    assert s["code"] == "error" and len(s["error"]) == 300
    assert len(json.dumps(s)) < 500                         # what every /api/state poll carries
    assert "x" * 100_000 in caplog.text                     # the log keeps the whole message


def test_the_status_error_is_scrubbed_before_it_is_cut(chip):
    """A cut made first can land in the middle of a folder name and show half of it."""
    path = "C:\\Users\\Jane Doe\\models\\m.hef"
    pad = 300 - (path.index("Jane D") + len("Jane D"))
    text = ("word " * 300)[:pad - 1] + " " + path
    assert text[:300].endswith("Jane D")
    chip.open_error = RuntimeError(text)
    error = HailoDetector(str(chip.hef)).status()["error"]
    assert "Jane" not in error and error.endswith("m.hef")


def test_status_reads_the_next_try_once(chip):
    """close() sets it to infinity at any moment; two reads could see a number and then infinity."""
    chip.open_error = MemoryError("out of memory")

    class Flaky(HailoDetector):
        reads = 0

        @property
        def _next_open(self):
            Flaky.reads += 1
            return 5.0 if Flaky.reads % 2 else float("inf")

        @_next_open.setter
        def _next_open(self, value):
            pass

    d = Flaky(str(chip.hef))
    Flaky.reads = 0
    assert d.status()["retry_in_s"] == 0


# ------------------------------------------------------------------ third round of review
def test_the_loading_window_runs_from_the_first_failure_not_from_the_latest_one(chip, clock):
    """No frame arrives after the second failure, so only status() can end the window: 121 s after the first
    failure it says busy. A window that restarted at each failure would still say loading here."""
    chip.open_error = _hailo("HAILO_LIBUSB_FAILURE")
    d = HailoDetector(str(chip.hef))                      # the first failure, at the start
    assert d.status()["code"] == "loading"
    clock.now += 60
    with pytest.raises(RuntimeError):
        d.infer([FRAME])                                  # the same failure again, half way through
    assert d.status()["code"] == "loading"
    clock.now += hb.LOADING_WINDOW_S / 2 + 1              # 121 s after the start, and nobody asked the chip again
    assert d.status()["code"] == "busy"
    d.close()


def test_status_does_not_wait_for_a_run_that_holds_the_lock(chip, monkeypatch):
    """infer() holds the detector's lock for a whole run; the dashboard's status() must still answer."""
    entered, release = threading.Event(), threading.Event()
    real_wait = FakeJob.wait

    def slow_wait(self, timeout_ms):
        entered.set()
        release.wait(10)
        return real_wait(self, timeout_ms)

    monkeypatch.setattr(FakeJob, "wait", slow_wait)
    d = HailoDetector(str(chip.hef))
    runner = threading.Thread(target=lambda: d.infer([FRAME]), daemon=True)
    runner.start()
    try:
        assert entered.wait(5)                            # the run is on the chip now
        held = not d._lock.acquire(blocking=False)
        if not held:
            d._lock.release()
        assert held                                       # the premise: the run holds the lock
        got = []
        reader = threading.Thread(target=lambda: got.append(d.status()), daemon=True)
        reader.start()
        reader.join(2)
        assert got and got[0]["ok"] is True               # answered while the run was still going
    finally:
        release.set()
        runner.join(5)
        d.close()


# ---- the group id and the release after a failed run ---------------------------------

def test_make_detector_passes_the_chip_group_id_to_the_session(chip):
    from sayguard.detectors import make_detector
    cfg = {"detector": {"backend": "hailo", "hef": str(chip.hef), "conf": 0.35}, "chip": {"group_id": "showroom"}}
    d = make_detector(cfg)
    assert getattr(chip.params, "group_id", None) == "showroom"
    d.close()


def test_make_detector_without_a_chip_section_sets_no_group_id(chip):
    from sayguard.detectors import make_detector
    d = make_detector({"detector": {"backend": "hailo", "hef": str(chip.hef), "conf": 0.35}})
    assert getattr(chip.params, "group_id", None) is None
    d.close()


def test_the_vdevice_is_released_only_after_the_model_of_a_failed_run_is_gone(chip):
    """The run's model, bindings and buffers were locals of the call that failed. If the error still carries that frame
    when the session releases the VDevice, the model is alive then and the device resets when it is finally collected
    (docs/INTERFACES.md section 8)."""
    d = HailoDetector(str(chip.hef))
    d.infer([FRAME])
    chip.job_error = RuntimeError("the chip went away mid-run")
    with pytest.raises(RuntimeError, match="went away"):
        d.infer([FRAME])
    assert "release" in chip.calls
    assert chip.models_alive_at_release == 0
    d.close()


def test_a_new_detector_works_after_the_old_one_closed_without_resetting_the_session(chip):
    # B4's rebuild: Pipeline.stop() closes detector A, then a new Pipeline builds detector B in the same process
    a = HailoDetector(str(chip.hef))
    assert a.infer([FRAME]) == [[]]
    a.close()
    b = HailoDetector(str(chip.hef))
    assert b.status()["code"] == "ok"
    assert b.infer([FRAME]) == [[]]
    b.close()


def test_a_refused_model_reports_the_time_of_its_own_next_try(chip, clock, monkeypatch):
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 3.0)
    mod = sys.modules["hailo_platform"]

    def refuse(self, path):
        raise RuntimeError("libhailort failed with error: 98 (HAILO_INVALID_HEF)")

    monkeypatch.setattr(mod.VDevice, "create_infer_model", refuse)
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert s["code"] == "error" and s["retry_in_s"] == 3           # the model's back-off, not the chip's (0)
    clock.now += 1
    assert d.status()["retry_in_s"] == 2
    d.close()


def test_a_model_refused_on_an_open_chip_reports_its_own_next_try(chip, clock, monkeypatch):
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 3.0)
    first = HailoDetector(str(chip.hef))
    assert first.status()["ok"]
    clock.now += 10                                                # the chip's own back-off is long over
    mod = sys.modules["hailo_platform"]

    def refuse(self, path):
        raise RuntimeError("libhailort failed with error: 98 (HAILO_INVALID_HEF)")

    monkeypatch.setattr(mod.VDevice, "create_infer_model", refuse)
    d = HailoDetector(str(chip.hef))
    s = d.status()
    assert s["code"] == "error" and s["retry_in_s"] == 3
    first.close()
    d.close()


def test_the_chip_coming_back_is_logged_once(chip, caplog):
    chip.open_error = _hailo("HAILO_OUT_OF_PHYSICAL_DEVICES")
    d = HailoDetector(str(chip.hef))
    with pytest.raises(RuntimeError):
        d.infer([FRAME])
    chip.open_error = None
    with caplog.at_level("INFO", logger="sayguard.hailo"):
        d.infer([FRAME])
        d.infer([FRAME])
    assert sum("chip is back" in r.getMessage() for r in caplog.records) == 1
    d.close()


def test_the_first_timeouts_log_nothing_and_do_not_end_in_a_chip_is_back(chip, caplog):
    d = HailoDetector(str(chip.hef))
    chip.run_error = HailoRTTimeout("busy")
    with caplog.at_level("INFO", logger="sayguard.hailo"):
        with pytest.raises(HailoRTTimeout):
            d.infer([FRAME])                               # one timeout: the session is still ok
        chip.run_error = None
        d.infer([FRAME])
    messages = [r.getMessage() for r in caplog.records if r.name == "sayguard.hailo"]
    assert not any("unavailable" in m or "chip is back" in m for m in messages)
    d.close()


@pytest.mark.parametrize("exc", [OSError("DLL load failed while importing the hailo runtime"),
                                 RuntimeError("the hailo runtime is broken")])
def test_a_hailo_platform_that_breaks_on_import_does_not_fail_the_constructor(chip, monkeypatch, exc):
    from sayguard.detectors import make_detector

    class Broken:
        def __getattr__(self, name):
            raise exc

    monkeypatch.setitem(sys.modules, "hailo_platform", Broken())
    d = HailoDetector(str(chip.hef))                                  # a missing or broken chip stack is a status ...
    s = d.status()
    assert not s["ok"] and s["code"] == "error" and str(exc)[:12] in s["error"]
    with pytest.raises(RuntimeError):
        d.infer([FRAME])                                              # ... and the detector says so when it is used
    d2 = make_detector({"detector": {"backend": "hailo", "hef": str(chip.hef), "conf": 0.35}})
    assert d2.status()["code"] == "error"
    d2.close()
    d.close()


def test_the_same_unavailable_state_is_logged_once(chip, caplog):
    chip.open_error = _hailo("HAILO_OUT_OF_PHYSICAL_DEVICES")
    d = HailoDetector(str(chip.hef))
    with caplog.at_level("WARNING", logger="sayguard.hailo"):
        for _ in range(3):
            with pytest.raises(RuntimeError):
                d.infer([FRAME])
    assert sum("detector unavailable" in r.getMessage() for r in caplog.records) == 1
    d.close()


def test_the_fault_after_the_last_timeout_is_logged_when_it_happens(chip, caplog):
    d = HailoDetector(str(chip.hef))
    chip.run_error = HailoRTTimeout("busy")
    with caplog.at_level("WARNING", logger="sayguard.hailo"):
        for _ in range(hb.MAX_TIMEOUTS - 1):
            with pytest.raises(HailoRTTimeout):
                d.infer([FRAME])
        assert not any("unavailable" in r.getMessage() for r in caplog.records)
        with pytest.raises(HailoRTTimeout):
            d.infer([FRAME])                                          # the last timeout: the session faults now
        assert any("unavailable (fault)" in r.getMessage() for r in caplog.records)
    d.close()


def test_a_missing_wheel_is_logged_as_no_runtime(chip, monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "hailo_platform", None)          # the import raises ImportError
    with caplog.at_level("WARNING", logger="sayguard.hailo"):
        d = HailoDetector(str(chip.hef))
    assert d.status()["code"] == "no_runtime" and not d.status()["ok"]
    assert any("detector unavailable (no_runtime)" in r.getMessage() for r in caplog.records)
    d.close()

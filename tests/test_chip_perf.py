"""sayguard/chip_perf.py: the UGen300's own utilization through the sg_hailo_perf DLL (a fake DLL here). The sampler
starts on the first question, reads only while the chip is open, backs off after a failed reading, stops by itself
when nobody asks and for good at exit, asks a VDevice for its device id once and only under the session's lock, and
never raises into /api/compute."""
from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from sayguard import chip_perf, chip_session, compute_stats
from sayguard.chip_perf import ChipPerf


class FakeDll:
    # made-up values, nothing like a real reading (measured chip numbers are not published)
    def __init__(self, rc=0, nnc=25.0, cpu=30.0, used_kib=128 * 1024, total_kib=1024 * 1024):
        self.rc, self.nnc, self.cpu, self.used, self.total = rc, nnc, cpu, used_kib, total_kib
        self.queries = []
        self.closes = 0
        self.lock = threading.Lock()

    def sg_perf_query(self, device_id, sampling_ms, out):
        with self.lock:
            self.queries.append((device_id, sampling_ms))
        if self.rc == 0:
            p = out._obj               # ctypes.byref(...) keeps the structure it points to
            p.nnc, p.cpu, p.ram_used, p.ram_total, p.dsp = self.nnc, self.cpu, self.used, self.total, -1
        return self.rc

    def sg_perf_close(self):
        with self.lock:
            self.closes += 1


def _until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(chip_perf, "EVERY_S", 0.01)
    monkeypatch.setattr(chip_perf, "MIN_PAUSE_S", 0.01)
    monkeypatch.setattr(chip_perf, "BACKOFF_S", 0.05)
    monkeypatch.setattr(chip_perf, "LOCK_WAIT_S", 0.05)
    chip_perf._forget_device()
    yield
    chip_perf._forget_device()


def test_without_the_dll_nothing_runs():
    perf = ChipPerf(loader=lambda: None, chip_device=lambda: (True, "usb/001:005"))
    r = perf.read()
    assert r["state"] == "not_installed" and "nnc_pct" not in r
    assert perf._thread is None
    assert perf.read()["state"] == "not_installed"          # loads once, never retries


def test_the_sampler_reads_the_chips_numbers_while_asked():
    dll = FakeDll()
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (True, "usb/001:005"))
    try:
        perf.read()
        assert _until(lambda: perf.read().get("state") == "ok")
        r = perf.read()
        assert r["nnc_pct"] == 25.0 and r["cpu_pct"] == 30.0
        assert r["ram_used_mb"] == 128 and r["ram_total_mb"] == 1024
        assert r["fresh"] is True and r["sampling_ms"] == chip_perf.SAMPLE_MS
        assert r["every_s"] == chip_perf.EVERY_S
        assert dll.queries[0] == (b"usb/001:005", chip_perf.SAMPLE_MS)
        assert isinstance(r["read_ms"], int)
        assert _until(lambda: len(dll.queries) >= 3)
        assert dll.closes >= len(dll.queries) - 1             # a version 1 DLL is closed after every reading
    finally:
        perf.stop()


def test_no_reading_while_the_chip_is_not_open_in_sayguard():
    dll = FakeDll()
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (False, None))
    try:
        perf.read()
        assert _until(lambda: perf.read().get("state") == "no_chip")
        assert dll.queries == []
    finally:
        perf.stop()


def test_a_failed_reading_is_reported_and_backs_off():
    dll = FakeDll(rc=8)                    # some HailoRT status
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (True, None))
    try:
        perf.read()
        assert _until(lambda: perf.read().get("state") == "error")
        r = perf.read()
        assert "HailoRT status 8" in r["error"] and "nnc_pct" not in r
        assert dll.queries[0][0] is None
    finally:
        perf.stop()


def test_the_dlls_own_errors_are_not_called_hailort_statuses():
    dll = FakeDll(rc=-1)                   # sg_hailo_perf: a C++ exception
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (True, None))
    try:
        perf.read()
        assert _until(lambda: perf.read().get("state") == "error")
        assert perf.read()["error"] == "sg_hailo_perf error -1"
    finally:
        perf.stop()


def test_the_sampler_stops_by_itself_when_nobody_asks():
    t = [100.0]
    dll = FakeDll()
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (True, None), clock=lambda: t[0])
    perf.read()
    assert _until(lambda: len(dll.queries) >= 1)
    first = perf._thread
    t[0] += chip_perf.IDLE_STOP_S + 1
    assert _until(lambda: not first.is_alive())
    assert perf._thread is None             # cleared under the lock read() takes: the next question starts a new one
    r = perf.read()
    assert r["state"] == "starting" and perf._thread is not None and perf._thread is not first
    perf.stop()


def test_a_question_right_after_the_idle_decision_still_gets_a_sampler():
    # the sampler decides to stop; before it is gone, a question comes: read() must not count on the dying thread
    t = [100.0]
    dll = FakeDll()
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (True, None), clock=lambda: t[0])
    perf.read()
    assert _until(lambda: len(dll.queries) >= 1)
    first = perf._thread
    t[0] += chip_perf.IDLE_STOP_S + 1
    assert _until(lambda: perf._thread is None)
    perf.read()                             # the old thread may still be finishing: a new one starts anyway
    n = len(dll.queries)
    assert _until(lambda: len(dll.queries) > n)
    assert perf._thread is not first
    perf.stop()


def test_stop_is_for_good():
    dll = FakeDll()
    perf = ChipPerf(loader=lambda: dll, chip_device=lambda: (True, None))
    perf.read()
    assert _until(lambda: len(dll.queries) >= 1)
    perf.stop()
    assert not perf._thread.is_alive()
    perf.read()                             # a question after exit began: no new sampler
    assert not perf._thread.is_alive()
    n = len(dll.queries)
    time.sleep(0.1)
    assert len(dll.queries) == n


def test_a_restarted_sampler_forgets_the_old_error():
    dll = FakeDll()
    calls = []

    def chip_device():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("session gone")
        return True, None

    perf = ChipPerf(loader=lambda: dll, chip_device=chip_device)
    try:
        perf.read()
        first = perf._thread
        assert _until(lambda: not first.is_alive())          # not read(): a question would start it again
        assert perf._state == "error" and "session gone" in perf._error
        r = perf.read()                     # the dead sampler is started again, without the old error
        assert r["state"] == "starting" and "error" not in r
    finally:
        perf.stop()


def test_a_broken_loader_is_reported_and_not_retried():
    calls = []

    def loader():
        calls.append(1)
        raise OSError("bad image")

    perf = ChipPerf(loader=loader, chip_device=lambda: (True, None))
    assert perf.read()["state"] == "error" and "bad image" in perf.read()["error"]
    assert len(calls) == 1


class _VDev:
    def __init__(self, ids):
        self.ids = ids
        self.asked = 0

    def get_physical_devices_ids(self):
        self.asked += 1
        return self.ids


def _session(vdev, gen=1, faulted=False):
    return types.SimpleNamespace(_vdevice=vdev, _faulted=faulted, _generation=gen, _lock=threading.RLock(),
                                 _exiting=False, _opening=False, _releasing=0)


def test_the_device_id_is_asked_once_per_vdevice(monkeypatch):
    vd = _VDev(["usb/001:005"])
    s = _session(vd)
    monkeypatch.setattr(chip_session, "_session", s)
    assert chip_perf._chip_device() == (True, "usb/001:005")
    assert chip_perf._chip_device() == (True, "usb/001:005")
    assert vd.asked == 1                                    # the same VDevice: not asked again
    s._generation = 2                                       # the session opened a new VDevice
    s._vdevice = vd2 = _VDev(["usb/001:006"])
    assert chip_perf._chip_device() == (True, "usb/001:006") and vd2.asked == 1


def test_no_chip_while_the_session_is_closed_faulted_or_busy(monkeypatch):
    monkeypatch.setattr(chip_session, "_session", None)
    assert chip_perf._chip_device() == (False, None)
    monkeypatch.setattr(chip_session, "_session", _session(None))
    assert chip_perf._chip_device() == (False, None)
    vd = _VDev(["usb/001:005"])
    monkeypatch.setattr(chip_session, "_session", _session(vd, faulted=True))
    assert chip_perf._chip_device() == (False, None) and vd.asked == 0
    monkeypatch.setattr(chip_session, "_session", _session(_VDev([])))    # no physical device: never "any device"
    assert chip_perf._chip_device() == (False, None)
    s = _session(vd)
    monkeypatch.setattr(chip_session, "_session", s)
    held = threading.Event()
    done = threading.Event()

    def hold():                                             # the session is busy (releasing the VDevice, say)
        with s._lock:
            held.set()
            done.wait(2.0)

    t = threading.Thread(target=hold)
    t.start()
    try:
        assert held.wait(2.0)
        assert chip_perf._chip_device() == (False, None) and vd.asked == 0
    finally:
        done.set()
        t.join()
    assert chip_perf._chip_device() == (True, "usb/001:005")


def test_a_known_device_id_still_waits_for_the_session(monkeypatch):
    # the id is cached, but every reading still looks at the session under its lock: none while a model is freed
    # (a model freed while another job was on the UGen300 hung both), the chip is opened, or SayGuard exits
    vd = _VDev(["usb/001:005"])
    s = _session(vd)
    monkeypatch.setattr(chip_session, "_session", s)
    assert chip_perf._chip_device() == (True, "usb/001:005") and vd.asked == 1
    for flag, busy in (("_releasing", 1), ("_opening", True), ("_exiting", True)):
        setattr(s, flag, busy)
        assert chip_perf._chip_device() == (False, None), flag
        setattr(s, flag, type(busy)())
    assert chip_perf._chip_device() == (True, "usb/001:005") and vd.asked == 1    # not asked again
    held, done = threading.Event(), threading.Event()

    def hold():                                             # releasing the VDevice: the session holds its lock
        with s._lock:
            held.set()
            done.wait(2.0)

    t = threading.Thread(target=hold)
    t.start()
    try:
        assert held.wait(2.0)
        assert chip_perf._chip_device() == (False, None)
    finally:
        done.set()
        t.join()


def test_another_session_is_asked_again_even_at_the_same_generation(monkeypatch):
    vd = _VDev(["usb/001:005"])
    monkeypatch.setattr(chip_session, "_session", _session(vd, gen=1))
    assert chip_perf._chip_device() == (True, "usb/001:005")
    vd2 = _VDev(["usb/002:003"])
    monkeypatch.setattr(chip_session, "_session", _session(vd2, gen=1))   # a new session counts from 1 again
    assert chip_perf._chip_device() == (True, "usb/002:003") and vd2.asked == 1


def test_a_sampler_that_died_is_cleared_for_the_next_question():
    dll = FakeDll()

    def chip_device():
        raise RuntimeError("boom")

    perf = ChipPerf(loader=lambda: dll, chip_device=chip_device)
    try:
        perf.read()
        assert _until(lambda: perf._thread is None)       # cleared under the lock, like an idle stop
        assert perf._state == "error"
    finally:
        perf.stop()


def test_the_real_chip_session_has_what_the_sampler_looks_at(monkeypatch, tmp_path):
    # the fakes above copy ChipSession's attributes; this runs the sampler's check against a real session
    asked = []

    class VDevice:
        def __init__(self, params):
            pass

        def release(self):
            pass

        def get_physical_devices_ids(self):
            asked.append(1)
            return ["usb/001:005"]

        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

    mod = types.SimpleNamespace(VDevice=VDevice, HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1),
                                FormatType=types.SimpleNamespace(FLOAT32=1))
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    chip_session._reset_session()
    try:
        assert chip_perf._chip_device() == (False, None)              # no session yet
        session = chip_session.get_session()
        assert chip_perf._chip_device() == (False, None)              # the chip is not open
        h = session.attach("detector", lambda vd: "model", lambda built: None)
        with h.use():
            assert chip_perf._chip_device() == (True, "usb/001:005")
            assert chip_perf._chip_device() == (True, "usb/001:005") and len(asked) == 1
            session._releasing += 1                                  # what _quiet() does while a model is freed
            try:
                assert chip_perf._chip_device() == (False, None)
            finally:
                session._releasing -= 1
        h.close()
    finally:
        chip_session._reset_session()


def test_a_failed_reading_forgets_the_device_id(monkeypatch):
    vd = _VDev(["usb/001:005"])
    monkeypatch.setattr(chip_session, "_session", _session(vd))
    dll = FakeDll(rc=74)                   # e.g. the chip was re-plugged under another id
    perf = ChipPerf(loader=lambda: dll)
    try:
        perf.read()
        assert _until(lambda: len(dll.queries) >= 2)
        assert vd.asked >= 2                                # asked again after each failure
    finally:
        perf.stop()


def test_compute_snapshot_carries_the_chips_reading(monkeypatch):
    class Stub:
        def read(self):
            return {"state": "ok", "nnc_pct": 25.0}

    monkeypatch.setattr(chip_perf, "CHIP_PERF", Stub())
    assert compute_stats.snapshot(chip_perf=True)["chip_perf"] == {"state": "ok", "nnc_pct": 25.0}
    # a plain question never touches the chip
    assert compute_stats.snapshot()["chip_perf"] == {"state": "not_requested"}

    class Broken:
        def read(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(chip_perf, "CHIP_PERF", Broken())
    assert compute_stats.snapshot()["chip_perf"] == {"state": "not_requested"}
    s = compute_stats.snapshot(chip_perf=True)
    assert s["chip_perf"] is None and "boom" in s["chip_perf_error"]


def test_the_dll_is_looked_for_next_to_the_package_or_where_the_environment_says(tmp_path, monkeypatch):
    monkeypatch.delenv("SAYGUARD_CHIP_PERF_DLL", raising=False)
    assert chip_perf.dll_path() is None or chip_perf.dll_path().name == chip_perf.DLL_NAME
    f = tmp_path / "x.dll"
    f.write_bytes(b"MZ")
    monkeypatch.setenv("SAYGUARD_CHIP_PERF_DLL", str(f))
    assert chip_perf.dll_path() == f
    monkeypatch.setenv("SAYGUARD_CHIP_PERF_DLL", str(tmp_path / "missing.dll"))
    assert chip_perf.dll_path() is None

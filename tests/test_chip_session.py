"""Unit tests for ChipSession (sayguard/chip_session.py) using fake hailo_platform.

Covers:
1. Two fake models sharing one VDevice.
2. Simulated disconnect causing both models to reopen.
3. Strict release order (handle releases -> gc.collect -> vdevice.release -> chiplock.release) with zero shutdown calls.
4. Reference counting releasing VDevice only when count reaches zero.
5. Idempotent handle.close().
6. Build in progress keeping VDevice open.
7. session.status() fields, active tracking, and generating property.
8. Invalid user rejection.
9. One model build failing while other models continue working.
10. handle.use() after close raising ChipUnavailable("loading", "closed", 2).
11. group_id propagation to VDevice.
"""
from __future__ import annotations

import gc
import os
import sys
import threading
import time
import types
import weakref
from unittest.mock import MagicMock

import pytest

from sayguard import codes
from sayguard.chip_session import (
    ChipBusy,
    ChipRunError,
    ChipSession,
    ChipUnavailable,
    _reset_session,
    get_session,
)


def _until(cond, timeout=5.0):
    """Poll `cond` until it holds or `timeout` passes: a sync point that does not depend on how loaded the CPU is."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


@pytest.fixture
def fake_hailo(monkeypatch, tmp_path):
    calls = []
    instances = []

    class FakeVDevice:
        open_count = 0

        def __init__(self, params):
            FakeVDevice.open_count += 1
            calls.append("open")
            instances.append(self)
            self.params = params
            self.released = False

        def release(self):
            calls.append("vdevice_release")
            self.released = True

        def shutdown(self):          # never to be called: docs/UGEN300.md
            calls.append("shutdown")

        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

    mod = types.SimpleNamespace(
        VDevice=FakeVDevice,
        HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1),
        FormatType=types.SimpleNamespace(FLOAT32=1),
    )
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)

    FakeVDevice.calls = calls
    FakeVDevice.instances = instances
    _reset_session()
    yield FakeVDevice
    session = chip_session._session
    leaked = sorted(h.user for h in session._handles) if session is not None else []
    _reset_session()
    assert not leaked, f"the test left chip handles open: {leaked} (close every handle it attaches)"


def test_two_models_share_one_vdevice(fake_hailo):
    session = get_session()

    def build_det(vdevice):
        return ("detector_model", types.SimpleNamespace(__exit__=lambda *a: fake_hailo.calls.append("det_exit")))

    def build_ver(vdevice):
        return ("verifier_model", types.SimpleNamespace(__exit__=lambda *a: fake_hailo.calls.append("ver_exit")))

    def release_det(built):
        built[1].__exit__(None, None, None)

    def release_ver(built):
        built[1].__exit__(None, None, None)

    h1 = session.attach("detector", build_det, release_det)
    h2 = session.attach("verifier", build_ver, release_ver)

    assert fake_hailo.open_count == 1
    assert fake_hailo.calls.count("open") == 1

    with h1.use() as m1:
        assert m1[0] == "detector_model"

    with h2.use() as m2:
        assert m2[0] == "verifier_model"

    h1.close()
    h2.close()


def test_disconnect_reopens_both_models(fake_hailo):
    session = get_session()

    build1_count = 0
    build2_count = 0

    def build_det(vdevice):
        nonlocal build1_count
        build1_count += 1
        return (f"detector_{build1_count}", types.SimpleNamespace(__exit__=lambda *a: fake_hailo.calls.append("det_exit")))

    def build_ver(vdevice):
        nonlocal build2_count
        build2_count += 1
        return (f"verifier_{build2_count}", types.SimpleNamespace(__exit__=lambda *a: fake_hailo.calls.append("ver_exit")))

    def release_det(built):
        built[1].__exit__(None, None, None)

    def release_ver(built):
        built[1].__exit__(None, None, None)

    h1 = session.attach("detector", build_det, release_det)
    h2 = session.attach("verifier", build_ver, release_ver)

    assert fake_hailo.open_count == 1
    assert build1_count == 1
    assert build2_count == 1

    # Simulate chip fault during run
    h1.failed(RuntimeError("HAILO_LIBUSB_FAILURE"))

    # Status shows fault
    assert session._faulted is True
    assert session.status()["code"] == codes.FAULT

    # Both models should be reopened and rebuilt on next use
    with h2.use() as m2:
        assert m2[0] == "verifier_2"

    assert fake_hailo.open_count == 2
    assert build1_count == 2
    assert build2_count == 2
    # the fault dropped the old models, then the old VDevice, before the new one was opened
    calls = fake_hailo.calls
    assert calls.index("det_exit") < calls.index("vdevice_release") and calls.index("ver_exit") < calls.index("vdevice_release")
    assert calls.index("vdevice_release") < len(calls) - 1 - calls[::-1].index("open")

    with h1.use() as m1:
        assert m1[0] == "detector_2"

    h1.close()
    h2.close()


def test_release_order_and_no_shutdown(fake_hailo):
    session = get_session()

    def build_det(vdevice):
        return ("det", types.SimpleNamespace(__exit__=lambda *a: fake_hailo.calls.append("det_exit")))

    def build_ver(vdevice):
        return ("ver", types.SimpleNamespace(__exit__=lambda *a: fake_hailo.calls.append("ver_exit")))

    def release_det(built):
        built[1].__exit__(None, None, None)

    def release_ver(built):
        built[1].__exit__(None, None, None)

    h1 = session.attach("detector", build_det, release_det)
    h2 = session.attach("verifier", build_ver, release_ver)

    h1.close()
    h2.close()

    # Check release order: both models exit BEFORE vdevice_release
    calls = fake_hailo.calls
    assert "det_exit" in calls
    assert "ver_exit" in calls
    assert "vdevice_release" in calls
    assert calls.index("det_exit") < calls.index("vdevice_release")
    assert calls.index("ver_exit") < calls.index("vdevice_release")

    # Strictly forbidden
    assert "shutdown" not in calls
    assert not any("shutdown" in c for c in calls)


def test_refcount_zero_releases_chip(fake_hailo):
    session = get_session()

    h1 = session.attach("detector", lambda vd: "m1", lambda b: fake_hailo.calls.append("m1_rel"))
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: fake_hailo.calls.append("m2_rel"))

    assert fake_hailo.calls.count("open") == 1
    assert "vdevice_release" not in fake_hailo.calls

    # Closing h1 must not release VDevice
    h1.close()
    assert "m1_rel" in fake_hailo.calls
    assert "vdevice_release" not in fake_hailo.calls

    # Closing h2 brings refcount to zero, releasing VDevice
    h2.close()
    assert "m2_rel" in fake_hailo.calls
    assert "vdevice_release" in fake_hailo.calls


def test_idempotent_close(fake_hailo):
    session = get_session()

    h = session.attach("detector", lambda vd: "m", lambda b: fake_hailo.calls.append("m_rel"))
    h.close()
    assert fake_hailo.calls.count("vdevice_release") == 1

    # Second close must be a no-op
    h.close()
    assert fake_hailo.calls.count("vdevice_release") == 1


def test_build_in_progress_keeps_vdevice_open(fake_hailo):
    session = get_session()

    build_started = threading.Event()
    build_resume = threading.Event()

    def slow_build(vd):
        build_started.set()
        build_resume.wait(timeout=5)
        return "slow_model"

    h1 = session.attach("detector", lambda vd: "m1", lambda b: fake_hailo.calls.append("m1_rel"))

    slow_thread = threading.Thread(target=lambda: session.attach("verifier", slow_build, lambda b: None), daemon=True)
    slow_thread.start()

    assert build_started.wait(timeout=5)

    # h1 is closed while slow_build is still running
    h1.close()
    # VDevice must remain open!
    assert "vdevice_release" not in fake_hailo.calls

    # Resume and finish slow build
    build_resume.set()
    slow_thread.join(timeout=5)

    # VDevice is still open
    assert "vdevice_release" not in fake_hailo.calls

    # Close the remaining handle
    for h in list(session._handles):
        h.close()

    assert "vdevice_release" in fake_hailo.calls


def test_session_status_fields_and_generating(fake_hailo):
    session = get_session()

    # Initial status: no handles
    s = session.status()
    assert s["code"] == codes.DISABLED
    assert s["owner"] == "none"                             # the lock file (the test's own) is not held
    assert s["holder"] is None
    assert s["users"] == []
    assert s["active"] == []
    assert s["generating"] is False

    h_det = session.attach("detector", lambda vd: "det", lambda b: None)
    h_ver = session.attach("verifier", lambda vd: "ver", lambda b: None)

    s = session.status()
    assert s["code"] == codes.OK
    assert s["owner"] == "self"
    assert s["users"] == ["detector", "verifier"]
    assert s["active"] == []
    assert s["generating"] is False

    # Detector running -> active, but generating is False
    with h_det.use():
        s = session.status()
        assert s["active"] == ["detector"]
        assert s["generating"] is False

    # Attach LLM -> active inside use() sets generating to True
    h_llm = session.attach("llm", lambda vd: "llm", lambda b: None)
    with h_llm.use():
        s = session.status()
        assert "llm" in s["active"]
        assert s["generating"] is True

    # ASR running -> generating is True
    h_asr = session.attach("asr", lambda vd: "asr", lambda b: None)
    with h_asr.use():
        s = session.status()
        assert "asr" in s["active"]
        assert s["generating"] is True

    h_det.close()
    h_ver.close()
    h_llm.close()
    h_asr.close()


def test_invalid_user_raises(fake_hailo):
    session = get_session()
    with pytest.raises(ValueError, match="Invalid user"):
        session.attach("robot", lambda vd: None, lambda b: None)


def test_one_model_build_fails_others_work(fake_hailo):
    session = get_session()

    def failing_build(vd):
        raise FileNotFoundError("hef missing")

    h_bad = session.attach("verifier", failing_build, lambda b: None)
    h_good = session.attach("detector", lambda vd: "good_model", lambda b: None)

    assert fake_hailo.calls.count("open") == 1

    # Good handle works fine
    with h_good.use() as m:
        assert m == "good_model"

    # Bad handle raises ChipUnavailable on use()
    with pytest.raises(ChipUnavailable) as exc_info:
        with h_bad.use():
            pass
    assert exc_info.value.code == codes.NO_MODEL

    h_bad.close()
    h_good.close()


def test_closed_handle_raises_loading_closed_2(fake_hailo):
    session = get_session()

    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.close()

    with pytest.raises(ChipUnavailable) as exc_info:
        with h.use():
            pass
    assert exc_info.value.code == codes.LOADING
    assert exc_info.value.message == "closed"
    assert exc_info.value.retry_in_s == 2


def test_group_id_propagated(fake_hailo):
    session = get_session(group_id="custom_hailo_group")
    h = session.attach("detector", lambda vd: "m", lambda b: None)

    instance = fake_hailo.instances[0]
    assert getattr(instance.params, "group_id", None) == "custom_hailo_group"
    h.close()


def test_unknown_owner_when_lock_unusable(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "_get_holder", lambda: {"unusable": True, "what": "permission denied"})
    session = get_session()
    st = session.status()
    assert st["code"] == codes.DISABLED
    assert st["owner"] == "unknown"
    assert st["holder"] is None


def test_wait_ready_does_not_block_concurrent_status(fake_hailo):
    session = get_session()
    status_read = []

    def reader():
        for _ in range(5):
            st = session.status()
            status_read.append(st["code"])
            time.sleep(0.01)

    t = threading.Thread(target=reader)
    t.start()
    session.wait_ready(0.1)
    t.join(timeout=2.0)
    assert len(status_read) == 5


def test_concurrent_use_and_fault_injection(fake_hailo):
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: None)

    errors = []
    stop_event = threading.Event()

    def worker(handle):
        while not stop_event.is_set():
            try:
                with handle.use(timeout_s=0.5) as m:
                    time.sleep(0.005)
            except (ChipUnavailable, TimeoutError):
                pass
            except Exception as e:
                errors.append(e)

    threads = [
        threading.Thread(target=worker, args=(h1,)),
        threading.Thread(target=worker, args=(h1,)),
        threading.Thread(target=worker, args=(h2,)),
    ]
    for t in threads:
        t.start()

    time.sleep(0.05)
    # Inject fault from detector
    h1.failed(RuntimeError("Simulated chip bus glitch"))
    time.sleep(0.05)

    stop_event.set()
    for t in threads:
        t.join(timeout=3.0)
    assert not any(t.is_alive() for t in threads)

    assert errors == []
    h1.close()
    h2.close()


def test_handle_build_retry_on_use_when_vdevice_healthy(fake_hailo):
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    assert h1._built == "m1"

    attempt = 0

    def flaky_build(vd):
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            raise RuntimeError("transient I/O error during weights mapping")
        return "m2"

    h2 = session.attach("verifier", flaky_build, lambda b: None)
    assert h2._built is None
    assert h2._build_st.code == codes.ERROR

    with h2.use() as m2:
        assert m2 == "m2"
    assert h2._built == "m2"
    assert h2._build_st.code == codes.OK

    h1.close()
    h2.close()


def test_the_chip_lock_is_held_while_attached_and_free_after_the_last_close(fake_hailo):
    from sayguard.chiplock import holder

    assert holder() is None
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: None)
    assert holder() is not None
    h1.close()
    assert holder() is not None                    # one reference is left
    h2.close()
    assert holder() is None


# ---- close during a run, back-off, exit, release-order evidence, gaps ----

def test_close_during_a_run_waits_then_releases_when_the_run_ends(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "CLOSE_WAIT_S", 0.2)
    session = get_session()
    released = []
    h = session.attach("detector", lambda vd: "m", lambda b: released.append(b))
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h.use():
            inside.set()
            leave.wait(5)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    t0 = time.monotonic()
    h.close()                                        # gives up after CLOSE_WAIT_S, does not hang
    assert time.monotonic() - t0 < 2
    assert released == []                            # the model is not pulled from the running job
    assert "vdevice_release" not in fake_hailo.calls
    with pytest.raises(ChipUnavailable) as ei:       # no new run
        with h.use():
            pass
    assert ei.value.message == "closed"
    leave.set()
    t.join(5)
    assert released == ["m"]                         # the run released it when it ended
    assert fake_hailo.calls.count("vdevice_release") == 1


def test_attach_honours_the_reopen_backoff(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 1000.0)
    attempts = []

    class Failing:
        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

        def __init__(self, params):
            attempts.append(1)
            raise OSError("HAILO_LIBUSB_FAILURE")

    monkeypatch.setattr(sys.modules["hailo_platform"], "VDevice", Failing)
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m", lambda b: None)
    h2 = session.attach("verifier", lambda vd: "m", lambda b: None)
    assert len(attempts) == 1                        # the second attach did not hammer the chip
    h1.close()
    h2.close()


def test_status_is_not_blocked_by_a_long_session_lock(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "STATUS_WAIT_S", 0.05)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    first = session.status()
    held, leave = threading.Event(), threading.Event()

    def hold():
        with session._lock:
            held.set()
            leave.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    assert held.wait(2)
    t0 = time.monotonic()
    st = session.status()                            # must answer although a slow open holds the lock
    assert 0.04 <= time.monotonic() - t0 < 1.5       # after its (short) wait, not at once and not for ever
    assert st["code"] == first["code"]
    leave.set()
    t.join(5)
    h.close()


def test_atexit_releases_in_the_usual_order_and_never_shuts_down(fake_hailo):
    from sayguard import chip_session
    from sayguard.chiplock import holder
    session = get_session()
    forgotten = [session.attach("detector", lambda vd: "m1", lambda b: fake_hailo.calls.append("m1_rel")),
                 session.attach("verifier", lambda vd: "m2", lambda b: fake_hailo.calls.append("m2_rel"))]
    chip_session._release_at_exit()                  # handles that nobody closed
    calls = fake_hailo.calls
    assert calls.index("m1_rel") < calls.index("vdevice_release")
    assert calls.index("m2_rel") < calls.index("vdevice_release")
    assert "shutdown" not in calls
    assert holder() is None
    chip_session._release_at_exit()                  # and again: harmless
    for h in forgotten:
        h.close()


def test_vdevice_is_opened_round_robin(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    assert fake_hailo.instances[0].params.scheduling_algorithm == 1      # HailoSchedulingAlgorithm.ROUND_ROBIN
    h.close()


def test_the_chip_lock_is_released_explicitly_not_by_garbage_collection(fake_hailo, monkeypatch):
    from sayguard import chip_session
    from sayguard.chiplock import holder
    made = []

    class Tracked(chip_session.ChipLock):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.release_calls = 0
            made.append(self)

        def release(self):
            self.release_calls += 1
            super().release()

    monkeypatch.setattr(chip_session, "ChipLock", Tracked)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.close()
    assert made and made[0].release_calls >= 1       # `made` keeps it alive: only an explicit release frees it
    assert holder() is None


def test_gc_runs_after_the_handles_are_released_and_before_the_vdevice(fake_hailo, monkeypatch):
    from sayguard import chip_session
    real = chip_session.gc.collect

    def spy(*a, **k):
        fake_hailo.calls.append("gc")
        return real(*a, **k)

    monkeypatch.setattr(chip_session.gc, "collect", spy)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: fake_hailo.calls.append("m_rel"))
    h.close()
    c = fake_hailo.calls
    assert c.index("m_rel") < c.index("gc") < c.index("vdevice_release")


def test_hailo_platform_missing_is_no_runtime_and_not_retried(fake_hailo, monkeypatch):
    monkeypatch.setitem(sys.modules, "hailo_platform", None)         # `import hailo_platform` raises ImportError
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    assert session.status()["code"] == codes.NO_RUNTIME
    with pytest.raises(ChipUnavailable) as ei:
        with h.use():
            pass
    assert ei.value.code == codes.NO_RUNTIME
    assert fake_hailo.open_count == 0
    h.close()


def test_a_model_that_fails_to_build_on_reopen_does_not_take_the_others_down(fake_hailo):
    session = get_session()
    builds = {"ver": 0}

    def build_ver(vd):
        builds["ver"] += 1
        if builds["ver"] >= 2:
            raise FileNotFoundError("hef missing")
        return "ver"

    h_det = session.attach("detector", lambda vd: "det", lambda b: None)
    h_ver = session.attach("verifier", build_ver, lambda b: None)
    h_det.failed(RuntimeError("HAILO_LIBUSB_FAILURE"))
    with h_det.use() as m:                           # reopened; the verifier's rebuild fails on its own
        assert m == "det"
    with pytest.raises(ChipUnavailable) as ei:
        with h_ver.use():
            pass
    assert ei.value.code == codes.NO_MODEL
    h_det.close()
    h_ver.close()


def test_a_second_use_times_out_while_the_first_run_holds_the_handle(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h.use():
            inside.set()
            leave.wait(5)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    with pytest.raises(TimeoutError):
        with h.use(timeout_s=0.05):
            pass
    leave.set()
    t.join(5)
    h.close()


def test_the_chip_lock_held_by_another_process_is_busy_with_the_holder(fake_hailo, monkeypatch):
    from sayguard import chip_session
    since = time.time() - 60
    monkeypatch.setattr(chip_session.ChipLock, "acquire", lambda self, *a, **k: False)
    monkeypatch.setattr(chip_session, "_chiplock_holder",
                        lambda: {"pid": 4242, "label": "other", "since": since})
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    s = session.status()
    assert s["code"] == codes.BUSY
    assert s["owner"] == "other"                            # docs/INTERFACES.md section 7: C4 shows who has the chip
    assert s["holder"] == {"since": since}                  # the time only: never who, never the command
    assert fake_hailo.open_count == 0
    with pytest.raises(ChipUnavailable) as ei:
        with h.use():
            pass
    assert ei.value.code == codes.BUSY
    assert ei.value.holder == {"since": since}
    h.close()


def test_an_unplugged_chip_belongs_to_nobody(fake_hailo, monkeypatch):
    def unplugged(self, params):
        raise RuntimeError("libhailort failed with error: 74 (HAILO_OUT_OF_PHYSICAL_DEVICES)")

    monkeypatch.setattr(fake_hailo, "__init__", unplugged)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    s = session.status()
    assert s["code"] == codes.UNPLUGGED
    assert s["owner"] == "none" and s["holder"] is None
    h.close()


def test_a_run_that_went_through_ends_a_series_of_timeouts(fake_hailo):
    from sayguard import chip_session

    class HailoRTTimeout(Exception):
        pass

    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    for _ in range(chip_session.MAX_TIMEOUTS - 1):
        h.failed(HailoRTTimeout("job"))
    with h.use():
        pass                                                # a run that went through: the count starts again
    for _ in range(chip_session.MAX_TIMEOUTS - 1):
        h.failed(HailoRTTimeout("job"))
    assert session.status()["code"] == codes.OK
    assert fake_hailo.open_count == 1                       # never dropped and opened again
    h.close()


def test_timeouts_before_a_reopen_are_not_counted_after_it(fake_hailo):
    from sayguard import chip_session

    class HailoRTTimeout(Exception):
        pass

    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: None)
    for _ in range(chip_session.MAX_TIMEOUTS - 1):
        h1.failed(HailoRTTimeout("job"))
    h2.failed(RuntimeError("stream failed"))                # a fault of another model: the session is dropped
    with h2.use():
        pass                                                # and opened again
    assert fake_hailo.open_count == 2
    h1.failed(HailoRTTimeout("job"))                        # the first timeout on the new VDevice
    assert session.status()["code"] == codes.OK
    with h1.use():
        pass
    assert fake_hailo.open_count == 2
    h1.close()
    h2.close()


def test_the_release_at_exit_waits_for_a_run_that_is_going(fake_hailo):
    from sayguard import chip_session

    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: fake_hailo.calls.append("rel"))
    inside = threading.Event()
    seen = []

    def run():
        with h.use():
            inside.set()
            time.sleep(0.3)         # time enough for a release that does not wait to happen under this run
            seen.append("rel" in fake_hailo.calls)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(5)
    chip_session._release_at_exit()
    t.join(5)
    assert not t.is_alive()
    assert seen == [False]                                  # the model was not released under the run
    assert fake_hailo.calls.index("rel") < fake_hailo.calls.index("vdevice_release")
    h.close()


# ---- reuse after the last close, device errors while building, locking ----

def test_a_session_is_usable_again_after_its_last_handle_closed(fake_hailo):
    # B4 rebuilds the Pipeline: the old detector closes, a new one attaches to the same (process-wide) session
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    h1.close()
    assert session.status()["code"] == codes.DISABLED
    h2 = session.attach("detector", lambda vd: "m2", lambda b: None)
    with h2.use() as m:
        assert m == "m2"
    assert session.status()["code"] == codes.OK
    assert fake_hailo.open_count == 2
    h2.close()
    h3 = session.attach("verifier", lambda vd: "m3", lambda b: None)     # and again
    with h3.use() as m:
        assert m == "m3"
    h3.close()


def test_a_device_error_while_building_drops_the_vdevice_and_the_next_use_reopens_it(fake_hailo):
    session = get_session()
    builds = []

    def build(vd):
        builds.append(1)
        if len(builds) == 1:
            raise RuntimeError("libhailort failed with error: 2 (HAILO_OUT_OF_PHYSICAL_DEVICES)")
        return "m"

    h = session.attach("detector", build, lambda b: None)
    assert "vdevice_release" in fake_hailo.calls                 # the broken VDevice is let go ...
    assert session.status()["code"] == codes.UNPLUGGED           # ... and the session says so, not "ok"
    with h.use() as m:                                           # the next use opens it again and rebuilds
        assert m == "m"
    assert fake_hailo.open_count == 2
    assert session.status()["code"] == codes.OK
    h.close()


def test_a_model_the_chip_refuses_is_not_rebuilt_on_every_use(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 1000.0)
    session = get_session()
    builds = []

    def build(vd):
        builds.append(1)
        raise RuntimeError("the HEF is refused (HAILO_INVALID_HEF)")

    h = session.attach("detector", build, lambda b: None)
    for _ in range(5):
        with pytest.raises(ChipUnavailable) as ei:
            with h.use():
                pass
        assert ei.value.code == codes.ERROR
    assert len(builds) == 1                                       # the HEF is not loaded again for every frame
    h._next_build = 0.0                                           # the back-off is over: one more try
    with pytest.raises(ChipUnavailable):
        with h.use():
            pass
    assert len(builds) == 2
    h.close()


def test_a_slow_model_build_does_not_block_a_ready_handle_or_its_close_or_status(fake_hailo):
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    started, resume = threading.Event(), threading.Event()

    def slow(vd):
        started.set()
        resume.wait(10)
        return "m2"

    result = {}
    t = threading.Thread(target=lambda: result.setdefault("h", session.attach("verifier", slow, lambda b: None)))
    t.start()
    assert started.wait(2)
    t0 = time.monotonic()
    with h1.use() as m:                    # a ready handle keeps running while another model loads
        assert m == "m1"
    assert session.status()["code"] == codes.OK
    h1.close()                             # Pipeline.stop() is not held up either
    assert time.monotonic() - t0 < 2
    assert "vdevice_release" not in fake_hailo.calls     # the loading handle still needs the VDevice
    resume.set()
    t.join(5)
    result["h"].close()
    assert "vdevice_release" in fake_hailo.calls


def test_a_slow_vdevice_open_does_not_block_status(fake_hailo, monkeypatch):
    started, resume = threading.Event(), threading.Event()
    orig = fake_hailo.__init__

    def slow_init(self, params):
        started.set()
        resume.wait(10)
        orig(self, params)

    monkeypatch.setattr(fake_hailo, "__init__", slow_init)
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "STATUS_WAIT_S", 4.0)   # a held lock would show as 4 s, not as a slow machine
    session = get_session()
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("h", session.attach("detector", lambda vd: "m", lambda b: None)))
    t.start()
    assert started.wait(2)
    t0 = time.monotonic()
    st = session.status()
    assert time.monotonic() - t0 < 2.0                    # the session lock is free while the USB device opens
    assert st["code"] == codes.DISABLED or st["code"] == codes.LOADING or st["code"] == codes.OK
    resume.set()
    t.join(5)
    result["h"].close()


def test_a_fault_while_a_run_is_starting_cannot_hand_over_a_released_model(fake_hailo):
    session = get_session()
    released = []
    h = session.attach("detector", lambda vd: object(), lambda b: released.append(b))
    real_mark = session._mark_active
    fault = {}

    def mark(user, active):
        if active and "t" not in fault:
            # a fault from another thread arrives exactly between "the model is ready" and "the run is active"
            fault["t"] = threading.Thread(target=lambda: session._handle_fault(RuntimeError("boom"), user="detector"))
            fault["t"].start()
            time.sleep(0.3)
        real_mark(user, active)

    session._mark_active = mark
    with h.use() as m:
        assert m is not None and m not in released     # the run owns the model; the fault waits for it
    fault["t"].join(10)
    assert len(released) == 1                          # the model was released after the run ended
    h.close()


def test_a_fault_waits_for_a_run_that_is_still_going(fake_hailo):
    session = get_session()
    released = []
    h1 = session.attach("detector", lambda vd: "m1", lambda b: released.append("m1"))
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: released.append("m2"))
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h1.use():
            inside.set()
            leave.wait(10)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    f = threading.Thread(target=lambda: h2.failed(RuntimeError("boom")))
    f.start()
    time.sleep(0.4)
    assert released == []                              # nothing is pulled from under the run that is going
    assert "vdevice_release" not in fake_hailo.calls
    leave.set()
    t.join(5)
    f.join(10)
    assert sorted(released) == ["m1", "m2"]
    assert fake_hailo.calls.count("vdevice_release") == 1
    h1.close()
    h2.close()


def test_closing_one_model_waits_for_the_other_models_run_and_no_run_starts_meanwhile(fake_hailo):
    # A10 on the UGen300: the verifier's model, freed by Pipeline.stop() while a detector job was on the chip, hung both
    session = get_session()
    order = []
    h1 = session.attach("detector", lambda vd: "m1", lambda b: order.append("m1 released"))
    h2 = session.attach("verifier", lambda vd: "m2",
                        lambda b: order.append(f"m2 released, running {sorted(session._active)}"))
    h3 = session.attach("llm", lambda vd: "m3", lambda b: order.append("m3 released"))
    inside, leave = threading.Event(), threading.Event()

    def detector_run():
        with h1.use():
            inside.set()
            leave.wait(10)
        order.append("detector run over")

    def llm_run():
        h3.run(lambda m: order.append("llm run"))

    t = threading.Thread(target=detector_run)
    t.start()
    assert inside.wait(2)
    c = threading.Thread(target=h2.close)
    c.start()
    assert _until(lambda: session._releasing == 1)
    s = threading.Thread(target=llm_run)
    s.start()
    time.sleep(0.3)
    assert order == []                          # m2 is not freed under the detector's job, and no llm job starts
    leave.set()
    for x in (t, c, s):
        x.join(5)
        assert not x.is_alive()
    assert order == ["detector run over", "m2 released, running []", "llm run"]
    assert "vdevice_release" not in fake_hailo.calls
    h1.close()
    h3.close()


def test_closing_one_model_gives_up_waiting_for_a_run_that_does_not_end(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "CLOSE_WAIT_S", 0.3)
    session = get_session()
    released = []
    h1 = session.attach("detector", lambda vd: "m1", lambda b: released.append("m1"))
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: released.append("m2"))
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h1.use():
            inside.set()
            leave.wait(10)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    t0 = time.monotonic()
    h2.close()                                  # a stop does not hang on a job that never ends
    assert time.monotonic() - t0 < 3
    assert released == ["m2"]
    assert session._releasing == 0
    leave.set()
    t.join(5)
    h1.close()


def test_status_users_leave_out_a_handle_that_is_closed_but_still_running(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "CLOSE_WAIT_S", 0.1)
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m", lambda b: None)
    h2 = session.attach("verifier", lambda vd: "m", lambda b: None)
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h1.use():
            inside.set()
            leave.wait(10)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    h1.close()                                         # gives up waiting: closed, but the run still holds it
    assert h1 in session._handles
    assert session.status()["users"] == ["verifier"]
    leave.set()
    t.join(5)
    h2.close()


def test_the_loading_window_starts_again_for_the_first_handle_of_a_new_pipeline(fake_hailo, monkeypatch):
    from sayguard import chip_session
    clk = [1000.0]
    monkeypatch.setattr(chip_session, "_time", types.SimpleNamespace(
        monotonic=lambda: clk[0], time=lambda: clk[0], strftime=time.strftime, localtime=time.localtime))
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m", lambda b: None)
    h1.close()
    clk[0] += 10_000                                   # long after the window of the first pipeline
    err = OSError("libhailort failed with error: 98 (HAILO_LIBUSB_FAILURE)")

    class Failing:
        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

        def __init__(self, params):
            raise err

    monkeypatch.setattr(sys.modules["hailo_platform"], "VDevice", Failing)
    h2 = session.attach("detector", lambda vd: "m", lambda b: None)   # B4's new detector
    assert session.status()["code"] == codes.LOADING                   # not "busy": its own window has just begun
    clk[0] += chip_session.LOADING_WINDOW_S + 1
    assert session.status()["code"] == codes.BUSY
    h2.close()


def test_a_group_id_from_yaml_may_be_a_number_and_a_late_one_is_reported(fake_hailo, caplog):
    session = get_session(7)
    assert session.group_id == "7"
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    assert fake_hailo.instances[0].params.group_id == "7"
    with caplog.at_level("WARNING", logger="sayguard.chip_session"):
        get_session("other")                              # the VDevice is open: too late
    assert any("ignored" in r.getMessage() for r in caplog.records)
    assert session.group_id == "7"
    h.close()


def test_the_release_at_exit_gives_up_on_a_lock_somebody_else_holds(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    held, leave = threading.Event(), threading.Event()

    def hold():
        with session._open_lock:
            held.set()
            leave.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    assert held.wait(2)
    t0 = time.monotonic()
    session._drop(wait_s=0.2)                          # what _release_at_exit does, with a shorter wait
    assert time.monotonic() - t0 < 2
    assert "vdevice_release" not in fake_hailo.calls   # it did not wait for ever and did not tear anything down
    leave.set()
    t.join(5)
    h.close()


# ---- runs that are going, the helper that clears the frame, product timing, exit, small gaps ----

class _Model:
    """A model that can be watched: a weakref says whether it is still alive."""


def test_a_device_error_while_building_waits_for_a_run_that_is_going(fake_hailo):
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: fake_hailo.calls.append("rel_detector"))
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h1.use():
            inside.set()
            leave.wait(10)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)

    def bad_build(vd):
        raise RuntimeError("libhailort failed with error: 2 (HAILO_OUT_OF_PHYSICAL_DEVICES)")

    a = threading.Thread(target=lambda: session.attach("verifier", bad_build, lambda b: None))
    a.start()
    time.sleep(0.4)
    assert "rel_detector" not in fake_hailo.calls          # the detector's run is not robbed of its model
    assert "vdevice_release" not in fake_hailo.calls
    leave.set()
    t.join(5)
    a.join(10)
    c = fake_hailo.calls
    assert c.index("rel_detector") < c.index("vdevice_release")
    for h in list(session._handles):
        h.close()


def test_failed_inside_use_does_not_wait_for_its_own_run(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    t0 = time.monotonic()
    with h.use():
        h.failed(RuntimeError("boom"))                     # the caller is the run it would wait for
    assert time.monotonic() - t0 < 2                       # not the 5 s of _wait_active
    assert session.status()["code"] == codes.FAULT
    h.close()


def test_run_reports_a_chip_failure_after_the_model_is_gone(fake_hailo):
    session = get_session()
    alive_at_release = []
    models = []

    def build(vd):
        m = _Model()
        models.append(weakref.ref(m))
        return m

    h = session.attach("detector", build, lambda b: None)
    real_release = fake_hailo.release

    def release(self):
        alive_at_release.append(sum(1 for r in models if r() is not None))
        real_release(self)

    fake_hailo.release = release

    def work(model):
        local = model                                      # a local of the run: it must not outlive the run
        raise ChipRunError(RuntimeError("HAILO_LIBUSB_FAILURE during the run"))

    try:
        with pytest.raises(RuntimeError, match="during the run"):
            h.run(work)
    finally:
        fake_hailo.release = real_release
    assert alive_at_release == [0]                         # no model was alive when the VDevice was released
    assert session.status()["code"] == codes.FAULT
    h.close()


def test_run_does_not_report_what_is_not_a_chip_failure(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)

    def work(model):
        raise ValueError("a decoding error")

    with pytest.raises(ValueError):
        h.run(work)
    assert session.status()["code"] == codes.OK
    assert fake_hailo.open_count == 1
    assert h.run(lambda m: m + "!") == "m!"
    h.close()


def _clock(monkeypatch):
    from sayguard import chip_session
    clk = [100.0]
    monkeypatch.setattr(chip_session, "_time", types.SimpleNamespace(
        monotonic=lambda: clk[0], time=lambda: clk[0], strftime=time.strftime, localtime=time.localtime))
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 3.0)          # the value of the product, not the tests' 0
    return clk


@pytest.mark.parametrize("fps_target", [10.0, 0.05])
def test_empty_pipeline_recovers_a_late_usb_device(fake_hailo, monkeypatch, tmp_path, fps_target):
    from sayguard import chip_session, pipeline
    from sayguard.detectors import hailo_backend

    clk = _clock(monkeypatch)
    start = clk[0]
    plugged_at = start + 1800
    attempts = []
    init = fake_hailo.__init__

    def open_device(device, params):
        attempts.append(clk[0])
        if clk[0] < plugged_at:
            raise OSError("HAILO_OUT_OF_PHYSICAL_DEVICES")
        if clk[0] < plugged_at + 3:
            raise OSError("HAILO_LIBUSB_FAILURE")
        init(device, params)

    monkeypatch.setattr(fake_hailo, "__init__", open_device)
    model = MagicMock()
    model.input.return_value.shape = (32, 32, 3)
    make_model = MagicMock(return_value=model)
    monkeypatch.setattr(fake_hailo, "create_infer_model", make_model, raising=False)
    monkeypatch.setattr(pipeline, "time", chip_session._time)
    monkeypatch.setattr(hailo_backend, "time", chip_session._time)
    hef = tmp_path / "detector.hef"
    hef.touch()
    detector = hailo_backend.HailoDetector(str(hef))
    try:
        assert detector.status()["code"] == codes.UNPLUGGED
        clk[0] = plugged_at - 2
        stop = threading.Event()

        def tick(delay):
            clk[0] += delay
            if clk[0] > plugged_at + 10:
                stop.set()

        monkeypatch.setattr(stop, "wait", tick)
        pipe = types.SimpleNamespace(detector=detector, states={}, cfg={}, fps_target=fps_target,
                                     _stop=stop, _maybe_purge=lambda now: None)
        pipeline.Pipeline._loop(pipe)

        assert attempts == [start, plugged_at - 1, plugged_at + 2, plugged_at + 5]
        make_model.assert_called_once_with(str(hef))
        model.configure.return_value.run_async.assert_not_called()
        assert detector.status() == {"ok": True, "code": codes.OK, "error": None, "retry_in_s": None}
        chip = get_session().status()
        assert (chip["code"], chip["owner"], chip["active"]) == (codes.OK, "self", [])
    finally:
        detector.close()


@pytest.mark.parametrize("uses_chiplock", [True, False])
def test_idle_pipeline_backs_off_while_another_process_owns_the_chip(fake_hailo, monkeypatch, uses_chiplock):
    from sayguard import chip_session

    clk = _clock(monkeypatch)
    start = clk[0]
    held = True
    checks, opens = [], []
    init = fake_hailo.__init__

    def acquire(lock):
        checks.append(clk[0])
        return not (held and uses_chiplock)

    def open_device(device, params):
        opens.append(clk[0])
        if held:
            raise OSError("HAILO_DEVICE_IN_USE")
        init(device, params)

    monkeypatch.setattr(chip_session.ChipLock, "acquire", acquire)
    monkeypatch.setattr(chip_session, "_get_holder", lambda: None)
    monkeypatch.setattr(fake_hailo, "__init__", open_device)
    session = get_session()
    handle = session.attach("detector", lambda vd: "model", lambda model: None)
    try:
        for _ in range(62):
            clk[0] += 1
            handle.retry_while_idle()
        busy = session.status()
        assert (busy["code"], busy["owner"]) == (codes.BUSY, "other")
        assert checks == [start, start + 3, start + 33]
        assert opens == ([] if uses_chiplock else checks)
        assert fake_hailo.open_count == 0

        held = False
        clk[0] += 1
        handle.retry_while_idle()
        assert session.status()["code"] == codes.OK and fake_hailo.open_count == 1
    finally:
        handle.close()


def test_a_pipeline_rebuild_opens_the_chip_at_once_with_the_real_back_off(fake_hailo, monkeypatch):
    _clock(monkeypatch)
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    h1.close()                                             # B4: the old pipeline stops ...
    h2 = session.attach("detector", lambda vd: "m2", lambda b: None)   # ... and the new one starts, no 3 s wait
    assert fake_hailo.open_count == 2
    with h2.use() as m:
        assert m == "m2"
    h2.close()


def test_after_a_fault_the_next_use_reopens_at_once(fake_hailo, monkeypatch):
    _clock(monkeypatch)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.failed(RuntimeError("boom"))
    assert session.status()["code"] == codes.FAULT
    with h.use() as m:                                     # as before (A1): the next frame opens the chip again
        assert m == "m"
    assert fake_hailo.open_count == 2
    h.close()


def test_a_reopen_that_fails_backs_off_for_three_seconds(fake_hailo, monkeypatch):
    clk = _clock(monkeypatch)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.failed(RuntimeError("boom"))
    opened = []
    real_vd = sys.modules["hailo_platform"].VDevice

    class Failing:
        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

        def __init__(self, params):
            opened.append(1)
            raise OSError("libhailort failed with error: 2 (HAILO_OUT_OF_PHYSICAL_DEVICES)")

    monkeypatch.setattr(sys.modules["hailo_platform"], "VDevice", Failing)
    with pytest.raises(ChipUnavailable) as ei:
        with h.use():
            pass
    assert len(opened) == 1 and ei.value.code == codes.UNPLUGGED
    clk[0] += 1
    with pytest.raises(ChipUnavailable) as ei:
        with h.use():
            pass
    assert len(opened) == 1 and ei.value.retry_in_s == 2          # inside the 3 s: no new try
    monkeypatch.setattr(sys.modules["hailo_platform"], "VDevice", real_vd)
    clk[0] += 3
    with h.use() as m:
        assert m == "m"
    h.close()


def test_the_release_at_exit_gives_up_on_the_session_lock_too(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    held, leave = threading.Event(), threading.Event()

    def hold():                                            # a release_fn that hangs holds the session lock
        with session._lock:
            held.set()
            leave.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    assert held.wait(2)
    t0 = time.monotonic()
    session._drop(wait_s=0.4)
    assert time.monotonic() - t0 < 3
    assert "vdevice_release" not in fake_hailo.calls
    leave.set()
    t.join(5)
    h.close()


def test_close_marks_the_handle_pending_before_it_waits(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "CLOSE_WAIT_S", 0.6)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h.use():
            inside.set()
            leave.wait(10)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    c = threading.Thread(target=h.close)
    c.start()
    assert _until(lambda: h._close_pending is True)        # a run that ends in the gap after the wait releases it
    leave.set()
    t.join(5)
    c.join(5)
    assert not t.is_alive() and not c.is_alive()
    assert h not in session._handles
    assert fake_hailo.calls.count("vdevice_release") == 1


class _ScriptedLock:
    """Stands in for a handle's RLock so the order three threads take it in is fixed by the test, not the scheduler.

    A thread named in `gates` waits for its event before it even tries to take the lock. When the thread named
    `handoff_from` lets the lock go, it waits until the thread named `handoff_to` has taken it: that is the order
    the race needs (the lock is not first come, first served), made certain."""

    def __init__(self, gates, handoff_from, handoff_to):
        self._inner = threading.RLock()
        self.gates = gates
        self.handoff_from, self.handoff_to = handoff_from, handoff_to
        self.trying = {}                    # thread name -> Event set when it starts to take the lock
        self.taken_by_handoff_to = threading.Event()

    def acquire(self, blocking=True, timeout=-1):
        name = threading.current_thread().name
        self.trying.setdefault(name, threading.Event()).set()
        gate = self.gates.get(name)
        if gate is not None:
            assert gate.wait(5)
        got = self._inner.acquire(blocking, -1 if timeout is None else timeout)
        if got and name == self.handoff_to:
            self.taken_by_handoff_to.set()
        return got

    def release(self):
        self._inner.release()
        if threading.current_thread().name == self.handoff_from and self.handoff_to in self.trying:
            assert self.taken_by_handoff_to.wait(5)

    def tried(self, name):
        return self.trying.setdefault(name, threading.Event())


def test_a_run_waiting_for_the_handle_does_not_start_while_a_close_waits(fake_hailo):
    # A runs; C waits for the handle; B calls close() and waits too. When A's run ends, C gets the lock first (the
    # lock is not first come, first served). C must see the handle closed, and the model must not be released
    # under a run of C's.
    session = get_session()
    state = {"c_running": False, "released_during_c": False, "c_error": None}

    def release(model):
        fake_hailo.calls.append("release_fn")
        if state["c_running"]:
            state["released_during_c"] = True

    h = session.attach("detector", lambda vd: "m", release)
    b_go = threading.Event()
    lock = _ScriptedLock(gates={"B": b_go}, handoff_from="A", handoff_to="C")
    h._lock = lock
    a_inside, a_done = threading.Event(), threading.Event()

    def a():
        with h.use():
            a_inside.set()
            assert lock.tried("C").wait(5) and lock.tried("B").wait(5)
            assert h._close_pending is True                 # B's close() is waiting
        a_done.set()

    def c():
        assert a_inside.wait(5)
        try:
            with h.use():
                state["c_running"] = True
                a_done.wait(2)                              # A's end of run, and whatever it releases, happens now
                state["c_running"] = False
        except ChipUnavailable as e:
            state["c_error"] = e

    def b():
        assert a_inside.wait(5)
        assert lock.tried("C").wait(5)
        h.close()

    threads = [threading.Thread(target=f, name=n) for f, n in ((a, "A"), (c, "C"), (b, "B"))]
    for t in threads:
        t.start()
    assert a_done.wait(10)
    b_go.set()
    for t in threads:
        t.join(10)
    assert not any(t.is_alive() for t in threads)
    assert isinstance(state["c_error"], ChipUnavailable) and "closed" in str(state["c_error"])
    assert state["released_during_c"] is False
    assert fake_hailo.calls.count("release_fn") == 1 and fake_hailo.calls.count("vdevice_release") == 1
    assert h not in session._handles


def test_get_session_updates_the_group_id_while_the_chip_is_closed(fake_hailo):
    first = get_session()
    assert first.group_id is None
    second = get_session("x")
    assert second is first and first.group_id == "x"
    h = first.attach("detector", lambda vd: "m", lambda b: None)
    assert fake_hailo.instances[0].params.group_id == "x"
    h.close()


def test_a_failure_report_about_an_older_vdevice_is_ignored(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    with h.use():
        pass
    old_generation = h._run_gen
    h.failed(RuntimeError("boom"))                         # a real fault: the VDevice goes, the next use() reopens
    with h.use():
        pass
    assert h._run_gen == old_generation + 1
    opened = fake_hailo.open_count
    h._run_gen = old_generation                            # a late report from a run on the first VDevice
    h.failed(RuntimeError("late news"))
    assert session.status()["code"] == codes.OK and fake_hailo.open_count == opened
    h.close()


class _HookLock:
    """The session lock, with one callback that runs right after the lock has been let go completely."""

    def __init__(self, inner):
        self.inner = inner
        self.hook = None

    def acquire(self, *a, **k):
        return self.inner.acquire(*a, **k)

    def release(self):
        self.inner.release()
        hook = self.hook
        if hook is not None and not self.inner._is_owned():
            self.hook = None
            hook()

    def __enter__(self):
        self.inner.acquire()
        return self

    def __exit__(self, *a):
        self.release()


def test_a_fault_right_after_the_start_check_still_cannot_take_the_model(fake_hailo):
    session = get_session()
    released = []
    h = session.attach("detector", lambda vd: _Model(), lambda b: released.append(b))
    lock = _HookLock(session._lock)
    session._lock = lock
    fault = {}

    def fault_now():
        fault["t"] = threading.Thread(target=lambda: session._handle_fault(RuntimeError("boom")))
        fault["t"].start()
        time.sleep(0.05)

    lock.hook = fault_now                                  # fires when use() has let the lock go for the first time
    with h.use() as m:
        assert m is not None and m not in released
    fault["t"].join(10)
    assert len(released) == 1
    session._lock = lock.inner
    h.close()


def test_active_is_empty_after_the_run_ends(fake_hailo):
    session = get_session()
    h = session.attach("llm", lambda vd: "m", lambda b: None)
    with h.use():
        assert session.status()["active"] == ["llm"] and session.status()["generating"] is True
    assert session.status()["active"] == [] and session.status()["generating"] is False
    h.close()


def test_a_model_built_for_a_handle_closed_meanwhile_is_released(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "CLOSE_WAIT_S", 0.1)
    session = get_session()
    released = []
    started, resume = threading.Event(), threading.Event()
    builds = []

    def build(vd):
        builds.append(1)
        if len(builds) == 1:
            return "first"
        started.set()
        resume.wait(10)
        return "second"

    h = session.attach("detector", build, lambda b: released.append(b))
    h.failed(RuntimeError("boom"))                         # the next use() rebuilds the model, slowly

    def run():
        try:
            with h.use():
                pass
        except ChipUnavailable:
            pass

    t = threading.Thread(target=run)
    t.start()
    assert started.wait(2)
    h.close()                                              # closed while its model is being built
    resume.set()
    t.join(10)
    assert released.count("second") == 1                   # the model nobody can use is not leaked
    assert h not in session._handles


def test_the_session_registers_its_atexit_hook():
    import subprocess
    code = ("import atexit\ncalls = []\natexit.register = lambda f, *a, **k: calls.append(f)\n"
            "import sayguard.chip_session as m\nassert m._release_at_exit in calls, calls\n")
    root = str(__import__("pathlib").Path(__file__).resolve().parents[1])
    r = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-500:]


# ---- a handle is built once, one report per VDevice, no zombie handles, status while opening ----

def test_an_attach_that_overlaps_a_reopen_builds_its_model_once(fake_hailo, monkeypatch):
    session = get_session()
    h1 = session.attach("detector", lambda vd: _Model(), lambda b: None)
    h1.failed(RuntimeError("boom"))                        # the next use() reopens the chip
    started, resume = threading.Event(), threading.Event()
    orig = fake_hailo.__init__

    def slow_init(self, params):
        started.set()
        resume.wait(10)
        orig(self, params)

    monkeypatch.setattr(fake_hailo, "__init__", slow_init)
    built, released = [], []

    def build_v(vd):
        built.append(1)
        return _Model()

    def run():
        with h1.use():
            pass

    t = threading.Thread(target=run)
    t.start()
    assert started.wait(2)                                 # the reopen is inside the slow open, holding the lock
    a = threading.Thread(target=lambda: session.attach("verifier", build_v, released.append))
    a.start()
    time.sleep(0.3)                                        # the attach is in _handles and waits for the open
    resume.set()
    t.join(10)
    a.join(10)
    assert len(built) == 1                                 # the reopen built it; the attach did not do it again
    for h in list(session._handles):
        h.close()
    assert len(released) == len(built)


def test_stress_nothing_is_released_while_alive_and_every_build_is_released(fake_hailo):
    import random
    models, violations, errors = [], [], []
    counts = {"built": 0, "released": 0}
    handles = []
    hl = threading.Lock()
    real_release = fake_hailo.release

    def release(self):
        gc.collect()
        alive = sum(1 for r in models if r() is not None)
        if alive:
            violations.append(alive)
        real_release(self)

    fake_hailo.release = release

    def build(vd):
        m = _Model()
        with hl:
            models.append(weakref.ref(m))
            counts["built"] += 1
        return m

    def rel(b):
        with hl:
            counts["released"] += 1

    session = get_session()
    deadline = time.monotonic() + 2.5

    def worker(seed):
        rnd = random.Random(seed)
        try:
            while time.monotonic() < deadline:
                op = rnd.random()
                with hl:
                    h = rnd.choice(handles) if handles else None
                if op < 0.2 or h is None:
                    new = session.attach(rnd.choice(("detector", "verifier", "llm", "asr")), build, rel)
                    with hl:
                        handles.append(new)
                elif op < 0.65:
                    try:
                        h.run(lambda m: time.sleep(0.001))
                    except (ChipUnavailable, TimeoutError):
                        pass
                elif op < 0.78:
                    h.failed(RuntimeError("boom"))
                elif op < 0.9:
                    session.status()
                else:
                    with hl:
                        if h in handles:
                            handles.remove(h)
                    h.close()
        except Exception as e:                              # noqa: BLE001
            errors.append(repr(e))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert not any(t.is_alive() for t in threads), "a thread is stuck"
    finally:
        fake_hailo.release = real_release
    for h in list(handles):
        h.close()
    for h in list(session._handles):
        h.close()
    gc.collect()
    assert errors == []
    assert violations == []                                # the VDevice never went while a model was alive
    assert counts["built"] == counts["released"]           # and no model was left without its release
    assert "shutdown" not in fake_hailo.calls


def test_a_second_report_about_a_vdevice_that_is_gone_changes_nothing(fake_hailo, monkeypatch):
    clk = _clock(monkeypatch)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    with h.use():
        pass
    h.failed(RuntimeError("boom"))

    class Failing:
        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

        def __init__(self, params):
            raise OSError("libhailort failed with error: 2 (HAILO_OUT_OF_PHYSICAL_DEVICES)")

    monkeypatch.setattr(sys.modules["hailo_platform"], "VDevice", Failing)
    with pytest.raises(ChipUnavailable):
        with h.use():
            pass
    assert session.status()["code"] == codes.UNPLUGGED and session._retry_in_s() == 3
    h.failed(RuntimeError("the same failure, reported twice"))
    assert session.status()["code"] == codes.UNPLUGGED     # not "fault" again
    assert session._retry_in_s() == 3                      # and the back-off is not wiped
    h.close()


def test_a_build_that_raises_something_odd_leaves_no_handle_behind(fake_hailo):
    class Stop(BaseException):
        pass

    session = get_session()

    def build(vd):
        raise Stop()

    with pytest.raises(Stop):
        session.attach("detector", build, lambda b: None)
    assert session._handles == set()
    assert "vdevice_release" in fake_hailo.calls           # and the chip was let go again


def test_a_chip_lock_that_cannot_be_made_is_a_status_not_a_zombie_handle(fake_hailo, monkeypatch):
    from sayguard import chip_session

    def broken(*a, **k):
        raise OSError("the lock file cannot be created")

    monkeypatch.setattr(chip_session, "ChipLock", broken)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    assert session.status()["code"] == codes.ERROR         # classified like any other open failure
    h.close()
    assert session._handles == set()


def test_a_hailo_platform_that_breaks_while_it_is_imported_is_a_status_too(fake_hailo, monkeypatch):
    class Broken:
        def __getattr__(self, name):
            raise OSError("the runtime library cannot be loaded")

    monkeypatch.setitem(sys.modules, "hailo_platform", Broken())
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    assert session.status()["code"] == codes.ERROR
    h.close()
    assert session._handles == set()


def test_the_back_off_after_a_device_error_in_a_slow_build_counts_from_its_end(fake_hailo, monkeypatch):
    clk = _clock(monkeypatch)
    session = get_session()

    def slow_bad_build(vd):
        clk[0] += 5                                        # the build took longer than the back-off itself
        raise RuntimeError("libhailort failed with error: 2 (HAILO_OUT_OF_PHYSICAL_DEVICES)")

    h = session.attach("detector", slow_bad_build, lambda b: None)
    assert session._retry_in_s() == 3
    with pytest.raises(ChipUnavailable) as ei:
        with h.use():
            pass
    assert ei.value.retry_in_s == 3 and fake_hailo.open_count == 1       # no reopen on the very next use()
    h.close()


def test_timeouts_start_counting_again_after_a_fault(fake_hailo):
    from sayguard import chip_session
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    class HailoRTTimeout(Exception):
        pass

    for _ in range(chip_session.MAX_TIMEOUTS):
        h.failed(HailoRTTimeout("job"))
    assert session.status()["code"] == codes.FAULT and h._timeouts == 0
    h.close()


def test_the_chip_lock_goes_after_the_vdevice(fake_hailo, monkeypatch):
    from sayguard import chip_session

    class Tracked(chip_session.ChipLock):
        def release(self):
            fake_hailo.calls.append("lock_release")
            super().release()

    monkeypatch.setattr(chip_session, "ChipLock", Tracked)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.close()
    c = fake_hailo.calls
    assert c.index("vdevice_release") < c.index("lock_release")


def test_the_release_at_exit_uses_its_own_short_wait(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "EXIT_WAIT_S", 0.3)
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    held, leave = threading.Event(), threading.Event()

    def hold():
        with session._lock:
            held.set()
            leave.wait(4)

    t = threading.Thread(target=hold)
    t.start()
    assert held.wait(2)
    t0 = time.monotonic()
    chip_session._release_at_exit()
    assert time.monotonic() - t0 < 2.5                     # not the 4 s the lock is held, and not for ever
    assert "vdevice_release" not in fake_hailo.calls
    leave.set()
    t.join(5)
    h.close()


def test_status_while_the_chip_opens_says_loading_and_the_lock_is_ours(fake_hailo, monkeypatch):
    started, resume = threading.Event(), threading.Event()
    orig = fake_hailo.__init__

    def slow_init(self, params):
        started.set()
        resume.wait(10)
        orig(self, params)

    monkeypatch.setattr(fake_hailo, "__init__", slow_init)
    session = get_session()
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("h", session.attach("detector", lambda vd: "m", lambda b: None)))
    t.start()
    assert started.wait(2)
    st = session.status()
    assert st["code"] == codes.LOADING and st["owner"] == "self"       # not "disabled", not "another process"
    resume.set()
    t.join(5)
    result["h"].close()


def test_status_while_a_fault_waits_for_a_run_says_the_lock_is_ours(fake_hailo):
    session = get_session()
    h1 = session.attach("detector", lambda vd: "m1", lambda b: None)
    h2 = session.attach("verifier", lambda vd: "m2", lambda b: None)
    inside, leave = threading.Event(), threading.Event()

    def run():
        with h1.use():
            inside.set()
            leave.wait(10)

    t = threading.Thread(target=run)
    t.start()
    assert inside.wait(2)
    f = threading.Thread(target=lambda: h2.failed(RuntimeError("boom")))
    f.start()
    assert _until(lambda: session.status()["code"] == codes.FAULT)
    st = session.status()
    assert st["code"] == codes.FAULT and st["owner"] == "self"
    leave.set()
    t.join(5)
    f.join(10)
    assert not t.is_alive() and not f.is_alive()
    h1.close()
    h2.close()


def test_status_reads_the_lock_file_without_the_session_lock(fake_hailo, monkeypatch):
    from sayguard import chip_session
    session = get_session()
    owned = []
    monkeypatch.setattr(chip_session, "_get_holder", lambda: owned.append(session._lock._is_owned()) or None)
    session.status()                                       # no handle: the file is read
    assert owned == [False]                                # the file I/O does not hold the session lock


def test_get_session_does_not_overwrite_the_group_id_of_an_open_in_progress(fake_hailo, monkeypatch):
    started, resume = threading.Event(), threading.Event()
    orig = fake_hailo.__init__

    def slow_init(self, params):
        started.set()
        resume.wait(10)
        orig(self, params)

    monkeypatch.setattr(fake_hailo, "__init__", slow_init)
    session = get_session("first")
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("h", session.attach("detector", lambda vd: "m", lambda b: None)))
    t.start()
    assert started.wait(2)
    get_session("second")                                  # too late for this open: it was read already
    assert session.group_id == "first"
    resume.set()
    t.join(5)
    assert fake_hailo.instances[0].params.group_id == "first"
    result["h"].close()


def test_a_handle_that_left_the_session_is_not_built_again(fake_hailo):
    session = get_session()
    keep = session.attach("verifier", lambda vd: _Model(), lambda b: None)
    built = []
    h = session.attach("detector", lambda vd: built.append(_Model()) or built[-1], lambda b: None)
    session._detach(h)                      # what a run that outlived close() does, before close() gets the lock
    with pytest.raises(ChipUnavailable):
        with h.use():
            pass
    assert len(built) == 1 and h._built is None and h not in session._handles
    keep.close()


def test_run_marks_the_run_over_only_after_the_model_is_gone(fake_hailo):
    session = get_session()
    seen = []
    h = session.attach("detector", lambda vd: _Model(), lambda b: None)
    real = session._mark_active
    ref = []

    def count():
        gc.collect()
        o = ref[0]()
        return sys.getrefcount(o)

    def mark(user, active):
        if not active:
            seen.append(count())
        real(user, active)

    def fn(model):
        ref.append(weakref.ref(model))
        return 1

    session._mark_active = mark
    try:
        assert h.run(fn) == 1
    finally:
        del session._mark_active
    assert seen == [count()]                # at that moment only the handle's own reference was left
    h.close()


# ---- the drop after a build error, exit, None, wait_ready back-off, frames of other errors ----

def _watch_release(fake_hailo, monkeypatch, models, seen):
    """At every VDevice release: how many of the watched models are still alive (after a gc.collect)."""
    real = fake_hailo.release

    def release(self):
        gc.collect()
        seen.append(sum(1 for r in models if r() is not None))
        real(self)

    monkeypatch.setattr(fake_hailo, "release", release)


def test_a_device_error_after_the_model_was_made_does_not_release_the_vdevice_under_it(fake_hailo, monkeypatch):
    models, seen = [], []
    _watch_release(fake_hailo, monkeypatch, models, seen)

    def build(vd):
        m = _Model()                                       # create_infer_model() worked ...
        models.append(weakref.ref(m))
        raise RuntimeError("libhailort failed with error: 2 (HAILO_OUT_OF_PHYSICAL_DEVICES)")   # ... configure() not

    session = get_session()
    h = session.attach("detector", build, lambda b: None)
    assert session.status()["code"] == codes.UNPLUGGED
    assert seen == [0]                                     # the VDevice was released with no model alive
    h.close()


def test_a_build_that_raises_something_odd_releases_the_vdevice_with_no_model_alive(fake_hailo, monkeypatch):
    class Stop(BaseException):
        pass

    models, seen = [], []
    _watch_release(fake_hailo, monkeypatch, models, seen)

    def build(vd):
        m = _Model()
        models.append(weakref.ref(m))
        raise Stop()

    session = get_session()
    with pytest.raises(Stop):
        session.attach("detector", build, lambda b: None)
    assert seen == [0] and not session._handles


def test_nothing_opens_the_chip_after_the_exit_hook(fake_hailo):
    from sayguard import chip_session
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    chip_session._release_at_exit()
    opened = fake_hailo.open_count
    with pytest.raises(ChipUnavailable) as ei:             # a daemon thread that is still running
        with h.use():
            pass
    assert ei.value.code == codes.DISABLED
    h2 = session.attach("verifier", lambda vd: "m", lambda b: None)
    assert fake_hailo.open_count == opened and session._vdevice is None and session._chip_lock is None
    assert h2.wait_ready(0.05) is False
    h2.close()
    h.close()


def test_a_build_that_returns_none_is_a_refused_model_not_a_chip_that_changed(fake_hailo):
    session = get_session()
    h = session.attach("detector", lambda vd: None, lambda b: None)
    with pytest.raises(ChipUnavailable) as ei:
        with h.use():
            pass
    assert ei.value.code == codes.ERROR and "None" in ei.value.message
    h.close()


def test_wait_ready_does_not_build_a_refused_model_before_its_back_off(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 3.0)
    builds = []

    def build(vd):
        builds.append(1)
        raise RuntimeError("libhailort failed with error: 98 (HAILO_INVALID_HEF)")

    session = get_session()
    h = session.attach("detector", build, lambda b: None)
    assert len(builds) == 1
    assert h.wait_ready(0.4) is False
    assert len(builds) == 1                                # it waited, it did not hammer build()
    h.close()


def test_a_report_is_safe_when_the_run_raised_another_error_that_the_caller_keeps(fake_hailo, monkeypatch):
    models, seen = [], []
    _watch_release(fake_hailo, monkeypatch, models, seen)

    def build(vd):
        m = _Model()
        models.append(weakref.ref(m))
        return m

    session = get_session()
    h = session.attach("detector", build, lambda b: None)
    other = session.attach("verifier", lambda vd: "m", lambda b: None)

    def fn(model):
        raise ValueError("a parsing error: not the chip's")

    kept = None
    try:
        h.run(fn)
    except ValueError as e:
        kept = e                                           # the caller keeps the error, and with it its traceback
    assert kept is not None
    other.failed(RuntimeError("some fault"))              # releases the VDevice while `kept` is alive
    assert seen == [0]
    h.close()
    other.close()


def test_a_handle_closed_by_the_garbage_collector_inside_a_drop_is_safe(fake_hailo):
    session = get_session()
    keep = session.attach("detector", lambda vd: "m1", lambda b: fake_hailo.calls.append("rel1"))
    gone = session.attach("verifier", lambda vd: "m2", lambda b: fake_hailo.calls.append("rel2"))

    class Owner:
        pass

    o = Owner()
    o.me = o                                               # only gc.collect() frees it
    weakref.finalize(o, gone.close)                        # what HailoDetector does
    del o
    session._drop()                                        # its gc.collect() runs the finalizer: close -> _detach
    assert fake_hailo.calls.count("vdevice_release") == 1
    assert fake_hailo.calls.count("rel1") == 1 and fake_hailo.calls.count("rel2") == 1
    assert gone not in session._handles
    keep.close()


# ---- the open, the log records, the timeout rule, wait_ready, a leak check that works -----------------------------

def test_an_open_that_is_interrupted_leaves_nothing_half_open(fake_hailo, monkeypatch):
    def interrupted(self, params):
        raise KeyboardInterrupt()

    from sayguard import chip_session

    class Tracked(chip_session.ChipLock):
        def release(self):
            fake_hailo.calls.append("lock_release")
            super().release()

    monkeypatch.setattr(chip_session, "ChipLock", Tracked)
    monkeypatch.setattr(fake_hailo, "__init__", interrupted)
    session = get_session()
    with pytest.raises(KeyboardInterrupt):
        session.attach("detector", lambda vd: "m", lambda b: None)
    assert fake_hailo.calls.count("lock_release") == 1      # released by the open itself, not left to the GC
    assert session._opening is False and session._handles == set()
    assert session._chip_lock is None and session._vdevice is None
    from sayguard.chiplock import ChipLock
    lock = ChipLock()
    assert lock.acquire()                                   # the ChipLock the open took was let go
    lock.release()


@pytest.mark.parametrize("exc_type", [ValueError, RuntimeError, OSError])
def test_a_release_fn_that_fails_does_not_leave_its_model_in_a_log_record(fake_hailo, monkeypatch, caplog, exc_type):
    models, seen = [], []
    _watch_release(fake_hailo, monkeypatch, models, seen)

    def build(vd):
        m = _Model()
        models.append(weakref.ref(m))
        return m

    def bad_release(model):
        raise exc_type("the model cannot be released")

    session = get_session()
    h = session.attach("detector", build, bad_release)
    with caplog.at_level("WARNING", logger="sayguard.chip_session"):
        h.failed(RuntimeError("some fault"))                # drops everything; caplog keeps the records
        assert seen == [0]                                  # no model alive when the VDevice went
        assert "vdevice_release" in fake_hailo.calls
        assert any("error in handle release_fn" in r.getMessage() for r in caplog.records)
        assert all(r.exc_info is None for r in caplog.records)
        assert not any(isinstance(a, BaseException) for r in caplog.records for a in (r.args or ()))
    h.close()


@pytest.mark.parametrize("exc_type", [ValueError, RuntimeError, OSError])
def test_a_release_fn_that_fails_in_the_fault_path_still_lets_go_of_the_vdevice_and_the_lock(fake_hailo, monkeypatch,
                                                                                           exc_type):
    from sayguard import chip_session
    made = []

    class Tracked(chip_session.ChipLock):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.release_calls = 0
            made.append(self)       # keeps it alive: only an explicit release frees it, not the GC

        def release(self):
            self.release_calls += 1
            fake_hailo.calls.append("lock_release")
            super().release()

    monkeypatch.setattr(chip_session, "ChipLock", Tracked)
    session = get_session()

    def bad_release(model):
        fake_hailo.calls.append("rel_" + model)
        raise exc_type("boom")

    # Two failing release_fns and a good one: whichever order the session walks its handles in, the first failure
    # comes before at least one other release, so a session that stopped at a failure would miss a call.
    h = session.attach("detector", lambda vd: "m1", bad_release)
    h2 = session.attach("verifier", lambda vd: "m2", bad_release)
    h3 = session.attach("llm", lambda vd: "m3", lambda b: fake_hailo.calls.append("rel_" + b))
    h.failed(RuntimeError("some fault"))
    assert sorted(c for c in fake_hailo.calls if c.startswith("rel_")) == ["rel_m1", "rel_m2", "rel_m3"]
    assert fake_hailo.calls.count("vdevice_release") == 1
    assert session._vdevice is None and session._chip_lock is None
    assert len(made) == 1 and made[0].release_calls == 1       # the fault let go of the ChipLock itself
    # ...and only after the VDevice: a lock let go first lets another process open the chip while ours is still open
    assert fake_hailo.calls.index("vdevice_release") < fake_hailo.calls.index("lock_release")
    h.close()
    h2.close()
    h3.close()


def test_only_the_hailort_timeout_counts_as_a_timeout(fake_hailo):
    from sayguard import chip_session

    class HailoRTTimeout(Exception):
        pass

    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    for _ in range(chip_session.MAX_TIMEOUTS - 1):
        h.failed(HailoRTTimeout("job"))
    assert session.status()["code"] == codes.OK             # as A1: the first timeouts leave the session alone
    h.close()
    fake_hailo.calls.clear()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.failed(TimeoutError("not the chip's: what use(timeout_s) raises"))
    assert session.status()["code"] == codes.FAULT          # any other error is a fault at once
    h.close()


def test_wait_ready_ends_at_once_for_a_closed_handle_and_in_an_exiting_process(fake_hailo):
    from sayguard import chip_session
    session = get_session()
    h = session.attach("detector", lambda vd: "m", lambda b: None)
    h.close()
    opened = fake_hailo.open_count
    t0 = time.monotonic()
    assert h.wait_ready(2.0) is False
    assert time.monotonic() - t0 < 1.5
    assert fake_hailo.open_count == opened and session._vdevice is None     # and it did not open the chip for it
    h2 = session.attach("verifier", lambda vd: "m", lambda b: None)
    chip_session._release_at_exit()
    t0 = time.monotonic()
    assert h2.wait_ready(2.0) is False
    assert time.monotonic() - t0 < 1.5
    h2.close()


def test_status_without_an_earlier_answer_says_loading_after_its_short_wait(fake_hailo, monkeypatch):
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "STATUS_WAIT_S", 0.1)
    session = get_session()
    held, leave = threading.Event(), threading.Event()

    def hold():
        with session._lock:
            held.set()
            leave.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    assert held.wait(2)
    t0 = time.monotonic()
    st = session.status()
    waited = time.monotonic() - t0
    assert 0.08 <= waited < 1.5                             # it waited STATUS_WAIT_S, not less and not for ever
    assert st["code"] == codes.LOADING and st["owner"] == "self"
    leave.set()
    t.join(5)


def test_a_reopen_rebuilds_every_handle_not_only_the_first(fake_hailo):
    session = get_session()
    builds = {"detector": 0, "verifier": 0, "llm": 0}

    def make(user):
        def build(vd):
            builds[user] += 1
            return f"{user}-{builds[user]}"
        return build

    hs = {u: session.attach(u, make(u), lambda b: None) for u in builds}
    assert builds == {"detector": 1, "verifier": 1, "llm": 1}
    hs["detector"].failed(RuntimeError("some fault"))
    with hs["llm"].use() as model:                          # the first use() after the fault reopens the chip ...
        assert model == "llm-2"
    assert builds == {"detector": 2, "verifier": 2, "llm": 2}      # ... and every model is built again, once
    assert fake_hailo.open_count == 2
    for h in hs.values():
        h.close()


def test_a_leaked_handle_fails_a_test_that_uses_fake_hailo(tmp_path):
    import subprocess
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    test_file = tmp_path / "test_probe_leak.py"
    test_file.write_text(
        "import sys\n"
        f"sys.path.insert(0, {os.path.join(repo, 'tests')!r})\n"
        "from test_chip_session import fake_hailo  # noqa: F401\n"
        "from sayguard.chip_session import get_session\n"
        "\n"
        "def test_leaks(fake_hailo):\n"
        "    get_session().attach('detector', lambda vd: 'm', lambda b: None)\n"
        "\n"
        "def test_clean(fake_hailo):\n"
        "    get_session().attach('detector', lambda vd: 'm', lambda b: None).close()\n",
        encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "pytest", str(test_file), "-q", "-p", "no:cacheprovider",
                        "--rootdir", str(tmp_path)], cwd=repo, capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "left chip handles open" in out, out[-1500:]
    assert "2 passed" in out and "1 error" in out, out[-1500:]      # the leaking test's body passes, its teardown errors


# ---- the close path, an interrupted build, a model that went stale, a missing wheel -------------------------------

@pytest.mark.parametrize("exc_type", [ValueError, RuntimeError, OSError])
def test_closing_the_last_handle_after_a_failing_release_fn_leaves_no_model_alive(fake_hailo, monkeypatch, caplog, exc_type):
    models, seen = [], []
    _watch_release(fake_hailo, monkeypatch, models, seen)

    def build(vd):
        m = _Model()
        models.append(weakref.ref(m))
        return m

    def bad_release(model):
        raise exc_type("the model cannot be released")

    session = get_session()
    h = session.attach("detector", build, bad_release)
    with caplog.at_level("WARNING", logger="sayguard.chip_session"):
        h.close()                                           # the last handle: the VDevice goes with it
        assert seen == [0]
        assert any("error in handle release_fn" in r.getMessage() for r in caplog.records)
        assert all(r.exc_info is None for r in caplog.records)
        assert not any(isinstance(a, BaseException) for r in caplog.records for a in (r.args or ()))


def test_an_interrupted_build_during_a_reopen_does_not_keep_the_model_alive(fake_hailo, monkeypatch):
    class Stop(BaseException):
        pass

    models, seen = [], []
    _watch_release(fake_hailo, monkeypatch, models, seen)
    session = get_session()
    builds = []

    def build_bad(vd):
        m = _Model()
        models.append(weakref.ref(m))
        builds.append(1)
        if len(builds) > 1:                                 # the rebuild after the fault: the model is made ...
            raise Stop()                                    # ... and the build is interrupted
        return m

    bad = session.attach("verifier", build_bad, lambda b: None)
    ok = session.attach("detector", lambda vd: "m", lambda b: None)
    ok.failed(RuntimeError("some fault"))
    kept = None
    try:
        with ok.use():                                      # the reopen builds every handle
            pass
    except Stop as e:
        kept = e                                            # the caller keeps the error, and with it its traceback
    assert kept is not None and len(builds) == 2
    session._drop()                                         # the VDevice goes while `kept` is alive
    assert seen[-1] == 0
    bad.close()
    ok.close()


def test_a_model_that_went_stale_while_it_was_loading_is_released_without_a_traceback(fake_hailo, caplog):
    models = []
    session = get_session()
    keep = session.attach("detector", lambda vd: "m", lambda b: None)

    def build(vd):
        m = _Model()
        models.append(weakref.ref(m))
        for x in list(session._handles):                    # the handle is closed while its model is loading
            if x.user == "verifier":
                x._closed = True
        return m

    def bad_release(model):
        raise ValueError("boom")

    with caplog.at_level("WARNING", logger="sayguard.chip_session"):
        h = session.attach("verifier", build, bad_release)
        gc.collect()
        assert models and models[0]() is None               # the stale model did not stay alive in a log record
        assert any("error in handle release_fn" in r.getMessage() for r in caplog.records)
        assert all(r.exc_info is None for r in caplog.records)
        assert not any(isinstance(a, BaseException) for r in caplog.records for a in (r.args or ()))
    session._detach(h)                                      # it was only marked closed, as close() does first
    keep.close()

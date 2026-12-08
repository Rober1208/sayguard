"""The UGen300's own utilization (HailoRT `Device::query_performance_stats`), read without stopping SayGuard.

pyhailort's `Device.control.query_performance_stats` keeps Python's GIL while the chip measures: on the demo laptop
(12/5) every Python thread stopped for longer than the sample, and the detector's batch took much longer. HailoRT's C
API (5.3 to 5.5) has no such call, so `tools/sg_hailo_perf/` is a small C++ DLL with a C entry point, called here
through ctypes, which lets go of the GIL for the whole call (same test: no Python thread waited longer than with no
reading at all). The HailoRT docs say "Linux only"; on the UGen300 the call goes to the chip's own system, and it
works on Windows. Measured chip numbers are not published, so none are written here.

A sampler thread reads it while someone asks (GET /api/compute?chip=1) and stops IDLE_STOP_S after the last question.
It reads only while the chip session has the chip open. Each reading is a connection of its own: the DLL opens it,
measures and closes it inside one call (EVERY_S says why). At exit the sampler is stopped before the chip session
releases the chip. The values are the chip's own: nnc_pct (the neural-network core), cpu_pct (the chip's CPU), the
chip's memory. Measured chip numbers are not published: only the compute monitor shows them, and only when it is
asked to (--show-chip).

Without the DLL (SAYGUARD_CHIP_PERF_DLL, else sayguard/native/sg_hailo_perf.dll) nothing runs: state "not_installed".
"""
from __future__ import annotations

import atexit
import ctypes
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("sayguard.chip_perf")

DLL_NAME = "sg_hailo_perf.dll"
# What a reading costs (demo laptop, 16 cameras, 12/5; the numbers are in the PR). Each reading opens a HailoRT
# connection of its own to the UGen300: on USB an HRPC session with its own USB interface and a read always waiting,
# and a Device on the chip's side. Kept open between readings, it slowed the detector about as much with a 500 ms
# sample every second as with a 200 ms sample every 5 s (two settings, measured in different runs), so the cost seems
# to come with the open connection rather than with the sampling. Opened and closed for each reading, no cost could be
# told apart from the monitor's own in the same run. Whether the host's USB stack or the chip's side pays for an open
# connection was not measured. Hence: the chip's numbers only on request, one short reading every EVERY_S.
SAMPLE_MS = 200         # each reading covers this much of the chip's time
EVERY_S = 5.0           # one reading every 5 s, start to start (the captain's choice)
MIN_PAUSE_S = 1.0       # at least this long between readings, even after a slow one
IDLE_STOP_S = 60.0      # nobody asked for this long: the sampler stops
BACKOFF_S = 10.0        # after a failed reading
FRESH_S = 12.0          # an older reading is reported as stale: a reading failed, or the sampler stopped
LOCK_WAIT_S = 1.0       # for the chip session's lock before each reading; not had: no reading this time
STOP_WAIT_S = 11.0      # at exit, for a reading under way: longer than HailoRT's 10 s request timeout


class _Perf(ctypes.Structure):
    _fields_ = [("cpu", ctypes.c_float), ("ram_total", ctypes.c_longlong), ("ram_used", ctypes.c_longlong),
                ("nnc", ctypes.c_float), ("ddr", ctypes.c_int), ("dsp", ctypes.c_int)]


def dll_path() -> Path | None:
    env = os.environ.get("SAYGUARD_CHIP_PERF_DLL")
    p = Path(env) if env else Path(__file__).resolve().parent / "native" / DLL_NAME
    return p if p.is_file() else None


def _load():
    p = dll_path()
    if p is None:
        return None
    try:
        os.add_dll_directory(r"C:\Program Files\HailoRT\bin")      # libhailort.dll, the one pyhailort loads
    except (OSError, AttributeError):
        pass
    dll = ctypes.CDLL(str(p))                                       # CDLL: the GIL is let go during each call
    dll.sg_perf_query.argtypes = [ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(_Perf)]
    dll.sg_perf_query.restype = ctypes.c_int
    dll.sg_perf_close.argtypes = []
    dll.sg_perf_close.restype = None
    return dll


# The chip's device id, asked of each VDevice once: which session, and which of its VDevices (_generation).
_dev_cache: dict = {"session": None, "gen": None, "id": None}


def _forget_device() -> None:
    _dev_cache["session"] = _dev_cache["gen"] = _dev_cache["id"] = None


def _chip_device() -> tuple[bool, str | None]:
    """(a reading may start now, the physical device id). Decided under the chip session's lock, at most LOCK_WAIT_S
    (not had: no reading this time). No reading starts while the session opens the chip, frees a model (_releasing:
    on the UGen300 a model freed while another job was on the chip hung both, see chip_session._quiet), releases the
    VDevice (it holds the lock meanwhile), has faulted or exits. A newly opened VDevice is asked for its id there too,
    once: pyhailort's release frees the device before it drops the reference."""
    from . import chip_session
    s = chip_session._session
    lock = getattr(s, "_lock", None) if s is not None else None
    if lock is None or not lock.acquire(timeout=LOCK_WAIT_S):
        return False, None
    try:
        vd = s._vdevice
        if (vd is None or getattr(s, "_faulted", False) or getattr(s, "_exiting", False)
                or getattr(s, "_opening", False) or getattr(s, "_releasing", 0)):
            return False, None
        gen = getattr(s, "_generation", None)
        if _dev_cache["session"] == id(s) and _dev_cache["gen"] == gen and _dev_cache["id"]:
            return True, _dev_cache["id"]
        ids = vd.get_physical_devices_ids()
    except Exception:
        return False, None
    finally:
        lock.release()
    if not ids:
        return False, None
    _dev_cache["session"], _dev_cache["gen"], _dev_cache["id"] = id(s), gen, str(ids[0])
    return True, _dev_cache["id"]


class ChipPerf:
    def __init__(self, loader=_load, chip_device=_chip_device, clock=time.monotonic):
        self._loader = loader
        self._chip_device = chip_device
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dll = None
        self._tried_load = False
        self._closed = False
        self._asked = -1e18
        self._last: dict | None = None
        self._last_at: float | None = None
        self._state = "idle"
        self._error: str | None = None
        self._atexit = False

    def read(self) -> dict:
        """The newest reading for GET /api/compute, and a question that keeps (or starts) the sampler."""
        with self._lock:
            self._asked = self._clock()
            self._start_locked()
            out: dict = {"state": self._state, "sampling_ms": SAMPLE_MS, "every_s": EVERY_S}
            if self._error:
                out["error"] = self._error
            if self._last is not None and self._last_at is not None:
                age = self._clock() - self._last_at
                out.update(self._last, age_s=round(age, 1), fresh=age <= FRESH_S)
            return out

    def _start_locked(self) -> None:
        if self._closed or (self._thread is not None and self._thread.is_alive()):
            return
        if self._dll is None:
            if self._tried_load:
                return
            self._tried_load = True
            try:
                self._dll = self._loader()
            except Exception as e:
                self._state, self._error = "error", f"{type(e).__name__}: {e}"[:200]
                log.warning("chip performance stats unavailable: %s", self._error)
                return
            if self._dll is None:
                self._state = "not_installed"
                return
        self._stop.clear()
        self._state, self._error = "starting", None
        self._thread = threading.Thread(target=self._run, name="chip-perf", daemon=True)
        self._thread.start()
        if not self._atexit:
            # chip_session registers its own exit handler when it is imported; imported here first, whoever started
            # SayGuard, this one is registered later and so runs first: no reading is under way when the session
            # releases the chip
            from . import chip_session  # noqa: F401
            atexit.register(self.stop)
            self._atexit = True

    def _close(self) -> None:
        # The DLL closes each connection inside its call (sg_perf_version 2); the first one kept it open until this.
        try:
            self._dll.sg_perf_close()
        except Exception:
            pass

    def _set(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self._state, self._error = state, error

    def _run(self) -> None:
        me = threading.current_thread()
        try:
            while not self._stop.is_set():
                with self._lock:
                    if self._clock() - self._asked > IDLE_STOP_S:
                        # decided under read()'s lock: a question from now on starts a new sampler
                        self._state, self._error = "idle", None
                        if self._thread is me:
                            self._thread = None
                        return
                ok, dev = self._chip_device()
                if not ok:
                    self._set("no_chip", "the chip is not open in SayGuard right now")
                    self._stop.wait(2.0)
                    continue
                p = _Perf()
                t0 = time.perf_counter()
                rc = self._dll.sg_perf_query(dev.encode() if dev else None, SAMPLE_MS, ctypes.byref(p))
                self._close()
                took = time.perf_counter() - t0
                if rc != 0:
                    _forget_device()             # a re-plugged chip has a new id
                    self._set("error", f"HailoRT status {rc}" if rc > 0 else f"sg_hailo_perf error {rc}")
                    self._stop.wait(BACKOFF_S)
                    continue
                reading = {"nnc_pct": round(float(p.nnc), 1) if p.nnc >= 0 else None,
                           "cpu_pct": round(float(p.cpu), 1) if p.cpu >= 0 else None,
                           "ram_used_mb": int(p.ram_used // 1024) if p.ram_used >= 0 else None,
                           "ram_total_mb": int(p.ram_total // 1024) if p.ram_total >= 0 else None,
                           "read_ms": round(took * 1000)}      # open + measure + close
                with self._lock:
                    self._last, self._last_at = reading, self._clock()
                    self._state, self._error = "ok", None
                self._stop.wait(max(MIN_PAUSE_S, EVERY_S - took))
        except Exception as e:                       # never takes SayGuard down: the reading just stops
            with self._lock:
                self._state, self._error = "error", f"{type(e).__name__}: {e}"[:200]
                if self._thread is me:
                    self._thread = None              # the next question starts a new sampler
            log.warning("chip performance sampler stopped: %s", e)
        finally:
            self._close()

    def stop(self, timeout_s: float | None = None) -> None:
        """Stop for good (at exit): no later question starts the sampler again."""
        with self._lock:
            self._closed = True
            self._stop.set()
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            wait = STOP_WAIT_S if timeout_s is None else timeout_s
            t.join(wait)
            if t.is_alive():
                log.warning("chip performance sampler still in a reading after %.0f s", wait)


CHIP_PERF = ChipPerf()

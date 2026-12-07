"""Single VDevice per process for UGen300 (Hailo-10H USB).

The active detector, the hard-hat CLIP image encoder, Whisper and Qwen2.5 use this
session when configured for Hailo. YOLO-World runs through PyTorch on the host.
See docs/INTERFACES.md, Section 8 ("ChipSession").
"""
from __future__ import annotations

import atexit
import contextlib
import gc
import logging
import math
import os
import threading
import traceback
import time as _real_time
from typing import Any, Callable

from . import codes
from . import compute_stats as _compute_stats
from .chiplock import ChipLock, describe, holder as _chiplock_holder

log = logging.getLogger("sayguard.chip_session")

VALID_USERS = ("detector", "verifier", "open_vocab", "llm", "asr",
               "gate_faces", "gate_face_id", "gate_clip")      # the door check's three models (sayguard/gate.py)
REOPEN_EVERY_S = 3.0
SLOW_REOPEN_EVERY_S = 30.0
LOADING_WINDOW_S = 120.0
MAX_TIMEOUTS = 3
CLOSE_WAIT_S = 5.0     # how long handle.close() waits for a run that is still inside use()
EXIT_WAIT_S = 10.0     # how long the release at process exit waits for a lock somebody else holds
STATUS_WAIT_S = 0.25   # how long status() waits for a session that is busy opening the chip or building a model

_NO_DRIVER = (
    "HAILO_DRIVER_NOT_INSTALLED",
    "HAILO_INVALID_DRIVER_VERSION",
    "HAILO_DRIVER_INVALID_RESPONSE",
    "HAILO_DRIVER_INVALID_IOCTL",
)
_UNPLUGGED = ("HAILO_OUT_OF_PHYSICAL_DEVICES", "HAILO_DEVICE_NOT_CONNECTED")
_MAX_EPOCH = 32_503_680_000.0
_UNSET = object()
# a model that will not build for one of these is the chip's fault, not the model's: the VDevice is dropped and reopened
_DEVICE_CODES = (codes.UNPLUGGED, codes.LOADING, codes.BUSY, codes.FAULT, codes.NO_DRIVER)


_time = _real_time   # the clock of the whole session; a test replaces this name to move time


def _get_time():
    return _time


def _get_holder() -> dict | None:
    return _chiplock_holder()


def _since(value) -> float | None:
    """The lock file's "since" as a time, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not 0 < value < _MAX_EPOCH:
        return None
    return float(value)


class ChipBusy(RuntimeError):
    """The ChipLock is held by another process. str() is the whole description (for the log);
    .holder is the part status() may show: {"since"}, or None when the lock says nothing useful."""

    def __init__(self, held):
        if not isinstance(held, dict):
            held = {}
        try:
            text = describe(held)
        except Exception:
            text = "someone"
        super().__init__(f"UGen300 in use by {text}")
        since = _since(held.get("since"))
        self.holder = ({"since": since} if since else None)


def without_frames(exc: BaseException) -> BaseException:
    """`exc` without the tracebacks that keep the frames (and so the locals: the model, its bindings, its buffers)
    of the run alive. The error handler of a run must not hold the model when the session releases the VDevice."""
    seen = 0
    e: BaseException | None = exc
    while e is not None and seen < 10:
        e.__traceback__ = None
        e = e.__cause__ or e.__context__
        seen += 1
    return exc


class ChipRunError(Exception):
    """Raised inside the function given to Handle.run(): "this failure is the chip's". `error` is the original."""

    def __init__(self, error: BaseException):
        super().__init__(str(error))
        self.error = error


class ChipUnavailable(Exception):
    """The UGen300 chip or a requested model cannot run right now.

    Attributes:
        code: status code (docs/INTERFACES.md, Section 6)
        message: human readable explanation
        retry_in_s: estimated seconds until retry is possible, or None
        holder: information about another process holding the chip, or None
    """

    def __init__(self, code: str, message: str, retry_in_s: float | int | None = None, holder: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_in_s = retry_in_s
        self.holder = holder


def classify(e: BaseException, *, loading_window: bool, running: bool = False) -> tuple[str, str, dict | None]:
    """(code, message for the status page, holder) for a failure of opening the chip, or of a run if `running`.

    What a failure shows as in status()["code"] (docs/INTERFACES.md, section 6; the constants are in codes.py).
    HailoRT's pyhailort puts the hailo_status name in the message of the exception it raises, for example
    "libhailort failed with error: 98 (HAILO_LIBUSB_FAILURE)", and the codes below are told apart by that name.
    Seen on the UGen300 with HailoRT 5.3.2: HAILO_LIBUSB_FAILURE (the second opener while another program holds
    the chip) and HAILO_OUT_OF_PHYSICAL_DEVICES (docs/UGEN300.md). Not seen, taken from the task and from
    hailort.h: HAILO_DEVICE_IN_USE, HAILO_DEVICE_NOT_CONNECTED, the four driver names, HAILO_INVALID_HEF and
    HAILO_HEF_NOT_COMPATIBLE_WITH_DEVICE. If a message carries only the number, or a status has an exception
    class whose message leaves the name out (HailoRTTimeout is one), it is not told apart and ends up as error
    (or, during a run, fault).

    status()["error"] never holds a file path (it is readable over the LAN): the text is cut down to the file
    name here. The log has the whole text.

      no_runtime  ImportError while importing hailo_platform: no HailoRT wheel, or a wheel without the names we
                  use. Does not retry.
      no_model    FileNotFoundError: the HEF is not there. A HEF that is there but that HailoRT refuses
                  (HAILO_INVALID_HEF, HAILO_HEF_NOT_COMPATIBLE_WITH_DEVICE) is not "missing", so it is error.
                  Does not retry.
      busy        the ChipLock is held by another process (status adds holder: since, never who or the command
                  line, because /api/state can be read over the LAN; the log has the whole description);
                  HAILO_DEVICE_IN_USE (a program that does not use the ChipLock, no holder known);
                  HAILO_LIBUSB_FAILURE once the loading window has passed. "holder" is left out when nobody is
                  known or when the lock does not say when it was taken.
      loading     HAILO_LIBUSB_FAILURE within LOADING_WINDOW_S of the first user of the session attaching, or of
                  the device coming back after it was unplugged. Python only ever sees HAILO_LIBUSB_FAILURE
                  (hailortcli shows LIBUSB_ERROR_ACCESS). Keeps retrying like busy; never permanent. status()
                  turns it into busy once the window has passed, even if nobody asks in between.
      unplugged   HAILO_OUT_OF_PHYSICAL_DEVICES, HAILO_DEVICE_NOT_CONNECTED. HailoRT does not say who else has
                  the chip, so a program that holds it without taking the ChipLock (hailortcli, another
                  Python) can also end up here. There is no separate device scan: opening the device raises
                  these when none is there, so a scan would find nothing more.
      no_driver   HAILO_DRIVER_NOT_INSTALLED, HAILO_INVALID_DRIVER_VERSION, HAILO_DRIVER_INVALID_RESPONSE,
                  HAILO_DRIVER_INVALID_IOCTL: the driver is missing, or not the one this HailoRT needs, and the
                  fix is the same. Retries, slowly (SLOW_REOPEN_EVERY_S). What Python reports when the Hailo USB
                  service on Windows is stopped has not been seen on the chip, so nothing else is guessed to be
                  this.
      fault       during a run (not while opening): MAX_TIMEOUTS timeouts in a row, or an error whose message
                  names none of the statuses above. (An error during a run that does name one, say the device
                  was unplugged, is reported as that code.) The session is dropped and opened again; if that
                  fails, the reason for that failure replaces this.
      error       everything else, with the message in "error": a HEF HailoRT refuses, an out-of-memory, an
                  internal HailoRT failure, an error nobody has listed above.

    The loading window starts when the first handle attaches to a session that has none (B4's rebuild stops the
    old pipeline before it builds the new one, so it starts again then).

    A failure while building one model (create_infer_model and the like) that names none of the device codes
    (unplugged, loading, busy, fault, no_driver), say a HEF that HailoRT refuses, marks only that handle: the
    VDevice and the other models stay as they are and are not opened again. This differs from main (before
    ChipSession, hailo_backend opened the chip and built its one model as a single step, so any build failure let
    go of the VDevice and the ChipLock and the next try opened both again). A device code while building drops
    the whole session, which is opened again like after a failed open.
    """
    code, message, held = _classify_raw(e, loading_window=loading_window, running=running)
    return code, codes.scrub_paths(message)[:300], held


def _classify_raw(e: BaseException, *, loading_window: bool, running: bool) -> tuple[str, str, dict | None]:
    text = str(e) or type(e).__name__
    if isinstance(e, ChipBusy):
        held = e.holder
        if held is None:
            return codes.BUSY, "UGen300 is in use by another process", None
        when = f" since {_get_time().strftime('%H:%M', _get_time().localtime(held['since']))}" if held["since"] else ""
        return codes.BUSY, f"UGen300 is in use by another process{when}", held
    if isinstance(e, ImportError):
        return codes.NO_RUNTIME, f"{type(e).__name__}: {e}", None
    if isinstance(e, FileNotFoundError):
        return codes.NO_MODEL, f"{type(e).__name__}: {e}", None
    if any(n in text for n in _NO_DRIVER):
        return codes.NO_DRIVER, f"Hailo driver missing or not matching HailoRT ({text})", None
    if any(n in text for n in _UNPLUGGED):
        return codes.UNPLUGGED, f"UGen300 not found, unplugged or restarting ({text})", None
    if "HAILO_DEVICE_IN_USE" in text:
        return codes.BUSY, f"UGen300 is in use by another program ({text})", None
    if "HAILO_LIBUSB_FAILURE" in text and not running:
        if loading_window:
            return codes.LOADING, f"UGen300 is still loading ({text})", None
        return codes.BUSY, f"UGen300 is busy or restarting ({text})", None
    return (codes.FAULT if running else codes.ERROR), text, None


class _Status:
    __slots__ = ("code", "error", "holder", "expiry", "detail")

    def __init__(
        self,
        code: str,
        error: str | None,
        holder: dict | None,
        expiry: tuple | None = None,
        detail: str | None = None,
    ):
        self.code = code
        self.error = error
        self.holder = holder
        self.expiry = expiry
        self.detail = detail


class Handle:
    """A client model's handle to the shared VDevice."""

    def __init__(
        self,
        session: ChipSession,
        user: str,
        build_fn: Callable[[Any], Any],
        release_fn: Callable[[Any], None],
    ):
        self._session = session
        self.user = user
        self.build_fn = build_fn
        self.release_fn = release_fn
        self._built: Any = None
        self._build_st = _Status(codes.OK, None, None)
        self._closed = False
        self._lock = threading.RLock()
        self._timeouts = 0
        self._close_pending = False
        self._next_build = 0.0          # a refused model is tried again after this (monotonic time)
        self._run_thread: int | None = None     # the thread that is inside use() now
        self._run_gen: int | None = None        # the VDevice (generation) the last run used

    @contextlib.contextmanager
    def use(self, timeout_s: float | None = None):
        """Context manager yielding the built model.

        Raises:
            ChipUnavailable: if closed, chip unavailable, or build failed.
            TimeoutError: if handle is locked by another thread past timeout_s.

        Do not call use() of another handle from inside this one when that handle's model is not built yet: its
        build (or the reopen that comes with it) may have to wait for the runs that are going, this one included
        (up to 5 s; after that the models are released under the runs that are going). Take the models one after
        the other instead.
        """
        built = self._enter_run(timeout_s)
        try:
            yield built
            self._timeouts = 0
        finally:
            built = None                    # the model is not ours any more once the run is marked as over
            self._exit_run()

    def _enter_run(self, timeout_s: float | None = None) -> Any:
        """Take the handle and the model, with the user marked active. Pair with _exit_run()."""
        if self._closed:
            raise ChipUnavailable(codes.LOADING, "closed", retry_in_s=2)
        acquired = self._lock.acquire(timeout=-1 if timeout_s is None else timeout_s)
        if not acquired:
            raise TimeoutError(f"Handle for {self.user} is busy")
        try:
            if self._closed or self._close_pending:     # a close() is waiting: no new run starts under it
                raise ChipUnavailable(codes.LOADING, "closed", retry_in_s=2)
            built = self._session._begin_run(self)      # the model and "this user is active", taken together
        except BaseException:
            self._leave_handle()
            raise
        self._run_thread = threading.get_ident()
        return built

    def _exit_run(self) -> None:
        self._run_thread = None
        try:
            self._session._mark_active(self.user, False)
        finally:
            self._leave_handle()

    def _leave_handle(self) -> None:
        # A close() is waiting (or gave up waiting) for this run: the handle is marked closed BEFORE the lock is let
        # go, so a run waiting for the lock (the lock is not first come, first served) cannot start on a model that
        # is released right after.
        pending = self._close_pending
        if pending:
            self._close_pending = False
            self._closed = True
        self._lock.release()
        if pending:
            self._session._detach(self)

    def failed(self, exc: BaseException) -> None:
        """Report a failure during a run to the session: the models are released, then the VDevice, and the next
        use() opens the chip again.

        Call it OUTSIDE use(), and after the frame that held the model has been left (a local `model`, or the
        traceback of `exc`, keeps the model alive, and a model that is still alive when the VDevice is released
        resets the device): Handle.run() does that. Called inside use() it does not wait for its own run, but it
        releases the model under that run's feet. A report about a VDevice that has been reopened since is ignored."""
        if type(exc).__name__ == "HailoRTTimeout":     # as A1: the builtin TimeoutError (use(timeout_s)) is not the chip's
            self._timeouts += 1
            if self._timeouts < MAX_TIMEOUTS:
                return
        self._timeouts = 0
        inside = self._run_thread == threading.get_ident()
        self._session._handle_fault(exc, user=self.user, skip_user=self.user if inside else None,
                                    generation=self._run_gen)

    def run(self, fn: Callable[[Any], Any], after_failed: Callable[[BaseException], None] | None = None) -> Any:
        """`with self.use() as model: return fn(model)`, with the chip's failures handled the safe way.

        `fn` raises ChipRunError(e) for a failure that is the chip's (anything else it raises, a parsing error say,
        passes through and is not reported). The session is told (failed()) only after fn's frame, and with it the
        model, the bindings and the buffers, is gone and the error carries no traceback; then `e` is raised
        (after `after_failed(e)`, if given). ChipUnavailable from use() passes through."""
        value, error = self._run_guarded(fn)
        if error is not None:
            self.failed(error)
            if after_failed is not None:
                after_failed(error)
            raise error
        return value

    def _run_guarded(self, fn: Callable[[Any], Any]):
        # No local here holds the model: the run is marked as over (and a fault in another thread may release the
        # VDevice) only after this frame and fn's are gone, or the model would still be alive at that moment.
        box = [self._enter_run()]
        try:
            try:
                value = fn(box.pop())
                self._timeouts = 0         # a run that went through ends a series of timeouts
                return value, None
            except ChipRunError as e:
                error = without_frames(e.error)
                e.__traceback__ = None
                return None, error
            except BaseException as e:
                traceback.clear_frames(e.__traceback__)   # fn's frame, with the model, is not kept by the error
                raise
        finally:
            self._exit_run()

    def close(self) -> None:
        """Drop this handle's reference. Safe to call repeatedly.

        A run of this handle that is still inside use() is waited for (up to CLOSE_WAIT_S). If it is still running
        then, the handle is marked closed (no new use()) and the run releases it when it ends: the model is never
        pulled away from a running job."""
        self._close_pending = True      # before the wait: a run that ends in the gap after the wait releases it
        acquired = self._lock.acquire(timeout=CLOSE_WAIT_S)
        if not acquired:
            if not self._closed:
                self._closed = True
                log.warning("Handle.close(): the %s run is still going; it releases the handle when it ends", self.user)
            return
        try:
            self._close_pending = False
            if self._closed:
                return
            self._closed = True
        finally:
            self._lock.release()
        self._session._detach(self)

    def retry_while_idle(self) -> None:
        self._session._retry_while_idle(self)

    def wait_ready(self, seconds: float) -> bool:
        """Wait up to `seconds` for the chip and this handle's model to be ready."""
        return self._session.wait_ready(seconds, handle=self)


class ChipSession:
    """Manages the single VDevice and ChipLock for the current process."""

    def __init__(self, group_id: str | None = None):
        self.group_id = group_id
        self._lock = threading.RLock()
        self._open_lock = threading.RLock()  # opening the chip and loading models; see the note at attach()
        self._cond = threading.Condition(self._lock)
        self._vdevice = None
        self._chip_lock: ChipLock | None = None
        self._handles: set[Handle] = set()
        self._building = 0
        self._faulted = False
        self._generation = 0           # +1 for every VDevice opened: a failure report names the one it ran on
        self._exiting = False          # the exit hook has run: nothing opens the chip again
        self._opening = False          # _try_open is running: the ChipLock may be ours before `_chip_lock` is set
        self._st = _Status(codes.DISABLED, None, None, None)
        self._window_from = _get_time().monotonic()
        self._next_open = 0.0
        self._active: dict[str, int] = {}
        self._releasing = 0            # models being freed while others stay (_quiet): no run starts meanwhile
        self._last_status: dict | None = None

    @contextlib.contextmanager
    def _quiet(self):
        """`_lock` held: free one model while the others stay. No run starts inside, and the runs that are going are
        waited for first (up to CLOSE_WAIT_S, as a fault does). On the UGen300 (HailoRT 5.3.2) a model freed while
        another model's job was on the chip hung both: the CLIP verifier's model, freed by Pipeline.stop() during a
        detector batch, never finished going and the detector's job timed out (A10), so a rebuild or a shutdown
        never ended. The wait lets `_lock` go: a model is taken off its handle only inside, after it, or a fault
        could release the VDevice meanwhile while the model was alive (`_open_lock` keeps a fault out of the stale
        build path)."""
        self._releasing += 1
        try:
            self._wait_active(CLOSE_WAIT_S)
            yield
        finally:
            self._releasing -= 1
            self._cond.notify_all()

    def _classify(self, e: Exception, running: bool) -> _Status:
        now = _get_time().monotonic()
        window_s = LOADING_WINDOW_S
        result = classify(e, loading_window=now - self._window_from <= window_s, running=running)
        if self._st.code == codes.UNPLUGGED and result[0] != codes.UNPLUGGED:
            self._window_from = now
            result = classify(e, loading_window=True, running=running)
        expiry = None
        if result[0] == codes.LOADING:
            expiry = (self._window_from + window_s, *classify(e, loading_window=False, running=running))
        return _Status(*result, expiry, detail=str(e))

    # Locking. `_lock` only protects the session's state and is held for short moments (plus the release of
    # models in _drop). Opening the VDevice and loading a model take seconds, so they run under `_open_lock`
    # alone: use() of a ready handle, close(), status() and the other handles are not held up by them.
    # Order: `_open_lock` first, then `_lock`; never take `_open_lock` while holding `_lock`.

    def attach(self, user: str, build: Callable[[Any], Any], release: Callable[[Any], None]) -> Handle:
        """Attach a component to the shared VDevice.

        user must be one of VALID_USERS: 'detector', 'verifier', 'open_vocab', 'llm', 'asr', and the door check's
        'gate_faces', 'gate_face_id', 'gate_clip'.
        The first attach acquires ChipLock and opens VDevice.
        build(vdevice) returns the model (anything but None: None means "not built"); release(model) frees it.
        Returns a Handle.
        """
        if user not in VALID_USERS:
            raise ValueError(f"Invalid user {user!r}, must be one of {VALID_USERS}")
        handle = Handle(self, user, build, release)
        with self._lock:
            if not self._handles:      # the first user of a session: the "loading" window starts now (B4 rebuild)
                self._window_from = _get_time().monotonic()
            self._handles.add(handle)
            self._building += 1
        failed = True
        try:
            with self._open_lock:
                with self._lock:
                    want_open = (self._vdevice is None and self._st.code != codes.NO_RUNTIME
                                 and _get_time().monotonic() >= self._next_open)
                if want_open:
                    self._try_open()
                self._build_handle(handle)
            failed = False
        except BaseException as e:
            traceback.clear_frames(e.__traceback__)       # build_fn's frame (a half-built model) is not kept alive
            raise
        finally:
            with self._lock:
                self._building -= 1
            if failed:                     # whatever went wrong: no handle that nobody can close is left behind
                self._detach(handle)
        return handle

    def _try_open(self) -> None:
        """Open the VDevice. `_open_lock` held, `_lock` not held (the open takes as long as the USB device needs)."""
        with self._lock:
            if self._exiting:
                self._st = _Status(codes.DISABLED, "the process is exiting", None, None)
                return
            self._next_open = _get_time().monotonic() + REOPEN_EVERY_S
            group_id = self.group_id
            self._opening = True
        chip_lock = None
        vdevice = None
        try:
            from hailo_platform import HailoSchedulingAlgorithm, VDevice     # ImportError: classified as no_runtime
            chip_lock = ChipLock()
            if not chip_lock.acquire():
                raise ChipBusy(_get_holder() or {})
            params = VDevice.create_params()
            params.scheduling_algorithm = HailoSchedulingAlgorithm.ROUND_ROBIN
            if group_id:
                try:
                    params.group_id = group_id
                except AttributeError as e:
                    log.warning("this HailoRT's VDevice params take no group_id (%s): group %r is not used", e, group_id)
            vdevice = VDevice(params)
        except Exception as e:
            self._open_failed(e, vdevice, chip_lock)
            return
        except BaseException:                   # KeyboardInterrupt and the like: leave no half-open state behind
            with self._lock:
                self._opening = False
            self._release_partial(vdevice, chip_lock)
            raise

        with self._lock:
            self._opening = False
            self._chip_lock = chip_lock
            self._vdevice = vdevice
            self._faulted = False
            self._generation += 1
            self._st = _Status(codes.OK, None, None)
            for h in self._handles:
                h._timeouts = 0                 # as main: timeouts of the VDevice before are not counted again
            self._cond.notify_all()

    def _open_failed(self, e: Exception, vdevice, chip_lock) -> None:
        """_try_open failed with an ordinary error: the status, and what was opened is let go."""
        with self._lock:
            st = self._classify(e, running=False)
            if st.code in (codes.NO_RUNTIME, codes.NO_MODEL):
                self._next_open = math.inf
            elif st.code == codes.NO_DRIVER:
                self._next_open = _get_time().monotonic() + SLOW_REOPEN_EVERY_S
            self._st = st
            self._opening = False
        self._release_partial(vdevice, chip_lock)

    def _release_partial(self, vdevice, chip_lock) -> None:
        """Let go of a VDevice and a ChipLock that were opened but never stored (a failed or interrupted open)."""
        if vdevice is not None:
            try:
                vdevice.release()
            except Exception:
                pass
        if chip_lock is not None:
            try:
                chip_lock.release()
            except Exception:
                log.warning("error releasing chiplock", exc_info=True)

    def _build_handle(self, handle: Handle) -> None:
        """Build one handle's model. `_open_lock` held, `_lock` not held (loading a HEF takes seconds)."""
        with self._lock:
            vdevice = self._vdevice
            # already built: a reopen that ran while this handle waited for `_open_lock` built it. Building it again
            # would leave the first model with nobody to release it.
            if vdevice is None or handle._closed or handle._built is not None:
                return
        device_error = False
        try:
            built = handle.build_fn(vdevice)
            if built is None:
                raise TypeError("the model build function returned None (it must return the model)")
        except Exception as e:
            # The traceback holds build_fn's frame and so a half-built model (create_infer_model() done, configure()
            # failed): it goes now, and the VDevice is released only after this block is left (exc_info is gone then).
            without_frames(e)
            with self._lock:
                now = _get_time().monotonic()
                st = self._classify(e, running=False)
                handle._built = None
                if st.code not in _DEVICE_CODES:
                    handle._build_st = st                       # the model itself was refused: only this handle
                    handle._next_build = now + REOPEN_EVERY_S   # is not rebuilt on every frame
                else:
                    # the chip, not the model: the VDevice is no good any more. Drop it; the next use() reopens it.
                    # The reason is the session's alone (a reopen that fails later replaces it, and a successful one
                    # rebuilds every handle): kept on the handle it would hide the newer reason from its status().
                    handle._build_st = _Status(codes.OK, None, None)
                    self._faulted = True
                    self._st = st
                    self._next_open = now + REOPEN_EVERY_S
                    device_error = True
            del e
            built = None
        except BaseException as e:
            traceback.clear_frames(e.__traceback__)       # build_fn's frame (a half-built model) is not kept alive
            raise
        if built is None:
            if device_error:
                with self._lock:
                    self._wait_active(5.0)      # the models of runs that are going are not pulled away
                    self._drop_held()
            return
        stale = False
        with self._lock:
            if handle._closed or self._vdevice is not vdevice:
                stale = True              # the handle was closed while its model was loading
            else:
                handle._built = built
                handle._build_st = _Status(codes.OK, None, None)
                handle._next_build = 0.0
        if stale:
            with self._lock, self._quiet():     # the other models may be running: see _quiet
                self._release_model(handle, built)
                del built
        else:
            del built

    def _begin_run(self, handle: Handle) -> Any:
        """The model of `handle`, with its user marked active, in one critical section: a fault from another
        thread cannot release the model between "is ready" and "is in use" (_handle_fault waits for the active
        runs). Reopens the chip or rebuilds the model first when that is due. Raises ChipUnavailable."""
        attempted = False
        for _ in range(3):
            with self._lock:
                while self._releasing:          # a model is being freed (_quiet): no job goes onto the chip meanwhile
                    self._cond.wait(timeout=0.2)
                now = _get_time().monotonic()
                if self._vdevice is not None and not self._faulted:
                    if handle._built is not None:
                        self._mark_active(handle.user, True)
                        handle._run_gen = self._generation
                        return handle._built
                    bst = handle._build_st
                    if bst.code != codes.OK and (
                        attempted or bst.code in (codes.NO_RUNTIME, codes.NO_MODEL) or now < handle._next_build
                    ):
                        raise ChipUnavailable(bst.code, bst.error or "Model build failed",
                                              retry_in_s=None, holder=bst.holder)
                elif attempted or now < self._next_open:
                    raise ChipUnavailable(self._st.code, self._st.error or "UGen300 not available",
                                          retry_in_s=self._retry_in_s(), holder=self._st.holder)
            with self._open_lock:
                self._prepare_locked(handle)
            attempted = True
        raise ChipUnavailable(codes.LOADING, "the chip changed while the run was starting", retry_in_s=1)

    def _retry_while_idle(self, handle: Handle) -> None:
        """Retry a due USB open on the pipeline thread, without starting an inference."""
        if not self._open_lock.acquire(blocking=False):
            return
        try:
            with self._lock:
                if (handle._closed or handle._close_pending or self._exiting or self._vdevice is not None
                        or self._st.code not in (codes.UNPLUGGED, codes.LOADING, codes.BUSY)
                        or _get_time().monotonic() < self._next_open):
                    return
            self._prepare_locked(handle)
            with self._lock:
                if self._vdevice is None:
                    # Leave a full interval after a slow failure, and give another process time to finish.
                    delay = SLOW_REOPEN_EVERY_S if self._st.code == codes.BUSY else REOPEN_EVERY_S
                    self._next_open = max(self._next_open, _get_time().monotonic() + delay)
        finally:
            self._open_lock.release()

    def _prepare_locked(self, handle: Handle) -> None:
        """Reopen the chip and rebuild every model, or rebuild this handle's. `_open_lock` held."""
        with self._lock:
            reopen = self._faulted or self._vdevice is None
            if reopen and _get_time().monotonic() < self._next_open:
                return
            if not reopen and handle._built is not None:
                return
        if not reopen:
            self._build_handle(handle)
            return
        self._try_open()
        with self._lock:
            if self._vdevice is None:
                return
            handles = [h for h in self._handles if not h._closed]
        for h in handles:
            self._build_handle(h)

    def _wait_active(self, timeout: float = 5.0, skip_user: str | None = None) -> None:
        """Wait for the runs that are going (`_lock` held). `skip_user`: one run of that user is the caller's own."""
        deadline = _get_time().monotonic() + timeout
        while any(count - (1 if user == skip_user else 0) > 0 for user, count in self._active.items()):
            remaining = deadline - _get_time().monotonic()
            if remaining <= 0:
                log.warning("Timed out waiting for active handles to finish before drop")
                break
            self._cond.wait(timeout=min(0.2, remaining))

    def _handle_fault(self, exc: BaseException, user: str | None = None, skip_user: str | None = None,
                      generation: int | None = None) -> None:
        with self._open_lock:
            with self._lock:
                if generation is not None and generation != self._generation:
                    log.info("a failure of a VDevice that has been reopened since is ignored: %s", exc)
                    return
                if self._vdevice is None:
                    log.info("a failure of a VDevice that is already released is ignored: %s", exc)
                    return
                self._faulted = True
                st = self._classify(exc, running=True)
                self._st = st
                self._next_open = 0.0        # as before (A1): the next use() opens the chip again at once
                self._wait_active(5.0, skip_user)
                self._drop_held()

    def _drop(self, wait_s: float | None = None) -> None:
        """Release everything (see _drop_held). With `wait_s`, gives up (and logs) instead of waiting for a
        lock that somebody else holds for longer than that: used when the process is exiting."""
        start = _real_time.monotonic()
        if not self._open_lock.acquire(timeout=-1 if wait_s is None else wait_s):
            log.warning("could not take the chip session lock to release the chip; leaving it to process exit")
            return
        try:
            left = None if wait_s is None else max(0.0, wait_s - (_real_time.monotonic() - start))
            self._drop_held(lock_wait_s=left)
        finally:
            self._open_lock.release()

    def _drop_held(self, lock_wait_s: float | None = None) -> None:
        """Release all model handles, garbage collect, and release VDevice and ChipLock. `_open_lock` held.
        Order is strictly:
          1. handle.release_fn(built)
          2. gc.collect()
          3. vdevice.release()
          4. chip_lock.release()
        Never call shutdown().
        """
        if not self._lock.acquire(timeout=-1 if lock_wait_s is None else lock_wait_s):
            log.warning("could not take the chip session lock to release the chip; leaving it to process exit")
            return
        try:
            self._drop_locked()
        finally:
            self._lock.release()

    def _drop_locked(self) -> None:
        """The body of _drop_held; `_lock` is held."""
        if True:
            for h in list(self._handles):
                built, h._built = h._built, None
                if built is not None:
                    self._release_model(h, built)
                    del built
            gc.collect()
            if self._vdevice is not None:
                try:
                    self._vdevice.release()
                except Exception:
                    log.warning("error releasing vdevice", exc_info=True)
                self._vdevice = None
            if self._chip_lock is not None:
                try:
                    self._chip_lock.release()
                except Exception:
                    log.warning("error releasing chiplock", exc_info=True)
                self._chip_lock = None
            self._cond.notify_all()

    @staticmethod
    def _release_model(handle: Handle, built: Any) -> None:
        """handle.release_fn(built), whatever it raises. Logged as text: a log record that kept the traceback would
        keep `built` (a model) alive in a buffering handler, and a model that is alive when the VDevice goes resets
        the device."""
        try:
            handle.release_fn(built)
        except Exception as e:
            without_frames(e)
            log.warning("error in handle release_fn: %s", repr(e))     # text: the record must not hold `e`

    def _detach(self, handle: Handle) -> None:
        with self._lock:
            handle._closed = True       # a handle that is out of the session must not be built again (a use() racing close())
            if handle._built is not None:
                with self._quiet():         # the other models' jobs are off the chip while this one goes
                    # taken only after the wait (which lets `_lock` go): a fault that drops the chip meanwhile
                    # releases it with the others, and no model of ours is alive when the VDevice goes
                    built, handle._built = handle._built, None
                    if built is not None:
                        self._release_model(handle, built)
                    del built
            self._handles.discard(handle)
            last = not self._handles and self._building == 0
            self._cond.notify_all()
        if not last:
            return
        with self._open_lock:
            with self._lock:
                if self._handles or self._building:
                    return
                self._drop_held()
                self._st = _Status(codes.DISABLED, None, None, None)
                self._faulted = False
                # a later attach (B4 rebuilds the pipeline, and with it the detector) opens the chip again at once
                self._next_open = 0.0
                self._cond.notify_all()

    def _mark_active(self, user: str, active: bool) -> None:
        with self._lock:
            current = self._active.get(user, 0)
            if active:
                self._active[user] = current + 1
            else:
                new_val = max(0, current - 1)
                if new_val == 0:
                    self._active.pop(user, None)
                else:
                    self._active[user] = new_val
            if (current > 0) != (self._active.get(user, 0) > 0):
                # the user's first job started or its last one ended: GET /api/compute's chip_busy (compute_stats).
                # Under our lock, so one user's edges arrive in order; the clock takes only its own leaf lock.
                try:
                    _compute_stats.CHIP_BUSY.edge(user, active)
                except Exception:       # bookkeeping must never fail a run
                    log.debug("chip busy bookkeeping failed", exc_info=True)
            self._cond.notify_all()

    def _retry_in_s(self) -> int | None:
        next_open = self._next_open
        if next_open != math.inf:
            return round(max(0.0, next_open - _get_time().monotonic()))
        return None

    def status(self) -> dict:
        """Return the chip object as defined in docs/INTERFACES.md Section 7.
        Keys: code, owner, holder, users, active, generating.

        Opening the VDevice and building a model take the session lock for as long as the USB device and the HEF
        need. status() (so /api/state) waits for it only STATUS_WAIT_S and then answers with the last status it
        gave, or `loading` when it has given none, instead of waiting behind a slow open.
        """
        # the lock file is read before the session lock is taken (file I/O); only when it is likely to be needed
        held_by_file = _get_holder() if (self._vdevice is None or self._faulted or not self._handles) else _UNSET
        if not self._lock.acquire(timeout=STATUS_WAIT_S):
            last = self._last_status
            if last is not None:
                return dict(last)
            return {"code": codes.LOADING, "owner": "self", "holder": None, "users": [], "active": [],
                    "generating": False}
        try:
            result = self._status_locked(held_by_file)
            self._last_status = dict(result)
            return result
        finally:
            self._lock.release()

    def _status_locked(self, held_by_file=_UNSET) -> dict:
        def lock_file_holder():
            return _get_holder() if held_by_file is _UNSET else held_by_file

        st = self._st
        code, error, held = st.code, st.error, st.holder
        if getattr(st, "expiry", None) is not None and _get_time().monotonic() > st.expiry[0]:
            code, error, held = st.expiry[1:]

        if not self._handles:
            code = codes.DISABLED
            h = lock_file_holder()
            if h is not None and h.get("unusable"):
                owner = "unknown"
                held = None
            elif h is not None:
                owner = "other"
                since_val = _since(h.get("since"))
                held = {"since": since_val} if since_val else None
            else:
                owner = "none"
                held = None
        elif self._vdevice is not None and not self._faulted:
            code = codes.OK
            owner = "self"
            held = None
        elif (self._opening and code not in (codes.BUSY, codes.UNPLUGGED)) or self._chip_lock is not None:
            # the ChipLock is ours (opening, or the models are being released after a fault): not "someone else"
            owner = "self"
            held = None
            if self._opening and code == codes.DISABLED:
                code = codes.LOADING
        else:
            if code == codes.BUSY:
                owner = "other"
            elif code == codes.UNPLUGGED:
                owner = "none"
            else:
                h = lock_file_holder()
                if h is not None and h.get("unusable"):
                    owner = "unknown"
                    held = None
                else:
                    owner = "other" if h is not None else "none"

        users = sorted(set(h.user for h in self._handles if not h._closed))
        active = sorted(set(u for u, count in self._active.items() if count > 0))
        generating = bool(set(active) & {"llm", "asr"})

        return {
            "code": code,
            "owner": owner,
            "holder": held,
            "users": users,
            "active": active,
            "generating": generating,
        }

    def wait_ready(self, seconds: float, handle: Handle | None = None) -> bool:
        """Wait up to `seconds` for the session and (optionally) the specified handle."""
        end = _get_time().monotonic() + seconds
        while True:
            fake_sleep = None
            with self._lock:
                if self._exiting or (handle is not None and handle._closed):
                    return False                # nothing will be ready for a closed handle or at process exit
                if self._vdevice is not None and (handle is None or handle._built is not None):
                    return True
                now = _get_time().monotonic()
                if now >= end:
                    break
                if self._next_open == math.inf or (
                    handle is not None and handle._build_st.code in (codes.NO_RUNTIME, codes.NO_MODEL)
                ):
                    return False
                next_try = self._next_open
                if self._vdevice is not None and handle is not None:
                    next_try = handle._next_build        # a refused model is built again after its own back-off
                wait_s = min(max(0.001, next_try - now), end - now)
                t = _get_time()
                if t is not _real_time and hasattr(t, "sleep"):
                    fake_sleep = (t, wait_s)
                else:
                    self._cond.wait(timeout=wait_s)
            if fake_sleep is not None:
                fake_sleep[0].sleep(fake_sleep[1])
            with self._open_lock:
                with self._lock:
                    need_open = self._vdevice is None and _get_time().monotonic() >= self._next_open
                if need_open:
                    self._try_open()
                if handle is not None:
                    with self._lock:
                        need_build = (self._vdevice is not None and handle._built is None
                                      and _get_time().monotonic() >= handle._next_build)
                    if need_build:
                        self._build_handle(handle)
        with self._lock:
            return self._vdevice is not None and (handle is None or handle._built is not None)


_session: ChipSession | None = None
_session_lock = threading.Lock()


def _release_at_exit() -> None:
    """Last resort at process exit: release the models, the VDevice and the ChipLock in the usual order (never
    shutdown()), also when a handle is still referenced somewhere. Every component closes its own handle first."""
    session = _session
    if session is not None:
        session._exiting = True          # a thread that is still running (a daemon) cannot open the chip again
        try:
            # a run that is going (a daemon thread) gets a moment to finish before its model is released
            if session._lock.acquire(timeout=EXIT_WAIT_S):
                try:
                    session._wait_active(min(5.0, EXIT_WAIT_S))
                finally:
                    session._lock.release()
            session._drop(wait_s=EXIT_WAIT_S)
        except Exception:
            log.warning("error releasing the chip at exit", exc_info=True)


def get_session(group_id: str | None = None) -> ChipSession:
    """Return the ChipSession singleton for this process (group_id: the VDevice group, `chip.group_id`)."""
    global _session
    gid = None if group_id is None else str(group_id)      # YAML may give a number
    with _session_lock:
        if _session is None:
            _session = ChipSession(group_id=gid)
        elif gid is not None and gid != _session.group_id:
            if _session._vdevice is None and not _session._opening:
                _session.group_id = gid
            else:
                log.warning("chip.group_id %r is ignored: the VDevice is already open (group %r)", gid, _session.group_id)
        return _session


def _reset_session() -> None:
    """Drop the singleton session and release resources. Used in testing."""
    global _session
    with _session_lock:
        if _session is not None:
            _session._drop()
            _session = None


atexit.register(_release_at_exit)

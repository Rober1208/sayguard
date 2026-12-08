"""What SayGuard measures about itself for the compute-placement monitor (GET /api/compute).

Read-only and cheap, and nothing here talks to the UGen300. HailoRT's own utilization counter
(`Device.query_performance_stats`) is documented as Linux-only, and every read waits out a sampling period; a
second program cannot open the chip at all while SayGuard holds it. So the chip session marks when each model
starts and ends a job on the chip (`ChipSession._mark_active`), and this module turns those edges into the share
of time the chip had SayGuard work in flight.

- chip_busy: over the last 1 s and 5 s, the fraction of time at least one model had a job on the chip ("any"),
  and the same per model (detector, verifier, asr, llm, open_vocab). A job counts from the moment SayGuard hands
  it to the chip session until its result is back. That includes the USB transfers and the host-side steps inside
  the job (the detector's letterbox and box decoding, the same span as `stats.det_batch_ms`): it is how long the
  chip had SayGuard's work, not the chip's internal core utilization. It is a measured chip number: the dashboard
  and the status page do not show it (measured chip numbers are not published; config.hide_chip_numbers).
- process: SayGuard's own CPU as busy cores, and on Windows split by the kind of thread (the module a thread
  started in, and FFmpeg's thread names), with the keys of the monitor's probe: decode, opencv, blas, python, main,
  other. Inside its own process this needs no administrator rights (from outside it does: SayGuard is a service).
- ai_libs: which host AI runtimes are loaded in SayGuard's process (PyTorch, ONNX Runtime, CUDA, ...): none means
  no model runs on the laptop's CPU or GPU. chip_runtime: whether HailoRT (the UGen300's library) is loaded.
- http: established connections to SayGuard's web server, all of them and those from this PC, without the request
  that asks.
- chip_perf: the UGen300's own numbers (neural-network core, its CPU, its memory) from HailoRT, read in a thread of
  chip_perf.py through a small DLL and ctypes, so that no Python thread waits for it; "not_installed" without it.
"""
from __future__ import annotations

import collections
import logging
import os
import sys
import threading
import time

log = logging.getLogger("sayguard.compute_stats")

KEEP_S = 30.0          # how far back finished jobs are kept
WINDOWS_S = (1.0, 5.0)
LIBS_EVERY_S = 60.0    # the loaded modules change rarely (a model loads its runtime once)

HOST_AI_RUNTIMES = [
    ("PyTorch", ["torch_cpu", "torch_python", "torch_cuda", "c10.dll"]),
    ("ONNX Runtime", ["onnxruntime"]),
    ("CUDA", ["cudart", "cublas", "cudnn", "nvcuda.dll"]),
    ("OpenVINO", ["openvino"]),
    ("DirectML", ["directml"]),
    ("TensorFlow", ["tensorflow"]),
    ("CTranslate2", ["ctranslate2"]),
    ("llama.cpp", ["ggml", "llama.dll"]),
]
CHIP_RUNTIME = ["hailort", "_pyhailort"]


class BusyClock:
    """Busy stretches per chip user, from the edges ChipSession reports (a user's first job starts, its last ends).

    `edge` is called with ChipSession's lock held, so the edges of one user arrive in order; this class takes only
    its own lock (a leaf: it never calls out)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._open: dict[str, float] = {}                       # user -> start of its current busy stretch
        self._done: dict[str, collections.deque] = {}           # user -> deque of (start, end)
        self._any_open: float | None = None
        self._any_done: collections.deque = collections.deque()

    def edge(self, user: str, busy: bool) -> None:
        now = self._clock()
        with self._lock:
            if busy:
                if user not in self._open:
                    self._open[user] = now
                if self._any_open is None:
                    self._any_open = now
            else:
                start = self._open.pop(user, None)
                if start is not None:
                    self._done.setdefault(user, collections.deque()).append((start, now))
                if not self._open and self._any_open is not None:
                    self._any_done.append((self._any_open, now))
                    self._any_open = None
            self._trim(now)

    def _trim(self, now: float) -> None:
        lo = now - KEEP_S
        for dq in list(self._done.values()) + [self._any_done]:
            while dq and dq[0][1] < lo:
                dq.popleft()

    @staticmethod
    def _share(done, open_start, lo: float, now: float, window: float) -> float:
        t = 0.0
        for s, e in done:
            if e > lo:
                t += min(e, now) - max(s, lo)
        if open_start is not None:
            t += now - max(open_start, lo)
        return max(0.0, min(1.0, t / window))

    def share(self, window_s: float, now: float | None = None) -> dict:
        now = self._clock() if now is None else now
        lo = now - window_s
        with self._lock:
            users = set(self._done) | set(self._open)
            by_user = {u: round(self._share(self._done.get(u, ()), self._open.get(u), lo, now, window_s), 3)
                       for u in sorted(users)}
            return {"any": round(self._share(self._any_done, self._any_open, lo, now, window_s), 3),
                    "by_user": {u: v for u, v in by_user.items() if v > 0 or u in self._open}}

    def reset(self) -> None:
        with self._lock:
            self._open.clear()
            self._done.clear()
            self._any_open = None
            self._any_done.clear()


CHIP_BUSY = BusyClock()


# ------------------------------------------------------------------------------------------------ own threads
def classify(module: str, desc: str) -> str:
    """The kind of a thread of SayGuard's process, from the module it started in and its name (checked on the demo
    laptop: FFmpeg names its frame-decoding threads av:h264:df*, the rest of FFmpeg is built with MinGW and starts
    in msvcrt.dll, OpenCV's pool starts in cv2.pyd, numpy's BLAS pool in libscipy_openblas*.dll, CPython's threads
    and HailoRT's own start in ucrtbase.dll, and the main thread runs the web server)."""
    if desc.startswith("av:"):
        return "decode"
    if module.startswith("opencv_videoio_ffmpeg") or module == "msvcrt.dll":
        return "decode"
    if module == "cv2.pyd":
        return "opencv"
    if "openblas" in module:
        return "blas"
    if module == "ucrtbase.dll":
        return "python"
    if module == "python.exe":
        return "main"
    return "other"


class _Win:
    """Windows calls on SayGuard's own process (GetCurrentProcess: no OpenProcess, no administrator rights)."""

    def __init__(self):
        import ctypes
        import ctypes.wintypes as wt
        self.ctypes, self.wt = ctypes, wt
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.ntdll = ctypes.WinDLL("ntdll")
        self.psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self.k32.GetCurrentProcess.restype = wt.HANDLE
        self.k32.OpenThread.restype = wt.HANDLE
        self.k32.OpenThread.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self.k32.CloseHandle.argtypes = [wt.HANDLE]
        self.k32.LocalFree.argtypes = [ctypes.c_void_p]
        self.k32.LocalFree.restype = ctypes.c_void_p
        self.psapi.EnumProcessModulesEx.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.DWORD]
        self.psapi.GetModuleInformation.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD]
        self.psapi.GetModuleBaseNameW.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.LPWSTR, wt.DWORD]
        self.ntdll.NtQueryInformationThread.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.ULONG, ctypes.c_void_p]
        self.ntdll.NtQueryInformationThread.restype = ctypes.c_long
        self.desc = getattr(self.k32, "GetThreadDescription", None)
        if self.desc:
            self.desc.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
            self.desc.restype = ctypes.c_long

    def modules(self) -> list[tuple[int, int, str]]:
        ctypes, wt = self.ctypes, self.wt
        h = self.k32.GetCurrentProcess()
        arr = (wt.HMODULE * 4096)()
        need = wt.DWORD()
        if not self.psapi.EnumProcessModulesEx(h, arr, ctypes.sizeof(arr), ctypes.byref(need), 3):
            raise OSError(ctypes.get_last_error(), "EnumProcessModulesEx failed")

        class MI(ctypes.Structure):
            _fields_ = [("base", ctypes.c_void_p), ("size", wt.DWORD), ("entry", ctypes.c_void_p)]

        out = []
        for i in range(min(need.value // ctypes.sizeof(wt.HMODULE), 4096)):
            mi = MI()
            name = ctypes.create_unicode_buffer(260)
            self.psapi.GetModuleInformation(h, ctypes.c_void_p(arr[i]), ctypes.byref(mi), ctypes.sizeof(mi))
            self.psapi.GetModuleBaseNameW(h, ctypes.c_void_p(arr[i]), name, 260)
            out.append((mi.base or 0, mi.size, name.value.lower()))
        return out

    def thread(self, tid: int) -> tuple[int | None, str]:
        ctypes, wt = self.ctypes, self.wt
        h = self.k32.OpenThread(0x0040 | 0x0800, False, tid)     # THREAD_QUERY_INFORMATION | ..._LIMITED_...
        if not h:
            return None, ""
        try:
            addr = ctypes.c_void_p()
            st = self.ntdll.NtQueryInformationThread(h, 9, ctypes.byref(addr), ctypes.sizeof(addr), None)
            desc = ""
            if self.desc:
                p = ctypes.c_void_p()
                if self.desc(h, ctypes.byref(p)) >= 0 and p.value:
                    desc = ctypes.wstring_at(p.value) or ""
                    self.k32.LocalFree(p.value)
            return (addr.value if st == 0 else None), desc
        finally:
            self.k32.CloseHandle(h)


class ProcessStats:
    """SayGuard's own CPU (busy cores since the last call), memory, threads, and on Windows CPU per thread kind."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last: tuple[float, float] | None = None
        self._last_threads: dict[int, float] = {}
        self._kind: dict[int, str] = {}
        self._mods: list[tuple[int, int, str]] = []
        self._mods_at = -LIBS_EVERY_S
        self._libs: tuple[list[str], bool] | None = None
        self._win = None
        self._win_error = ""
        if sys.platform == "win32":
            try:
                self._win = _Win()
            except Exception as e:          # never fails the endpoint: the split is just left out
                self._win_error = f"{type(e).__name__}: {e}"

    def _kind_of(self, tid: int) -> str:
        k = self._kind.get(tid)
        if k is None:
            addr, desc = self._win.thread(tid)
            mod = next((n for b, s, n in self._mods if addr and b <= addr < b + s), "")
            k = self._kind[tid] = classify(mod, desc)
        return k

    def sample(self) -> dict:
        import psutil
        with self._lock:
            now = time.monotonic()
            p = psutil.Process()
            with p.oneshot():
                ct = p.cpu_times()
                mem = p.memory_info()
                ths = p.threads()
            cpu = ct.user + ct.system
            out: dict = {"pid": os.getpid(), "rss": mem.rss, "private": getattr(mem, "private", None),
                         "threads": len(ths), "cores": None, "groups": None}
            if self._last is not None and now > self._last[0]:
                out["cores"] = round(max(0.0, (cpu - self._last[1]) / (now - self._last[0])), 3)
            if self._win is not None:
                try:
                    if now - self._mods_at >= LIBS_EVERY_S or not self._mods:
                        self._mods = self._win.modules()
                        self._mods_at = now
                        names = [n for _, _, n in self._mods]
                        found = [label for label, keys in HOST_AI_RUNTIMES if any(k in n for n in names for k in keys)]
                        self._libs = (found, any(k in n for n in names for k in CHIP_RUNTIME))
                    cur = {t.id: t.user_time + t.system_time for t in ths}
                    if self._last is not None and self._last_threads and now > self._last[0]:
                        dt = now - self._last[0]
                        g = collections.defaultdict(lambda: [0.0, 0])
                        for tid, v in cur.items():
                            old = self._last_threads.get(tid, v)
                            if v < old:                    # a new thread got a reused id: look at it again
                                self._kind.pop(tid, None)
                                old = 0.0
                            k = self._kind_of(tid)
                            g[k][0] += max(0.0, v - old) / dt
                            g[k][1] += 1
                        out["groups"] = {k: {"cores": round(v[0], 3), "threads": v[1]} for k, v in g.items()}
                    for tid in [t for t in self._kind if t not in cur]:
                        del self._kind[tid]
                    self._last_threads = cur
                except Exception as e:
                    self._last_threads = {}
                    out["split_error"] = f"{type(e).__name__}: {e}"[:200]
            elif self._win_error:
                out["split_error"] = self._win_error[:200]
            self._last = (now, cpu)
            return out

    def libs(self) -> tuple[list[str] | None, bool | None]:
        with self._lock:
            return (self._libs[0], self._libs[1]) if self._libs is not None else (None, None)


PROCESS = ProcessStats()


def _http(server_port: int | None, requester: tuple[str, int] | None) -> dict | None:
    if not server_port:
        return None
    import psutil
    p = psutil.Process()
    conns = (p.net_connections if hasattr(p, "net_connections") else p.connections)(kind="tcp")
    est = [c for c in conns if c.status == psutil.CONN_ESTABLISHED and c.laddr and c.laddr.port == server_port
           and not (requester and c.raddr and (c.raddr.ip, c.raddr.port) == tuple(requester))]
    local = sum(1 for c in est if c.raddr and c.raddr.ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"))
    return {"clients": len(est), "local": local}


_MODEL_SECTIONS = ("detector", "verifier", "asr", "llm")
_SENSEVOICE_DIR = "@work/models/sensevoice"     # asr.sensevoice_dir's default (sayguard/sensevoice.py)
_SENSEVOICE_HEF = "SenseVoiceSmall_encoder.hef"


def model_files(cfg: dict | None) -> dict:
    """The model file each chip model of the config loads: {section: {"name", "mb"}}. The file name only, never its
    folder (the folders of this PC stay here); the size is what goes to the UGen300."""
    if not isinstance(cfg, dict):
        return {}
    from .config import resolve
    out = {}
    for sect in _MODEL_SECTIONS:
        block = cfg.get(sect)
        hef = block.get("hef") if isinstance(block, dict) else None
        backend = str(block.get("backend") or "").lower() if isinstance(block, dict) else ""
        if sect == "asr" and "sensevoice" in backend:
            # SenseVoice (asr.backend: hailo_sensevoice) names a folder; the chip runs the encoder HEF in it
            hef = str(block.get("sensevoice_dir") or _SENSEVOICE_DIR).rstrip("/\\") + "/" + _SENSEVOICE_HEF
        if not (isinstance(hef, str) and hef and "hailo" in backend):
            continue
        try:
            p = resolve(hef)
            st = os.stat(p)
            out[sect] = {"name": os.path.basename(str(p)), "mb": round(st.st_size / 2**20, 1)}
        except (OSError, ValueError, TypeError):
            out[sect] = {"name": os.path.basename(hef.replace("\\", "/")), "mb": None}
    return out


def snapshot(server_port: int | None = None, requester: tuple[str, int] | None = None, cfg: dict | None = None,
             chip_perf: bool = False) -> dict:
    """Everything above, for GET /api/compute. A part that fails is None with its error; the call never raises.
    chip_perf: also read the chip's own numbers (GET /api/compute?chip=1). Reading them costs the chip something, so
    only a caller that shows them asks: a plain question never touches the chip."""
    out: dict = {"v": 1, "t": time.time()}
    try:
        out["models"] = model_files(cfg)
    except Exception as e:
        out["models"], out["models_error"] = None, f"{type(e).__name__}: {e}"[:200]
    try:
        out["chip_busy"] = {f"{w:g}s": CHIP_BUSY.share(w) for w in WINDOWS_S}
    except Exception as e:
        out["chip_busy"], out["chip_busy_error"] = None, f"{type(e).__name__}: {e}"[:200]
    try:
        out["process"] = PROCESS.sample()
    except Exception as e:
        out["process"], out["process_error"] = None, f"{type(e).__name__}: {e}"[:200]
    out["ai_libs"], out["chip_runtime"] = PROCESS.libs()
    if chip_perf:
        try:
            # the chip's own utilization (chip_perf.py): read in its own thread through ctypes, without the GIL
            from .chip_perf import CHIP_PERF
            out["chip_perf"] = CHIP_PERF.read()
        except Exception as e:
            out["chip_perf"], out["chip_perf_error"] = None, f"{type(e).__name__}: {e}"[:200]
    else:
        out["chip_perf"] = {"state": "not_requested"}
    try:
        out["http"] = _http(server_port, requester)
    except Exception as e:
        out["http"], out["http_error"] = None, f"{type(e).__name__}: {e}"[:200]
    return out

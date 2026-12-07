"""Windows measurements for the compute-placement monitor (no SayGuard knowledge here).

Read-only: it opens processes and threads for query only, reads performance counters, and never touches
the UGen300.  Everything degrades: without administrator rights the per-thread split is left out.
"""
from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wt
import os
import time

import psutil

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_pdh = ctypes.WinDLL("pdh")
_k32.OpenThread.restype = wt.HANDLE
_k32.OpenProcess.restype = wt.HANDLE
_k32.CloseHandle.argtypes = [wt.HANDLE]
_k32.LocalFree.argtypes = [ctypes.c_void_p]
_k32.LocalFree.restype = ctypes.c_void_p
_psapi.EnumProcessModulesEx.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.DWORD]
_psapi.GetModuleInformation.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD]
_psapi.GetModuleBaseNameW.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.LPWSTR, wt.DWORD]
_GetThreadDescription = getattr(_k32, "GetThreadDescription", None)
if _GetThreadDescription:
    _GetThreadDescription.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    _GetThreadDescription.restype = ctypes.c_long
ERROR_ACCESS_DENIED = 5

THREAD_QUERY_INFORMATION = 0x0040
THREAD_QUERY_LIMITED_INFORMATION = 0x0800
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ------------------------------------------------------------------------------------------- thread groups
# How a thread of the SayGuard process is recognised (checked on laptop 2, 12/4):
# - FFmpeg names its frame-decoding threads "av:h264:df0".. (one set per stream);
# - the rest of FFmpeg (demux, network) is built with MinGW and starts its threads in msvcrt.dll;
# - OpenCV's worker pool starts in cv2.pyd; numpy's BLAS pool in libscipy_openblas*.dll;
# - CPython threads and HailoRT's own threads both start in ucrtbase.dll (they cannot be told apart from outside);
# - the main thread (python.exe) runs the web server.
GROUPS = {
    "decode": "Video decoding (FFmpeg)",
    "opencv": "Image processing (OpenCV workers)",
    "blas": "Math library (numpy BLAS)",
    "python": "SayGuard pipeline + HailoRT (Python threads)",
    "main": "Web server (main thread)",
    "other": "Other threads",
}


def _raise_win(code: int):
    if code == ERROR_ACCESS_DENIED:
        raise PermissionError(code)
    raise OSError(code, "temporarily unavailable")


def _modules(pid: int) -> list[tuple[int, int, str]]:
    h = _k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        _raise_win(ctypes.get_last_error())
    try:
        arr = (wt.HMODULE * 4096)()
        need = wt.DWORD()
        if not _psapi.EnumProcessModulesEx(h, arr, ctypes.sizeof(arr), ctypes.byref(need), 3):
            _raise_win(ctypes.get_last_error())

        class MI(ctypes.Structure):
            _fields_ = [("base", ctypes.c_void_p), ("size", wt.DWORD), ("entry", ctypes.c_void_p)]

        out = []
        for i in range(min(need.value // ctypes.sizeof(wt.HMODULE), 4096)):
            mi = MI()
            name = ctypes.create_unicode_buffer(260)
            _psapi.GetModuleInformation(h, ctypes.c_void_p(arr[i]), ctypes.byref(mi), ctypes.sizeof(mi))
            _psapi.GetModuleBaseNameW(h, ctypes.c_void_p(arr[i]), name, 260)
            out.append((mi.base or 0, mi.size, name.value.lower()))
        return out
    finally:
        _k32.CloseHandle(h)


def _thread_info(tid: int) -> tuple[int | None, str]:
    h = _k32.OpenThread(THREAD_QUERY_INFORMATION | THREAD_QUERY_LIMITED_INFORMATION, False, tid)
    if not h:
        return None, ""
    try:
        addr = ctypes.c_void_p()
        st = _ntdll.NtQueryInformationThread(wt.HANDLE(h), 9, ctypes.byref(addr), ctypes.sizeof(addr), None)
        desc = ""
        if _GetThreadDescription:
            p = ctypes.c_void_p()
            if _GetThreadDescription(h, ctypes.byref(p)) >= 0 and p.value:
                desc = ctypes.wstring_at(p.value) or ""
                _k32.LocalFree(p.value)
        return (addr.value if st == 0 else None), desc
    finally:
        _k32.CloseHandle(h)


def classify(module: str, desc: str) -> str:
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


class ProcSampler:
    """CPU (as busy cores), memory and, with administrator rights, CPU per thread group of one process."""

    def __init__(self, proc: psutil.Process):
        self.proc = proc
        self.last_t = None
        self.last_cpu = None
        self.last_threads: dict[int, float] = {}
        self.last_split_t = None
        self.tclass: dict[int, str] = {}
        self.mods: list[tuple[int, int, str]] = []
        self.mods_at = 0.0
        self.split_error = ""

    def _class_of(self, tid: int) -> str:
        c = self.tclass.get(tid)
        if c is None:
            addr, desc = _thread_info(tid)
            mod = next((n for b, s, n in self.mods if addr and b <= addr < b + s), "")
            c = classify(mod, desc)
            self.tclass[tid] = c
        return c

    def sample(self, want_split: bool) -> dict:
        now = time.monotonic()
        with self.proc.oneshot():
            ct = self.proc.cpu_times()
            mem = self.proc.memory_info()
            nthreads = self.proc.num_threads()
        cpu = ct.user + ct.system
        out = {"pid": self.proc.pid, "rss": mem.rss, "private": getattr(mem, "private", None), "threads": nthreads,
               "cores": None, "groups": None}
        if self.last_t is not None:
            out["cores"] = max(0.0, (cpu - self.last_cpu) / (now - self.last_t))
        if want_split:
            if now - self.mods_at > 30 or not self.mods:
                try:
                    self.mods = _modules(self.proc.pid)
                except OSError:
                    pass                      # keep the modules seen last time; try again next sample
                self.mods_at = now
            try:
                ths = {t.id: t.user_time + t.system_time for t in self.proc.threads()}
                if self.last_split_t is not None and self.last_threads:
                    dt = now - self.last_split_t
                    g = collections.defaultdict(lambda: [0.0, 0])
                    for tid, v in ths.items():
                        old = self.last_threads.get(tid, v)
                        if v < old:                       # a new thread got a reused id: classify it again
                            self.tclass.pop(tid, None)
                            old = 0.0
                        k = self._class_of(tid)
                        g[k][0] += max(0.0, v - old) / dt
                        g[k][1] += 1
                    out["groups"] = {k: {"cores": round(v[0], 3), "threads": v[1]} for k, v in g.items()}
                self.last_threads, self.last_split_t = ths, now
                for tid in list(self.tclass):
                    if tid not in ths:
                        del self.tclass[tid]
                self.split_error = ""
            except (PermissionError, psutil.AccessDenied) as e:
                self.last_threads, self.last_split_t = {}, None
                self.split_error = f"needs administrator rights ({e})"
            except OSError as e:
                self.last_threads, self.last_split_t = {}, None
                self.split_error = f"temporarily unavailable ({e})"
        self.last_t, self.last_cpu = now, cpu
        return out


class GroupSampler:
    """CPU and memory summed over a set of processes that come and go (e.g. every msedge.exe)."""

    def __init__(self):
        self.last: dict[int, tuple[float, float]] = {}

    def sample(self, procs: list[psutil.Process]) -> dict:
        now = time.monotonic()
        cores, rss, private, n = 0.0, 0, 0, 0
        seen = {}
        for p in procs:
            try:
                with p.oneshot():
                    ct = p.cpu_times()
                    mem = p.memory_info()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            v = ct.user + ct.system
            seen[p.pid] = (now, v)
            if p.pid in self.last:
                t0, v0 = self.last[p.pid]
                if now > t0:
                    cores += max(0.0, v - v0) / (now - t0)
            rss += mem.rss
            private += getattr(mem, "private", 0) or 0
            n += 1
        self.last = seen
        return {"procs": n, "cores": cores, "rss": rss, "private": private}


# ------------------------------------------------------------------------------------------- GPU (PDH)
PDH_VALID = (0, 1)          # PDH_CSTATUS_VALID_DATA, PDH_CSTATUS_NEW_DATA


class _FMT(ctypes.Structure):
    _fields_ = [("CStatus", wt.DWORD), ("pad", wt.DWORD), ("doubleValue", ctypes.c_double)]


class _ITEM(ctypes.Structure):
    _fields_ = [("szName", wt.LPWSTR), ("FmtValue", _FMT)]


class GpuCounters:
    """Per-process GPU engine use and GPU memory from Windows' own counters (the ones Task Manager reads)."""
    PATHS = {
        "util": "\\GPU Engine(*)\\Utilization Percentage",
        "dedicated": "\\GPU Process Memory(*)\\Dedicated Usage",
        "shared": "\\GPU Process Memory(*)\\Shared Usage",
    }

    def __init__(self):
        self.ok = False
        self.q = wt.HANDLE()
        self.c: dict[str, wt.HANDLE] = {}
        try:
            if _pdh.PdhOpenQueryW(None, None, ctypes.byref(self.q)) != 0:
                return
            for k, path in self.PATHS.items():
                h = wt.HANDLE()
                if _pdh.PdhAddEnglishCounterW(self.q, path, None, ctypes.byref(h)) == 0:
                    self.c[k] = h
            _pdh.PdhCollectQueryData(self.q)
            self.ok = "util" in self.c
        except OSError:
            self.ok = False

    def _array(self, h) -> list[tuple[str, float]]:
        size, count = wt.DWORD(0), wt.DWORD(0)
        _pdh.PdhGetFormattedCounterArrayW(h, 0x200 | 0x8000, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return []
        buf = (ctypes.c_byte * size.value)()
        if _pdh.PdhGetFormattedCounterArrayW(h, 0x200 | 0x8000, ctypes.byref(size), ctypes.byref(count), buf) != 0:
            return []
        items = ctypes.cast(buf, ctypes.POINTER(_ITEM))
        return [(items[i].szName, items[i].FmtValue.doubleValue) for i in range(count.value)
                if items[i].FmtValue.CStatus in PDH_VALID]

    def sample(self) -> dict[int, dict]:
        """pid -> {"3d": %, "video": %, "copy": %, "compute": %, "dedicated": bytes, "shared": bytes}.
        Engine use is the busiest engine of that kind across the GPUs (what Task Manager shows per process), not a sum."""
        if not self.ok:
            return {}
        _pdh.PdhCollectQueryData(self.q)
        out: dict[int, dict] = collections.defaultdict(lambda: collections.defaultdict(float))
        for name, v in self._array(self.c["util"]):
            try:
                pid = int(name.split("pid_")[1].split("_")[0])
                eng = name.split("engtype_")[1].lower()
            except (IndexError, ValueError):
                continue
            key = {"3d": "3d", "videodecode": "video", "videoprocessing": "video", "copy": "copy",
                   "compute_0": "compute", "compute_1": "compute", "cuda": "compute"}.get(eng)
            if key:
                out[pid][key] = max(out[pid][key], v)
        for k in ("dedicated", "shared"):
            if k in self.c:
                for name, v in self._array(self.c[k]):
                    try:
                        pid = int(name.split("pid_")[1].split("_")[0])
                    except (IndexError, ValueError):
                        continue
                    out[pid][k] += v
        return out


def machine() -> dict:
    """Static facts about this PC for the header."""
    import platform
    import subprocess
    info = {"logical": psutil.cpu_count(), "cores": psutil.cpu_count(logical=False),
            "ram": psutil.virtual_memory().total, "cpu": platform.processor(), "gpus": [], "host": "laptop 2"}
    try:
        flags = 0x08000000  # CREATE_NO_WINDOW
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "$p = Get-CimInstance Win32_Processor | Select-Object -First 1; $p.Name; $p.MaxClockSpeed; '---';"
                            " (Get-CimInstance Win32_VideoController).Name"],
                           capture_output=True, text=True, timeout=20, creationflags=flags)
        cpu, _, gpus = r.stdout.partition("---")
        lines = [x.strip() for x in cpu.splitlines() if x.strip()]
        if lines:
            info["cpu"] = lines[0]
        if len(lines) > 1 and lines[1].isdigit():
            info["base_mhz"] = int(lines[1])     # Win32_Processor.MaxClockSpeed: the base clock on Intel
        info["gpus"] = [g.strip() for g in gpus.splitlines() if g.strip()]
    except Exception:
        pass
    return info

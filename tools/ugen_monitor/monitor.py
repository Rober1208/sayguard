"""SayGuard compute-placement monitor for demo laptop 2.

Shows live where SayGuard's work runs: the AI models on the UGen300 (Hailo-10H), video decoding and the rest of
the pipeline on the laptop's CPU, the dashboard in Edge (CPU + GPU).  Read-only: it reads Windows' counters,
SayGuard's own status page (http://127.0.0.1:8000/api/state, local only) and the model files' sizes.  It never
opens the UGen300 and changes nothing.

Run with SayGuard's own Python (it has psutil), as administrator (SayGuard runs as a service: without
administrator rights its CPU cannot be split by task):
    "C:\\Program Files\\SayGuard\\python\\python.exe" monitor.py            -> http://127.0.0.1:8090
Options:
    --internal          also show the numbers measured on the chip (frame rate, batch time, load).  Team rule
                        (AGENTS.md section 8 item 9): never in front of outsiders without the captain's OK.
    --show-rate         also show the compute the configured frame rate needs (cameras x streams.fps x cost per frame).
                        Not measured, but SayGuard's dashboard hides the configured rate too: same OK needed.
    --port N / --host H where to serve the page (default 127.0.0.1:8090, this laptop only)
    --replace           stop any other copy of this monitor first (e.g. one left running after a dropped SSH session)
    --exit-on-eof       exit when standard input closes (when started over SSH)
    --dump N            print N snapshots as JSON lines and exit (testing)
    --replay FILE       serve recorded snapshots (from --dump) in a loop, marked REPLAY on the page.  A recording made
                        with --internal or --show-rate is refused unless the same option is given again.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import workloads  # noqa: E402  (SayGuard knowledge: models, costs, mapping)

SG_PORT = 8000
STATE_URL = f"http://127.0.0.1:{SG_PORT}/api/state"
CONFIG_URL = f"http://127.0.0.1:{SG_PORT}/api/config"
# SayGuard's own report (lead, 12/4): its CPU split by thread kind, the AI runtimes it has loaded and the share of
# time the UGen300 had its jobs, all measured inside SayGuard. With it the monitor needs no administrator rights.
# An older SayGuard answers 404: the monitor then measures from outside as before.
COMPUTE_URL = f"http://127.0.0.1:{SG_PORT}/api/compute"
COMPUTE_FRESH_S = 5.0
STATE_TIMEOUT_S = 8.0      # /api/state can take seconds: it asks the LLM server (up to 3 s), and Whisper holds the GIL
STATE_KEEP_S = 15.0        # a slow answer: keep showing the last good state this long (marked as old on the page)

# 127.0.0.1 must never go through a proxy (Python's "<local>" bypass skips only names without dots)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def psutil_process():
    import psutil
    return psutil.Process()


def fetch_json(url: str, timeout: float = STATE_TIMEOUT_S):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with _OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class StatePoller(threading.Thread):
    """Reads SayGuard's /api/state (and now and then /api/config) in its own thread, so a slow answer never delays
    the 1 s sampling of the laptop."""

    def __init__(self):
        super().__init__(daemon=True, name="state")
        self.lock = threading.Lock()
        self.wanted = threading.Event()      # set while SayGuard's process is running
        self.gen = 0
        self.state = self.at = self.err = self.config = None
        self.fails = 0
        self.config_at = -1e9
        self.compute = self.compute_at = None
        self.compute_skip_until = 0.0
        self.compute_url = COMPUTE_URL       # + ?chip=1 when the chip's own numbers are shown (they cost the chip)

    def reset(self):
        """SayGuard (re)started: forget what the old process said."""
        with self.lock:
            self.gen += 1
            self.state = self.at = self.err = self.config = None
            self.fails = 0
            self.config_at = -1e9
            self.compute = self.compute_at = None
            self.compute_skip_until = 0.0

    def get(self):
        with self.lock:
            age = None if self.at is None else time.monotonic() - self.at
            return self.state, age, self.err, self.fails, self.config

    def get_compute(self):
        """SayGuard's own report (/api/compute) if it is fresh, else None."""
        with self.lock:
            if self.compute is None or self.compute_at is None or time.monotonic() - self.compute_at > COMPUTE_FRESH_S:
                return None
            return self.compute

    def _fetch_compute(self, gen):
        if time.monotonic() < self.compute_skip_until:
            return
        try:
            c = fetch_json(self.compute_url, timeout=4.0)
        except urllib.error.HTTPError as e:
            if e.code == 404:                      # a SayGuard without /api/compute: ask again in a minute
                self.compute_skip_until = time.monotonic() + 60
            return
        except Exception:
            return
        with self.lock:
            if gen == self.gen:
                self.compute, self.compute_at = c, time.monotonic()

    def run(self):
        while True:
            if not self.wanted.wait(1.0):
                continue
            t0, gen = time.monotonic(), self.gen
            try:
                s = fetch_json(STATE_URL)
                with self.lock:
                    if gen == self.gen:
                        self.state, self.at, self.err, self.fails = s, time.monotonic(), None, 0
                since = time.monotonic() - self.config_at
                if (self.config is None and since > 10) or since > 60:
                    self.config_at = time.monotonic()                 # a failure is tried again in about 10 s
                    try:
                        c = fetch_json(CONFIG_URL)
                        with self.lock:
                            if gen == self.gen:
                                self.config = c
                    except Exception:
                        pass
            except Exception as e:
                with self.lock:
                    if gen == self.gen:
                        self.err, self.fails = type(e).__name__, self.fails + 1
            self._fetch_compute(gen)
            time.sleep(max(0.2, 1.0 - (time.monotonic() - t0)))


class Collector(threading.Thread):
    """Samples once a second and keeps the newest snapshot."""

    def __init__(self, internal: bool, show_rate: bool = False, show_chip: bool = False):
        super().__init__(daemon=True, name="collector")
        import psutil  # noqa: F401  (fail early with a clear message)
        import probe_win
        self.pw = probe_win
        self.internal = internal
        self.show_rate = show_rate
        self.show_chip = show_chip or internal     # the UGen300's busy share (measured on the chip's jobs)
        self.me = psutil_process()
        self.me_last = None
        self.cond = threading.Condition()
        self.snap: dict | None = None
        self.seq = 0
        self.admin = probe_win.is_admin()
        self.machine: dict = {}          # filled in run(): takes a few seconds, the page is served meanwhile
        self.gpu = None
        self.edge = probe_win.GroupSampler()
        self.children = probe_win.GroupSampler()
        self.sg = None          # ProcSampler of the SayGuard process
        self.sg_pid = None
        self.find_at = 0.0
        self.ai_libs = None
        self.chip_rt = None
        self.ai_libs_at = 0.0
        self.models = workloads.model_files()   # re-read from SayGuard's own config once it is found
        self.facts = {}
        self.tracker = workloads.ActivityTracker()
        self.poller = StatePoller()
        if self.show_chip:
            self.poller.compute_url = COMPUTE_URL + "?chip=1"

    def _find_sayguard(self):
        import psutil
        me = os.getpid()
        cands = []
        for p in psutil.process_iter(["name"]):
            if p.pid == me or (p.info["name"] or "").lower() != "python.exe":
                continue
            try:
                cl = " ".join(p.cmdline() or [])
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                cl = ""
            low = cl.lower()
            if low:
                if "sayguard" in low and " serve" in low and "monitor.py" not in low:
                    cands.append(p)
                continue
            try:        # command line unreadable (not administrator): the service's python.exe, by its parent
                par = p.parent()
                if par is not None and "sayguard" in (par.name() or "").lower():
                    cands.append(p)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                pass
        # a venv's python.exe is only a launcher with the same command line: keep the process that has no match below it
        parents = set()
        for c in cands:
            try:
                parents.add(c.ppid())
            except psutil.Error:
                pass
        return next((c for c in cands if c.pid not in parents), cands[0] if cands else None)

    def _ai_libs(self, pid: int):
        """AI runtimes loaded in SayGuard's process (needs administrator).  [] proves the CPU/GPU run no model.
        Also whether HailoRT (the UGen300's driver library) is loaded."""
        try:
            mods = self.pw._modules(pid)
        except Exception:
            return None
        names = [n for _, _, n in mods]
        found = []
        for label, keys in workloads.HOST_AI_RUNTIMES:
            hit = [n for n in names if any(k in n for k in keys)]
            if hit:
                found.append(label)
        chip_rt = any(any(k in n for k in workloads.CHIP_RUNTIME) for n in names)
        return found, chip_rt

    def _http_clients(self, proc):
        """Open connections to SayGuard's web server: all of them, and those from this laptop (its own dashboard)."""
        import psutil
        try:
            conns = (proc.net_connections if hasattr(proc, "net_connections") else proc.connections)(kind="tcp")
        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            return None, None
        try:        # this monitor's own /api/state request is not a dashboard
            me = psutil.Process()
            mine = {c.laddr.port for c in (me.net_connections if hasattr(me, "net_connections") else me.connections)(kind="tcp")
                    if c.raddr and c.raddr.port == SG_PORT}
        except (psutil.Error, OSError):
            mine = set()
        est = [c for c in conns if c.status == psutil.CONN_ESTABLISHED and c.laddr and c.laddr.port == SG_PORT
               and not (c.raddr and c.raddr.port in mine)]
        local = sum(1 for c in est if c.raddr and c.raddr.ip in ("127.0.0.1", "::1"))
        return len(est), local

    def sample(self) -> dict:
        import psutil
        t = time.time()
        snap: dict = {"v": 1, "t": t, "live": True, "mode": "internal" if self.internal else "public",
                      "rate": self.show_rate or self.internal, "machine": self.machine, "elevated": self.admin}
        vm = psutil.virtual_memory()
        snap["system"] = {"cpu_pct": psutil.cpu_percent(None), "ram_used": vm.total - vm.available, "ram_total": vm.total}

        # SayGuard's process
        if self.sg is not None and not self.sg.proc.is_running():
            self.sg = None
        if self.sg is None and time.monotonic() >= self.find_at:
            p = self._find_sayguard()
            self.find_at = time.monotonic() + (0 if p else 3.0)      # not there: look again in 3 s
            self.sg = self.pw.ProcSampler(p) if p else None
            if (p.pid if p else None) != self.sg_pid:
                self.poller.reset()
            if not p:                     # a stopped SayGuard's config is no evidence of where anything runs
                self.facts = {}
            self.sg_pid = p.pid if p else None
            self.ai_libs, self.chip_rt, self.ai_libs_at = None, None, 0.0
            if p:
                try:
                    cfgp = workloads.config_path_from_cmdline(p.cmdline())
                except Exception:
                    cfgp = None
                if cfgp is None:            # not administrator: the service's own settings say which config it runs
                    cfgp = workloads.service_config_path()
                cfg_yaml = workloads.read_config(cfgp)
                self.models = workloads.model_files(cfg=cfg_yaml) if cfg_yaml else workloads.model_files()
                self.facts = workloads.config_facts(cfg=cfg_yaml)
        (self.poller.wanted.set if self.sg is not None else self.poller.wanted.clear)()
        sgd: dict = {"found": self.sg is not None}
        comp = self.poller.get_compute() if self.sg is not None else None     # SayGuard's own report, if fresh
        if self.sg is not None:
            try:
                sgd.update(self.sg.sample(want_split=self.admin and comp is None))
                if self.sg.split_error and comp is None:
                    sgd["split_note"] = self.sg.split_error
                if comp is None and time.monotonic() - self.ai_libs_at > (60 if self.ai_libs is not None else 5):
                    r = self._ai_libs(self.sg.proc.pid)
                    if r is not None:
                        self.ai_libs, self.chip_rt = r
                    self.ai_libs_at = time.monotonic()
                sgd["http_clients"], sgd["http_clients_local"] = self._http_clients(self.sg.proc)
                sgd["ai_libs"] = self.ai_libs
                sgd["chip_runtime"] = self.chip_rt
                kids = []
                try:
                    kids = [c for c in self.sg.proc.children(recursive=True) if c.name().lower() != "conhost.exe"]
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                ch = self.children.sample(kids)
                names = set()
                for k in kids:
                    try:
                        names.add(k.name())
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                sgd["children"] = {"procs": ch["procs"], "cores": ch["cores"], "names": sorted(names)}
            except psutil.NoSuchProcess:
                self.sg = None
                sgd = {"found": False}
            except psutil.AccessDenied:
                sgd["split_note"] = "needs administrator rights"
        if comp is not None and sgd.get("found"):
            # measured inside SayGuard (GET /api/compute): no administrator rights needed for any of it, so it also
            # stands in where the outside measurement above was refused
            pr = comp.get("process") or {}
            if pr.get("groups") is not None:
                sgd["groups"] = pr["groups"]
                sgd.pop("split_note", None)
            for k in ("cores", "rss", "private", "threads"):
                if pr.get(k) is not None:
                    sgd[k] = pr[k]
            sgd["split_source"] = "sayguard"
            if comp.get("ai_libs") is not None:
                self.ai_libs, self.chip_rt = comp["ai_libs"], comp.get("chip_runtime")
                sgd["ai_libs"], sgd["chip_runtime"] = self.ai_libs, self.chip_rt
            h = comp.get("http") or {}
            if h.get("clients") is not None:
                sgd["http_clients"], sgd["http_clients_local"] = h["clients"], h.get("local")
            for key, sect in workloads.MODEL_CFG.items():
                m = (comp.get("models") or {}).get(sect)
                if m and self.models.get(key) and self.models[key].get("mb") is None:
                    self.models[key] = dict(self.models[key], name=m.get("name") or self.models[key].get("name"),
                                            mb=m.get("mb"))
        snap["sayguard"] = sgd
        snap["elevated"] = self.admin or comp is not None     # either way SayGuard's CPU can be split by task
        if comp is not None and self.show_chip and comp.get("chip_busy"):
            snap["chip_busy"] = comp["chip_busy"]               # a measured chip number: --show-chip or --internal
        if comp is not None and self.show_chip and comp.get("chip_perf"):
            snap["chip_perf"] = comp["chip_perf"]               # the chip's own (HailoRT): same rule
        snap["chip_shown"] = self.show_chip

        # the dashboard: every msedge.exe (the browser that shows it)
        edges = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "msedge.exe"]
        d = self.edge.sample(edges)
        g = self.gpu.sample() if self.gpu is not None else {}
        epids = {p.pid for p in edges}
        d["gpu3d"] = sum(v.get("3d", 0.0) for pid, v in g.items() if pid in epids) if self.gpu and self.gpu.ok else None
        d["gpuvideo"] = sum(v.get("video", 0.0) for pid, v in g.items() if pid in epids)
        d["gpumem_mb"] = sum(v.get("dedicated", 0.0) + v.get("shared", 0.0) for pid, v in g.items() if pid in epids) / 2**20
        snap["dashboard"] = d
        if self.sg_pid and self.sg is not None:
            sgd["gpu3d"] = sum(max(v.get("3d", 0.0), v.get("compute", 0.0)) for pid, v in g.items() if pid == self.sg_pid)
            sgd["gpuvideo"] = sum(v.get("video", 0.0) for pid, v in g.items() if pid == self.sg_pid)
            sgd["gpu_ok"] = bool(self.gpu and self.gpu.ok)

        # SayGuard's own status (read by the poller thread)
        state, age, err, fails, config = self.poller.get()
        if state is not None and (age is None or age > STATE_KEEP_S):
            state = None
            snap["state_old"] = True
        if state is None:
            if self.sg is not None:
                snap["state_error"] = err or "waiting"
                snap["state_fails"] = fails
        workloads.build(snap, state, config, self.models, self.tracker, internal=self.internal,
                        show_rate=self.show_rate, facts=self.facts, state_age=age if state is not None else None)
        # what this monitor itself costs (it is part of "rest of Windows")
        now, ct = time.monotonic(), self.me.cpu_times()
        if self.me_last:
            snap["monitor"] = {"cores": max(0.0, (ct.user + ct.system - self.me_last[1]) / (now - self.me_last[0])),
                               "rss": self.me.memory_info().rss}
        self.me_last = (now, ct.user + ct.system)
        return snap

    def _publish(self, s):
        with self.cond:
            self.snap = s
            self.seq += 1
            self.cond.notify_all()

    def run(self):
        import psutil
        psutil.cpu_percent(None)
        self.machine = self.pw.machine()             # a few seconds (PowerShell)
        self.gpu = self.pw.GpuCounters()
        self.poller.start()
        try:
            self.sample()                            # first look: primes the CPU deltas; not shown
        except Exception:
            pass
        time.sleep(1.0)
        while True:
            t0 = time.monotonic()
            try:
                s = self.sample()
            except Exception as e:  # keep serving; the page keeps the last good picture and shows the error
                s = {"v": 1, "t": time.time(), "live": True, "mode": "internal" if self.internal else "public",
                     "rate": self.show_rate or self.internal, "machine": self.machine, "elevated": self.admin,
                     "error": f"{type(e).__name__}: {e}"}
            self._publish(s)
            time.sleep(max(0.05, 1.0 - (time.monotonic() - t0)))


class Replayer(threading.Thread):
    def __init__(self, path: Path, internal: bool = False, show_rate: bool = False, show_chip: bool = False):
        super().__init__(daemon=True, name="replay")
        frames = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        # any chip field counts: a frame can hold the chip's own numbers (chip_perf) while its busy share is empty, and
        # the page shows chip_perf whenever it is there
        if any(f.get("chip_busy") or f.get("chip_perf") or f.get("chip_shown") for f in frames) and not (show_chip or internal):
            raise SystemExit(f"{path} holds numbers measured on the UGen300 (recorded with --show-chip).  Replay it only "
                             f"with --show-chip (the captain decides who sees it).")
        if any(f.get("mode") == "internal" for f in frames) and not internal:
            raise SystemExit(f"{path} was recorded with --internal: it holds chip numbers.  Replay it only with "
                             f"--internal (team only, AGENTS.md section 8 item 9).")
        if any(f.get("rate") for f in frames) and not (show_rate or internal):
            raise SystemExit(f"{path} was recorded with --show-rate: it shows the configured frame rate.  Replay it "
                             f"only with --show-rate (needs the captain's OK).")
        # leave out start-up frames (no CPU numbers yet) and error frames
        self.frames = [f for f in frames if not f.get("error")
                       and not ((f.get("sayguard") or {}).get("found") and (f.get("sayguard") or {}).get("cores") is None)]
        if not self.frames:
            raise SystemExit(f"{path}: no snapshots")
        self.mode = "internal" if any(f.get("mode") == "internal" for f in frames) else (
            "show-rate" if any(f.get("rate") for f in frames) else "public")
        self.cond = threading.Condition()
        self.snap = None
        self.seq = 0

    def run(self):
        i = 0
        while True:
            s = dict(self.frames[i % len(self.frames)])
            s["live"] = False          # "t" stays the recorded time: the page's clock shows when the data was taken
            with self.cond:
                self.snap = s
                self.seq += 1
                self.cond.notify_all()
            i += 1
            time.sleep(1.0)


def make_handler(src):
    page = (HERE / "index.html").read_bytes()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html") or self.path.startswith("/?"):
                return self._send(200, page, "text/html; charset=utf-8")
            if self.path == "/snapshot":
                with src.cond:
                    s = src.snap
                return self._send(200, json.dumps(s).encode(), "application/json")
            if self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                seen = -1
                try:
                    while True:
                        with src.cond:
                            src.cond.wait_for(lambda: src.seq != seen, timeout=15)
                            fresh = src.seq != seen
                            s, seen = src.snap, src.seq
                        if s is None or not fresh:
                            self.wfile.write(b": waiting\n\n")      # keeps the connection open; never re-sends old data
                            self.wfile.flush()
                            continue
                        self.wfile.write(b"data: " + json.dumps(s, separators=(",", ":")).encode() + b"\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return
            return self._send(404, b"not found", "text/plain")

    return H


class ExclusiveServer(ThreadingHTTPServer):
    """Refuses a port another program (or another copy of this monitor) already listens on.  The default
    SO_REUSEADDR would let a second copy bind silently on Windows while the first one keeps getting the requests."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def stop_other_monitors() -> int:
    """Stop other running copies of this monitor (same monitor.py file).  Never touches anything else."""
    import psutil
    me, target = os.getpid(), os.path.normcase(str(HERE / "monitor.py"))
    try:
        skip = {me} | {a.pid for a in psutil.Process().parents()}      # a venv launcher is our parent
    except psutil.Error:
        skip = {me}
    victims = []
    for p in psutil.process_iter(["name"]):
        if p.pid in skip or (p.info["name"] or "").lower() != "python.exe":
            continue
        try:
            args = p.cmdline() or []
            try:
                cwd = p.cwd()
            except (psutil.AccessDenied, OSError):
                cwd = None
        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            continue
        for a in args[1:]:
            if not a.lower().endswith("monitor.py"):
                continue
            full = a if os.path.isabs(a) or cwd is None else os.path.join(cwd, a)
            if os.path.normcase(os.path.abspath(full)) == target:
                victims.append(p)
                break
    for p in victims:
        try:
            p.terminate()
        except psutil.Error:
            pass
    psutil.wait_procs(victims, timeout=5)
    return len(victims)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--internal", action="store_true", help="also show numbers measured on the chip (team rule: not for outsiders)")
    ap.add_argument("--show-rate", action="store_true", help="also show the compute the configured frame rate needs (same rule)")
    ap.add_argument("--show-chip", action="store_true",
                    help="also show how busy the UGen300 is with SayGuard's jobs (measured: the captain decides who sees it)")
    ap.add_argument("--dump", type=int, metavar="N", help="print N snapshots as JSON lines and exit")
    ap.add_argument("--replay", type=Path, metavar="FILE", help="serve recorded snapshots, marked REPLAY")
    ap.add_argument("--no-browser", action="store_true", help="do not open the page")
    ap.add_argument("--replace", action="store_true", help="stop other running copies of this monitor first")
    ap.add_argument("--exit-on-eof", action="store_true",
                    help="exit when standard input closes (started over SSH: stops with the SSH session)")
    a = ap.parse_args(argv)

    if a.exit_on_eof:
        def _watch_stdin():
            try:
                fd = sys.stdin.fileno()
                while os.read(fd, 4096):
                    pass
            except (OSError, ValueError):
                pass
            os._exit(0)
        threading.Thread(target=_watch_stdin, daemon=True, name="stdin-eof").start()

    try:          # never compete with SayGuard for the CPU
        import psutil
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass

    if a.replace and not a.dump:
        n = stop_other_monitors()
        if n:
            print(f"Stopped {n} earlier copy of the monitor.", flush=True)

    if a.replay:
        src = Replayer(a.replay, internal=a.internal, show_rate=a.show_rate, show_chip=a.show_chip)
        view = {"internal": "REPLAY, INTERNAL: chip numbers shown", "show-rate": "REPLAY, configured rate shown",
                "public": "REPLAY, public view"}[src.mode]
    else:
        src = Collector(internal=a.internal, show_rate=a.show_rate, show_chip=a.show_chip)
        view = "INTERNAL: chip numbers shown" if a.internal else ("public view + configured rate" if a.show_rate else "public view")
        if a.show_chip and not a.internal:
            view += " + UGen300 busy share"
    if a.dump:
        src.start()
        n, seen = 0, 0
        while n < a.dump:
            with src.cond:
                src.cond.wait_for(lambda: src.seq != seen, timeout=10)
                s, seen = src.snap, src.seq
            if s is not None:
                print(json.dumps(s), flush=True)
                n += 1
        if a.exit_on_eof:            # the stdin reader thread would block a normal interpreter shutdown
            sys.stdout.flush()
            os._exit(0)
        return 0
    try:
        srv = ExclusiveServer((a.host, a.port), make_handler(src))
    except OSError as e:
        print(f"Port {a.port} is already in use ({e}): another monitor is probably running.  Close it, start with "
              f"--replace, or pick another --port.", file=sys.stderr, flush=True)
        return 2
    src.start()
    url = f"http://{'127.0.0.1' if a.host in ('0.0.0.0', '') else a.host}:{a.port}/"
    print(f"SayGuard compute monitor: {url}  ({view})"
          f"{'' if getattr(src, 'admin', True) else '  - not administrator: uses SayGuard/api/compute (SayGuard 12/4 or later)'}",
          flush=True)
    if not a.no_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

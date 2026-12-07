"""End-to-end load test on one UGen300 (A13, #29): N simulated H.265 cameras, the detector and the double-check
on the chip, and a rule spoken halfway through (speech and the language model run on the chip too).

For each N in --cams it starts scripts/fake_cameras.py (N channels, H.265 sub-streams, copy mode, so the sender
costs almost no CPU), then `python -m sayguard serve` on a config derived from --config with those N cameras
(configs/demo_helmet.yaml by default: every model on the chip), lets it warm up, and samples /api/state, the alerts
of /api/events and the CPU for --seconds.  Meanwhile it sends each --speech recording in turn to /api/asr and the
text it hears to /api/rules/parse and /api/rules, as the dashboard does (the first one also loads speech and the
language model on the chip).  Both programs are stopped before the next N.

What it reports per N (results.json, and a table at the end):
- frames per second each camera gets (the pipeline's own per-camera rate) against streams.fps, outside the time a
  rule is being heard and drafted; that time is reported apart (fps, cameras online, how long /api/state had to
  wait), since speech and the language model share the chip and the process with the detector;
- alert latency: from the alert's frame being read (Event.ts) to the alert showing in /api/events, polled every
  --poll seconds (so it is up to that much late); the double-check's verdict the same way.  Time the camera
  spends encoding and sending is not included;
- host CPU: the SayGuard process (with its children) and the whole machine, as % of all cores; the sender's
  CPU separately;
- how busy the detector is, estimated on the host: batches per second x time of one batched call.  That call
  includes the host's pre- and post-processing and the USB transfer, so it is an upper bound on the chip's share
  (the double-check and the language model come on top).  HailoRT's monitor (HAILO_MONITOR=1) wrote nothing on
  Windows, so there is no reading from the chip itself.

The numbers are measurements on the chip: they stay in @work/results, never in the repo (AGENTS.md section 8,
item 9). Use footage cleared for measurement. Keep Mixkit display clips and held-out test scenes out of the input folder.

    python tools/chip.py start i29-load --wait -- python scripts/load_test.py --videos "@work/measurement/hardhat" --speech rule.wav
    python scripts/load_test.py --videos "@work/measurement/hardhat" --cams 4 --seconds 60 --warmup 20   # text rule
    python scripts/load_test.py --videos "@work/measurement/hardhat" --set verifier.probe=@work/models/helmet_probe.npz
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard.config import resolve  # noqa: E402

# not office: the default hard-hat rule of demo_helmet.yaml leaves it out, and every camera should run it
ZONES = ["zone_a", "entrance", "zone_b", "warehouse", "workshop"]
DEFAULT_RULE = "Alert me if anyone in Zone A is without a hard hat for more than 5 seconds"
KEEPS_UP = 0.9          # a camera keeps up when it gets at least this share of streams.fps
PERMANENT = ("no_runtime", "no_model")   # detector codes (docs/INTERFACES.md section 6) that a wait does not fix
WIN = sys.platform == "win32"
# The pipeline's per-camera fps is a running average (0.85 old + 0.15 new per frame, sayguard/pipeline.py); at
# 10 frames/s it takes about 3 s to forget a pause, so the steady numbers also leave out this long after a rule.
RECOVER_S = 3.0
# How serve is started.  On Ctrl+Break uvicorn shuts down the normal way (pipe.stop()) and then raises the signal
# again with the handler it found; Python's default one for SIGBREAK is Windows's, which ends the process at
# once (exit code 3) without the atexit handlers that release the language model, speech and the VDevice
# (docs/UGEN300.md: never leave the device to garbage collection).  Made a KeyboardInterrupt here, the process
# ends normally and releases the chip.
SERVE = """\
import signal, sys
if hasattr(signal, 'SIGBREAK'):
    signal.signal(signal.SIGBREAK, signal.default_int_handler)
sys.argv = ['sayguard', 'serve', *sys.argv[1:]]
from sayguard.__main__ import main
try:
    main()
except KeyboardInterrupt:
    pass
"""


# ----------------------------------------------------------------------------------------------- config
def parse_set(items: list[str]) -> list[tuple[list[str], Any]]:
    """--set a.b=value -> (["a", "b"], value parsed as YAML: 5 is a number, true a bool, text stays text)."""
    out = []
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"--set needs key=value, not {item!r}")
        try:
            parsed = yaml.safe_load(value)
        except yaml.YAMLError:      # '@work/...' is not YAML: it stays text
            parsed = value
        out.append(([k for k in key.strip().split(".") if k], parsed))
    return out


def derive_config(base: dict, urls: list[str], run_dir: Path, sets: list[tuple[list[str], Any]] = ()) -> dict:
    """The base config with N cameras at `urls` and every state file in run_dir.  local_file is dropped, so the
    run saves no settings (and needs no PIN for /api/rules) and never touches the base config's local.yaml."""
    cfg = copy.deepcopy(base)
    cfg.pop("local_file", None)
    zones = cfg.setdefault("zones", {})
    cams = []
    for k, url in enumerate(urls, 1):
        zone = ZONES[(k - 1) % len(ZONES)]
        zones.setdefault(zone, {"en": zone, "zh": zone})
        cams.append({"id": f"cam{k:02d}", "name": f"Load {k}", "zone": zone, "source": url})
    cfg["cameras"] = cams
    cfg["rules_file"] = str(run_dir / "rules.json")
    cfg["events_db"] = str(run_dir / "events.db")
    cfg["snapshots_dir"] = str(run_dir / "snapshots")
    for keys, value in sets:
        node = cfg
        for k in keys[:-1]:
            nxt = node.get(k)
            if not isinstance(nxt, dict):
                nxt = node[k] = {}
            node = nxt
        node[keys[-1]] = value
    return cfg


# ---------------------------------------------------------------------------------------------- numbers
def mean(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None and not math.isnan(x)]
    return round(statistics.fmean(xs), 2) if xs else None


def percentile(xs: list[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100); None for no values."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = max(0, min(len(xs) - 1, math.ceil(q / 100 * len(xs)) - 1))
    return round(xs[k], 3)


def summarise(n: int, target_fps: float, samples: list[dict], alerts: dict[str, dict], rules: list[dict],
              window: tuple[float, float], cores: int) -> dict:
    """One N's results from the raw samples (pure: tests feed it made-up samples).

    samples: {"t", "state_s" (how long /api/state took), "fps": {cam: fps}, "online": {cam: bool},
              "frames_per_s", "det_batch_ms", "batch_size", "cpu_serve" (% of one core), "cpu_sys" (% of the
              machine), "cpu_sender" (% of one core), "detector_code", "chip_code", "generating"}
    alerts:  {id: {"ts", "seen", "verified", "verified_seen"}}
    rules:   the spoken-rule records (t_start, t_end and what came back), in order

    The steady numbers (fps, keeps_up, CPU, chip) leave out the time a rule was being heard and drafted and
    RECOVER_S after it; the rule's own time has its own numbers (*_while_rule), since speech and the language
    model share the chip and, while they load or transcribe, hold the process (docs/UGEN300.md, "What to watch
    for").  A sample whose /api/state failed counts for neither online share."""
    t0, t1 = window
    S = [s for s in samples if t0 <= s["t"] <= t1]
    spans = [(r["t_start"], r["t_end"]) for r in rules if r.get("t_start") and r.get("t_end")]

    def in_rule(t: float, after: float = 0.0) -> bool:
        return any(a <= t <= b + after for a, b in spans)

    steady = [s for s in S if not in_rule(s["t"], RECOVER_S)]
    busy = [s for s in S if in_rule(s["t"])]
    cams = sorted({c for s in S for c in s["fps"]})
    per_cam = {c: mean([s["fps"].get(c) for s in steady]) for c in cams}
    cam_means = [v for v in per_cam.values() if v is not None]

    def online_share(part: list[dict]) -> float | None:
        on = [bool(s["online"].get(c)) for s in part if "error" not in s for c in cams]
        return round(sum(on) / len(on), 3) if on else None

    def cam_avg(s: dict) -> float | None:
        vals = [v for v in s["fps"].values() if v is not None]
        return statistics.fmean(vals) if vals else None

    def batches_per_s(s: dict) -> float | None:
        b = s.get("batch_size") or 0
        return (s.get("frames_per_s") or 0) / b if b > 0 else None

    chip_det = [100 * bps * s["det_batch_ms"] / 1000 for s in steady
                if (bps := batches_per_s(s)) is not None and s.get("det_batch_ms") is not None]
    busy_fps = [v for s in busy if (v := cam_avg(s)) is not None]

    in_win = [a for a in alerts.values() if t0 <= a["ts"] <= t1]
    lat = [a["seen"] - a["ts"] for a in in_win]
    checked = [a for a in in_win if a.get("verified") is not None and a.get("verified_seen")]
    vlat = [a["verified_seen"] - a["ts"] for a in checked]
    fps_min = min(cam_means) if cam_means else None
    return {
        "cameras": n,
        "target_fps": target_fps,
        "samples": len(S),
        "samples_while_rule": len(busy),
        "seconds": round(t1 - t0, 1),
        "fps_per_camera": per_cam,
        "fps_mean": mean(cam_means),
        "fps_min_camera": fps_min,
        "online_share": online_share(steady),
        "fps_mean_while_rule": mean(busy_fps),
        "fps_min_while_rule": round(min(busy_fps), 2) if busy_fps else None,
        "online_share_while_rule": online_share(busy),
        "longest_state_wait_s": max((s["state_s"] for s in S if s.get("state_s") is not None), default=None),
        "longest_state_wait_while_rule_s": max((s["state_s"] for s in busy if s.get("state_s") is not None),
                                               default=None),
        "frames_per_s_total": mean([s.get("frames_per_s") for s in steady]),
        "det_batch_ms": mean([s.get("det_batch_ms") for s in steady]),
        "batch_size": mean([s.get("batch_size") for s in steady]),
        "chip_detector_pct_est": mean(chip_det),
        "cpu_sayguard_pct": mean([s["cpu_serve"] / cores for s in steady if s.get("cpu_serve") is not None]),
        "cpu_sayguard_pct_of_one_core": mean([s["cpu_serve"] for s in steady if s.get("cpu_serve") is not None]),
        "cpu_sayguard_pct_max": (round(max(s["cpu_serve"] for s in S if s.get("cpu_serve") is not None) / cores, 1)
                                 if any(s.get("cpu_serve") is not None for s in S) else None),
        "cpu_machine_pct": mean([s.get("cpu_sys") for s in steady]),
        "cpu_machine_pct_max": max((s["cpu_sys"] for s in S if s.get("cpu_sys") is not None), default=None),
        "cpu_sender_pct": mean([s["cpu_sender"] / cores for s in steady if s.get("cpu_sender") is not None]),
        "alerts": len(in_win),
        "alert_latency_s": {"median": percentile(lat, 50), "p95": percentile(lat, 95), "max": percentile(lat, 100)},
        "checked": len(checked),
        "confirmed": sum(1 for a in checked if a["verified"] is True),
        "false_alarms": sum(1 for a in checked if a["verified"] is False),
        "check_latency_s": {"median": percentile(vlat, 50), "p95": percentile(vlat, 95), "max": percentile(vlat, 100)},
        "detector_codes": sorted({s["detector_code"] for s in S if s.get("detector_code")}),
        "chip_codes": sorted({s["chip_code"] for s in S if s.get("chip_code")}),
        "generating_samples": sum(1 for s in S if s.get("generating")),
        "rules": rules,
        "keeps_up": fps_min is not None and fps_min >= KEEPS_UP * target_fps,
    }


def recommend(results: list[dict]) -> int | None:
    """The most cameras whose run kept every camera at KEEPS_UP x streams.fps with no detector or chip fault."""
    ok = [r["cameras"] for r in results
          if r.get("keeps_up") and not set(r.get("detector_codes") or []) - {"ok"}
          and not set(r.get("chip_codes") or []) & {"fault", "unplugged", "no_driver"}]
    return max(ok) if ok else None


# ------------------------------------------------------------------------------------------- processes
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def free_rtp_port() -> int:
    """An even UDP port whose next one is free too (mediamtx: RTP on it, RTCP on the next)."""
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            p = s.getsockname()[1]
        if p % 2 or p >= 65534:
            continue
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as a, \
                    socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as b:
                a.bind(("127.0.0.1", p))
                b.bind(("127.0.0.1", p + 1))
            return p
        except OSError:
            continue
    raise RuntimeError("no free even UDP port pair for RTP")


def popen(cmd: list[str], log: Path) -> subprocess.Popen:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WIN else 0
    fh = open(log, "wb")
    try:
        return subprocess.Popen(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT, env=env, creationflags=flags)
    finally:
        fh.close()      # the child has its own handle


def stop(p: subprocess.Popen | None, wait_s: float = 30.0) -> int | None:
    """Ctrl+Break (Windows) / SIGINT, as a console would; killed if it has not ended after wait_s."""
    if p is None or p.poll() is not None:
        return None if p is None else p.returncode
    try:
        p.send_signal(signal.CTRL_BREAK_EVENT if WIN else signal.SIGINT)
        return p.wait(wait_s)
    except (subprocess.TimeoutExpired, OSError):
        p.kill()
        return p.wait(10)


class CpuMeter:
    """CPU of a process and its children, in % of one core: the CPU time (user + system) the tree used since
    the last sample, over the wall time since then.  A process seen for the first time counts from then on."""

    def __init__(self, pid: int):
        import psutil
        self.psutil = psutil
        self.root = psutil.Process(pid)
        self.last: dict[tuple[int, float], float] = {}     # (pid, create_time) -> CPU seconds at the last sample
        self.t = time.monotonic()

    def sample(self) -> float | None:
        ps = self.psutil
        try:
            tree = [self.root] + self.root.children(recursive=True)
        except ps.Error:
            return None
        now, used, seen = time.monotonic(), 0.0, {}
        for p in tree:
            try:
                key = (p.pid, p.create_time())
                c = p.cpu_times()
                total = c.user + c.system
            except ps.Error:
                continue
            seen[key] = total
            if key in self.last:
                used += max(0.0, total - self.last[key])
        dt, self.t, self.last = now - self.t, now, seen
        return round(100 * used / dt, 1) if dt > 0 else None


# ------------------------------------------------------------------------------------------------ run
def start_cameras(args, n: int, run_dir: Path) -> tuple[subprocess.Popen, list[str], int]:
    control = free_port()
    status = run_dir / f"cams-{n}.json"
    cmd = [sys.executable, str(ROOT / "scripts" / "fake_cameras.py"), "--brand", "hikvision", "--channels", str(n),
           "--codec", args.codec, "--mode", "copy", "--no-main", "--listen", "127.0.0.1",
           "--port", str(free_port()), "--rtp-port", str(free_rtp_port()), "--control-port", str(control),
           "--status-file", str(status), "--run-dir", str(run_dir / f"cams-{n}"),
           "--fps", str(args.camera_fps), "--size", args.size]
    for src in args.videos:
        cmd += ["--input", str(resolve(src))]
    p = popen(cmd, run_dir / f"cams-{n}.log")
    deadline = time.time() + args.camera_timeout
    while time.time() < deadline:
        if p.poll() is not None:
            raise RuntimeError(f"fake_cameras.py ended with {p.returncode} (see cams-{n}.log)")
        try:
            chans = json.loads(status.read_text(encoding="utf-8")).get("channels") or []
        except (OSError, ValueError):
            chans = []
        if len(chans) == n and all(c.get("state") == "sending" and c.get("url_sub") for c in chans):
            return p, [c["url_sub"] for c in sorted(chans, key=lambda c: c["channel"])], control
        time.sleep(1.0)
    stop(p)
    raise RuntimeError(f"the {n} cameras were not all sending after {args.camera_timeout:.0f} s (see cams-{n}.log)")


def wait_ready(client, serve: subprocess.Popen, n: int, timeout: float) -> dict:
    deadline, last = time.time() + timeout, None
    while time.time() < deadline:
        if serve.poll() is not None:
            raise RuntimeError(f"sayguard serve ended with {serve.returncode}")
        try:
            r = client.get("/api/state", timeout=10)
            if r.status_code == 200:
                last = r.json()
                cams = last.get("cameras") or {}
                if len(cams) == n and all(c.get("online") and c.get("fps", 0) > 0 for c in cams.values()):
                    return last
                det = last.get("detector_state") or {}
                if det.get("code") in PERMANENT:        # will not fix itself: say so now, not after the timeout
                    raise RuntimeError(f"detector {det.get('code')}: {det.get('error') or det.get('reason')}")
        except RuntimeError:
            raise
        except Exception:
            pass
        time.sleep(1.0)
    raise RuntimeError(f"not every camera was online after {timeout:.0f} s: {json.dumps(last)[:400] if last else 'no state'}")


def speak_rule(client, speech: Path | None, text: str, lang: str | None) -> dict:
    """What the dashboard does for a spoken rule: /api/asr, /api/rules/parse, /api/rules."""
    out: dict[str, Any] = {"t_start": time.time(), "text_source": "rule-text", "text": text}
    try:
        if speech is not None:
            t = time.time()
            r = client.post("/api/asr", files={"audio": (speech.name, speech.read_bytes(), "audio/wav")},
                            data={"lang": lang} if lang else {}, timeout=180)
            out["asr"] = {"status": r.status_code, "s": round(time.time() - t, 2)}
            if r.status_code == 200:
                j = r.json()
                out["asr"].update(ms=j.get("ms"), device=j.get("device"), heard=j.get("text"))
                if (j.get("text") or "").strip():
                    out["text"], out["text_source"] = j["text"].strip(), "speech"
            else:
                out["asr"]["error"] = r.text[:300]
        t = time.time()
        r = client.post("/api/rules/parse", json={"text": out["text"]}, timeout=180)
        out["parse"] = {"status": r.status_code, "s": round(time.time() - t, 2)}
        if r.status_code == 200:
            j = r.json()
            out["parse"].update(ok=j.get("ok"), parser=j.get("parser"), ms=j.get("ms"), problems=j.get("problems"),
                                rule=j.get("rule"))
            if j.get("ok") and j.get("rule"):
                r = client.post("/api/rules", json={"rule": j["rule"]}, timeout=30)
                out["added"] = {"status": r.status_code, "error": None if r.status_code == 200 else r.text[:300]}
    except Exception as e:      # recorded, never fatal: the cameras are still being measured
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    out["t_end"] = time.time()
    return out


def poll_alerts(client, since: float, stop_ev: threading.Event, alerts: dict, every: float) -> None:
    while not stop_ev.is_set():
        try:
            r = client.get("/api/events", params={"limit": 500, "since": since, "kind": "violation"}, timeout=10)
            now = time.time()
            if r.status_code == 200:
                for e in r.json():
                    a = alerts.setdefault(e["id"], {"ts": float(e["ts"]), "seen": now, "verified": None,
                                                     "verified_seen": None, "cam": e.get("cam_id"),
                                                     "rule": e.get("rule_type")})
                    if a["verified_seen"] is None and e.get("verified") is not None:
                        a["verified"], a["verified_seen"] = e["verified"], now
        except Exception:
            pass
        stop_ev.wait(every)


def run_one(args, n: int, run_dir: Path, base: dict, sets, cores: int) -> dict:
    import httpx
    import psutil

    cams = serve = None
    try:
        idle_cpu = psutil.cpu_percent(interval=3.0)    # the machine before this N starts (others use it too)
        cams, urls, control = start_cameras(args, n, run_dir)
        cfg = derive_config(base, urls, run_dir / f"state-{n}", sets)
        (run_dir / f"state-{n}").mkdir(exist_ok=True)
        cfg_path = run_dir / f"config-{n}.yaml"
        cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
        port = free_port()
        serve = popen([sys.executable, "-c", SERVE, "--config", str(cfg_path), "--port", str(port)],
                      run_dir / f"serve-{n}.log")
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False)
        t_boot = time.time()
        wait_ready(client, serve, n, args.ready_timeout)
        boot_s = round(time.time() - t_boot, 1)
        cpu_serve, cpu_cams = CpuMeter(serve.pid), CpuMeter(cams.pid)
        psutil.cpu_percent(None)
        samples: list[dict] = []
        alerts: dict[str, dict] = {}
        stop_ev = threading.Event()
        t_warm = time.time()
        poller = threading.Thread(target=poll_alerts, args=(client, t_warm, stop_ev, alerts, args.poll), daemon=True)
        poller.start()
        t0 = t_warm + args.warmup
        t1 = t0 + args.seconds
        # the rules are spoken one after another, evenly spread over the measured time: the first one also loads
        # speech and the language model on the chip, the next ones find them loaded
        plan = [Path(resolve(x)) for x in args.speech] if args.speech else [None]
        rules: list[dict] = []

        def speaker_run() -> None:
            for i, speech in enumerate(plan):
                at = t0 + args.seconds * (i + 1) / (len(plan) + 1)
                if stop_ev.wait(max(0.0, at - time.time())):
                    return
                rules.append(speak_rule(client, speech, args.rule_text, args.lang))

        speaker = threading.Thread(target=speaker_run, name="speaker", daemon=True)
        speaker.start()
        while time.time() < t1:
            tick = time.time()
            if serve.poll() is not None:
                raise RuntimeError(f"sayguard serve ended with {serve.returncode} while measuring")
            s = {"t": tick, "cpu_serve": cpu_serve.sample(), "cpu_sender": cpu_cams.sample(),
                 "cpu_sys": psutil.cpu_percent(None), "fps": {}, "online": {}}
            try:
                st = client.get("/api/state", timeout=60).json()
                s["state_s"] = round(time.time() - tick, 2)    # long while the process is held (GIL)
                for cid, c in (st.get("cameras") or {}).items():
                    s["fps"][cid], s["online"][cid] = c.get("fps"), c.get("online")
                stats = st.get("stats") or {}
                s.update(frames_per_s=stats.get("frames_per_s"), det_batch_ms=stats.get("det_batch_ms"),
                         batch_size=stats.get("batch_size"),
                         detector_code=(st.get("detector_state") or {}).get("code"),
                         chip_code=(st.get("chip") or {}).get("code"),
                         generating=(st.get("chip") or {}).get("generating"),
                         verifier={k: (st.get("verifier") or {}).get(k) for k in ("code", "checked", "avg_ms", "queue")})
            except Exception as e:
                s["error"] = f"{type(e).__name__}: {e}"[:200]
            samples.append(s)
            time.sleep(max(0.0, args.sample - (time.time() - tick)))
        speaker.join(args.rule_timeout)
        time.sleep(args.poll * 2)      # the last verdicts
        stop_ev.set()
        poller.join(5)
        res = summarise(n, float(cfg["streams"]["fps"]), samples, alerts, list(rules), (t0, t1), cores)
        res.update(boot_s=boot_s, cpu_machine_before_pct=idle_cpu, raw={"samples": samples, "alerts": alerts})
        return res
    except Exception as e:
        return {"cameras": n, "error": f"{type(e).__name__}: {e}"[:500]}
    finally:
        if serve is not None:
            code = stop(serve)
            (run_dir / f"serve-{n}.exit").write_text(str(code), encoding="utf-8")
        if cams is not None:
            stop(cams)


def table(results: list[dict]) -> str:
    head = ("cams", "fps mean", "fps min cam", "keeps up", "alert lat p50/p95 s", "check lat p50 s",
            "CPU SayGuard % (of 1 core)", "CPU machine %", "detector busy % (est)",
            "while rule: fps / online / wait s")
    rows = [head]
    for r in results:
        if r.get("error"):
            rows.append((str(r["cameras"]), "error: " + r["error"][:80]) + ("",) * (len(head) - 2))
            continue
        al, cl = r["alert_latency_s"], r["check_latency_s"]
        rows.append((str(r["cameras"]), str(r["fps_mean"]), str(r["fps_min_camera"]), "yes" if r["keeps_up"] else "no",
                     f"{al['median']}/{al['p95']}", str(cl["median"]),
                     f"{r['cpu_sayguard_pct']} ({r['cpu_sayguard_pct_of_one_core']})", str(r["cpu_machine_pct"]),
                     str(r["chip_detector_pct_est"]),
                     f"{r['fps_mean_while_rule']} / {r['online_share_while_rule']} / "
                     f"{r['longest_state_wait_while_rule_s']}"))
    w = [max(len(row[i]) for row in rows) for i in range(len(head))]
    return "\n".join("  ".join(c.ljust(w[i]) for i, c in enumerate(row)) for row in rows)


def git_head() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="configs/demo_helmet.yaml", help="base config (default: the hard-hat demo)")
    p.add_argument("--cams", default="4,8", help="camera counts to run one after another (default 4,8)")
    p.add_argument("--seconds", type=float, default=180, help="measured time per count (default 180)")
    p.add_argument("--warmup", type=float, default=60, help="unmeasured time after every camera is online (default 60)")
    p.add_argument("--videos", action="append", default=None,
                   help="footage for the cameras: file, folder or glob, repeatable (default @work/videos/streams)")
    p.add_argument("--codec", default="h265", help="h265 (default), h264, or a list cycled over the channels")
    p.add_argument("--camera-fps", type=int, default=15, help="frames per second each camera sends (default 15)")
    p.add_argument("--size", default="640x360", help="sub-stream size (default 640x360)")
    p.add_argument("--speech", action="append", default=[],
                   help="a recording of a spoken rule for /api/asr; repeat for more, spoken in turn, evenly spread "
                        "over --seconds (none: --rule-text once, halfway, language model only)")
    p.add_argument("--lang", default=None, help="language of --speech: en, zh or auto (default: the config's)")
    p.add_argument("--rule-text", default=DEFAULT_RULE, help="the rule's text when there is no --speech or nothing is heard")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="override a config key, e.g. verifier.probe=@work/models/helmet_probe.npz")
    p.add_argument("--out", default="@work/results/load_test", help="results folder (a subfolder per run)")
    p.add_argument("--sample", type=float, default=1.0, help="seconds between samples (default 1)")
    p.add_argument("--poll", type=float, default=0.25, help="seconds between alert polls (default 0.25)")
    p.add_argument("--camera-timeout", type=float, default=600, help="seconds to wait for the cameras (pre-encoding)")
    p.add_argument("--ready-timeout", type=float, default=300, help="seconds to wait for every camera to be online")
    p.add_argument("--rule-timeout", type=float, default=240, help="seconds to wait for the spoken rule to finish")
    args = p.parse_args(argv)
    args.videos = args.videos or ["@work/videos/streams"]
    try:
        counts = [int(x) for x in args.cams.split(",") if x.strip()]
        sets = parse_set(args.set)
    except ValueError as e:
        p.error(str(e))
    if not counts or min(counts) < 1:
        p.error("--cams needs camera counts such as 4,8")
    for sp in args.speech:
        if not Path(resolve(sp)).is_file():
            p.error(f"--speech: no such file {sp}")
    base = yaml.safe_load(Path(resolve(args.config)).read_text(encoding="utf-8"))
    run_dir = Path(resolve(args.out)) / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True)
    cores = os.cpu_count() or 1
    meta = {"started": datetime.now().isoformat(timespec="seconds"), "commit": git_head(), "config": args.config,
            "cams": counts, "seconds": args.seconds, "warmup": args.warmup, "codec": args.codec,
            "camera_fps": args.camera_fps, "size": args.size, "videos": args.videos, "set": args.set,
            "speech": [Path(x).name for x in args.speech], "lang": args.lang, "cores": cores}
    print(f"load test: {counts} cameras, {args.seconds:.0f} s each after {args.warmup:.0f} s warm-up -> {run_dir}",
          flush=True)
    results = []
    for n in counts:
        print(f"[{datetime.now():%H:%M:%S}] {n} cameras ...", flush=True)
        r = run_one(args, n, run_dir, base, sets, cores)
        results.append(r)
        brief = r.get("error") or (f"fps mean {r['fps_mean']}, min camera {r['fps_min_camera']}, "
                                   f"alerts {r['alerts']}, keeps up: {r['keeps_up']}")
        print(f"[{datetime.now():%H:%M:%S}] {n} cameras: {brief}", flush=True)
        (run_dir / "results.json").write_text(json.dumps({"meta": meta, "results": results}, indent=1,
                                                         ensure_ascii=False, default=str), encoding="utf-8")
    best = recommend(results)
    meta["recommended_max_cameras"] = best
    (run_dir / "results.json").write_text(json.dumps({"meta": meta, "results": results}, indent=1,
                                                     ensure_ascii=False, default=str), encoding="utf-8")
    print(table(results))
    print(f"most cameras that kept up: {best if best is not None else 'none'}  ({run_dir / 'results.json'})")
    return 0 if all(not r.get("error") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())

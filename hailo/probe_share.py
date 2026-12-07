"""Can the language model, speech and the detector share one UGen300?  (A2, #16)

One script answers the five questions of the task.  Run it on the shared chip machine as one
labelled job, so that the two programs of a test start inside the same job and never fight over
the chip with a second job:

    chip start i16-share --wait -- python hailo/probe_share.py --mode inproc  --hef <helmet.hef> --llm-hef <qwen.hef>
    chip start i16-share --wait -- python hailo/probe_share.py --mode ollama  --hef <helmet.hef> --model <name>
    chip start i16-share --wait -- python hailo/probe_share.py --mode cpu     --hef <helmet.hef> --model <name>

  (a) --mode ollama   hailo-ollama is a separate program.  The script opens the chip for the
                      detector, starts hailo-ollama as its child (--ollama-cmd), sends it a first
                      chat so that the model has to load, and records whether that worked.
                      --group-id sets the group of the detector's VDevice and, in the child's
                      environment, HAILO_OLLAMA_VDEVICE_GROUP_ID.  Run once without and once with it.
                      --order llm-first does the same the other way round (model first, then the
                      detector).
  (b) --mode inproc   one program, one VDevice: the detector, the language model (HailoRT GenAI)
                      and, with --whisper-hef, speech.  --order picks which loads first.
  (c) --mode cpu      the control: the detector on the chip, the language model on the host CPU
                      (an Ollama that is already running; --url).
  (d) --ollama-host   sets OLLAMA_HOST for hailo-ollama.  The report says where it answers and in
                      what scope it listens (all interfaces or loopback; no addresses).
  (e) --mode ollama or cpu   every draft sends the JSON schema of sayguard/rules/parser.py as
                      `format`; the report counts the replies that are valid JSON.
                      --also-without-format adds a control run.
                      --format-style json (any mode) sends `format` as the word json and writes the schema
                      into the last message instead, as sayguard/genai.py does.  The report also keeps the
                      first replies as they came (reply_samples) and counts the same replies again without
                      the end-of-turn marker GenAI leaves at their end (format_without_end_marker).

For every mode the detector runs in a thread on frames of a fixed size and the script measures it
alone, while the language model drafts the rules, and again alone afterwards; the model also drafts
a few sentences while the detector is held still.  The sentences are the development sentences of
tests/test_parser.py (CASES), never the held-out ones.  The report is printed and saved under
SAYGUARD_WORK/results (outside the repo; the numbers in it stay private).

The detector part times the chip call and the host-side work around it, but not the box decoding of
sayguard/detectors/hailo_backend.py, so compare the three phases of one run with each other, not
with the detector's own frame rate.

A run takes at most --max-minutes (the shared-machine rule is 30).  The script stops what it
started when it ends.  If the job is killed hard, the hailo-ollama it started can stay behind;
its process id is printed when it starts.
"""
from __future__ import annotations

import argparse
import ast
import atexit
import json
import os
import re
import shlex
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("SAYGUARD_WORK", "D:/ugen-work" if os.name == "nt" else "/mnt/d/ugen-work"))
DEFAULT_URL = {"ollama": "http://127.0.0.1:8000", "cpu": "http://127.0.0.1:11434"}
OLLAMA_PORT_DEFAULT = 8000
PROMPT_TOKENS = 300


# ---------------------------------------------------------------------------------------------
# the sentences and the check of a reply

def dev_sentences(n: int, path: Path | None = None) -> list[str]:
    """The first n sentences of CASES in tests/test_parser.py (development sentences).

    Read with ast, so that neither pytest nor the test module has to be importable here."""
    path = path or ROOT / "tests" / "test_parser.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "CASES" for t in node.targets):
            out = [e.elts[0].value for e in node.value.elts
                   if isinstance(e, ast.Tuple) and e.elts and isinstance(e.elts[0], ast.Constant)
                   and isinstance(e.elts[0].value, str)]
            if len(out) < n:
                raise SystemExit(f"{path.name} has {len(out)} development sentences, {n} were asked for")
            return out[:n]
    raise SystemExit(f"CASES not found in {path}")


def site_config() -> tuple[list[dict], dict]:
    import yaml
    from sayguard.config import DEFAULT_CONFIG

    cfg = yaml.safe_load(Path(DEFAULT_CONFIG).read_text(encoding="utf-8"))
    return cfg["cameras"], cfg["zones"]


def judge_reply(text: str | None, required: list[str], known_types) -> dict:
    """How far a reply is from what the rule parser needs: JSON object, required keys, a known type."""
    out = {"valid_json": False, "required_ok": False, "type_known": False}
    try:
        data = json.loads(text) if text else None
    except (TypeError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    out["valid_json"] = True
    out["required_ok"] = all(k in data for k in required)
    out["type_known"] = data.get("type") in known_types
    return out


def tally(judged: list[dict]) -> dict:
    keys = ("valid_json", "required_ok", "type_known")
    return {"sentences": len(judged), **{k: sum(1 for j in judged if j[k]) for k in keys}}


# ---------------------------------------------------------------------------------------------
# the detector loop and the phases

class DetectorLoop:
    """Runs `run_batch()` in a thread, one batch after another, and counts the frames."""

    def __init__(self, run_batch, batch: int, max_errors: int = 5):
        self.run_batch, self.batch, self.max_errors = run_batch, batch, max_errors
        self.frames = 0
        self.errors: list[str] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._go = threading.Event()
        self._idle = threading.Event()
        self._thread = threading.Thread(target=self._run, name="detector-loop", daemon=True)

    def start(self) -> None:
        self._go.set()
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._go.is_set():
                self._idle.set()
                self._go.wait(0.02)
                continue
            self._idle.clear()
            try:
                self.run_batch()
            except Exception as e:                       # the chip call failing is itself a result
                with self._lock:
                    self.errors.append(f"{type(e).__name__}: {e}"[:300])
                    if len(self.errors) >= self.max_errors:
                        break
                time.sleep(0.05)
                continue
            with self._lock:
                self.frames += self.batch
        self._idle.set()

    def snapshot(self) -> tuple[float, int]:
        with self._lock:
            return time.monotonic(), self.frames

    def hold(self, timeout: float = 10.0) -> bool:
        """Stop sending frames and wait until the batch in flight is done."""
        self._go.clear()
        return self._idle.wait(timeout)

    def release(self) -> None:
        self._idle.clear()
        self._go.set()

    def stop(self) -> None:
        self._stop.set()
        self._go.set()
        self._thread.join(timeout=15)

    @property
    def failed(self) -> bool:
        return bool(self.errors) and len(self.errors) >= self.max_errors


def rate(a: tuple[float, int], b: tuple[float, int]) -> float | None:
    dt = b[0] - a[0]
    return round((b[1] - a[1]) / dt, 3) if dt > 0 else None


def measure(loop: DetectorLoop, seconds: float, sleep=time.sleep) -> dict:
    a = loop.snapshot()
    sleep(seconds)
    b = loop.snapshot()
    return {"seconds": round(b[0] - a[0], 3), "fps": rate(a, b)}


def spread(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": round(statistics.median(values), 3), "max": round(max(values), 3)}


END_OF_TURN = ("<|im_end|>", "<|endoftext|>")      # what GenAI generate_all leaves at the end of a reply


def strip_end_of_turn(text):
    """The reply without the end-of-turn marker GenAI leaves in it; anything else is untouched."""
    if not isinstance(text, str):
        return text
    out = text.rstrip()
    while True:
        for tok in END_OF_TURN:
            if out.endswith(tok):
                out = out[:-len(tok)].rstrip()
                break
        else:
            return out


REPLY_SAMPLES = 3            # replies kept in the report as they came
REPLY_SAMPLE_CHARS = 800


def draft_all(draft, sentences: list[str], deadline: float | None, clock=time.monotonic) -> dict:
    """draft(sentence) -> reply text (None when it failed).  Times every call."""
    seconds, replies, failures, stopped = [], [], [], False
    for s in sentences:
        if deadline is not None and clock() > deadline:
            stopped = True
            break
        t0 = clock()
        try:
            replies.append(draft(s))
        except Exception as e:
            replies.append(None)
            failures.append(f"{type(e).__name__}: {e}"[:300])
        seconds.append(clock() - t0)
    out = {"latency_s": spread(seconds), "failures": failures[:5], "failed": len(failures), "replies": replies}
    if stopped:
        out["stopped_at_deadline"] = True
    return out


def run_phases(loop: DetectorLoop | None, draft, sentences: list[str], judge, *, baseline_s: float,
               after_s: float, alone_n: int, extras: dict | None = None, deadline: float | None = None,
               sleep=time.sleep) -> dict:
    """The measurement: the detector alone, the model alone, both together, the detector alone again.

    `extras` maps a name to a callable that runs once while the detector is busy (speech)."""
    rep: dict = {}
    if loop:
        rep["detector_alone"] = measure(loop, baseline_s, sleep)
        if loop.hold():
            res = draft_all(draft, sentences[:alone_n], deadline)
            rep["model_alone"] = {"latency_s": res["latency_s"], "failed": res["failed"]}
        else:
            rep["model_alone"] = {"error": "the detector did not stop in time"}
        loop.release()
    t0 = loop.snapshot() if loop else None
    res = draft_all(draft, sentences, deadline)
    t1 = loop.snapshot() if loop else None
    replies = res.pop("replies")
    rep["together"] = {**res, "detector_fps": rate(t0, t1) if loop else None, "format": tally([judge(r) for r in replies]),
                       # the same replies without the end-of-turn marker: tells a marker from a reply that is not JSON
                       "format_without_end_marker": tally([judge(strip_end_of_turn(r)) for r in replies]),
                       # the first replies as they came, to see why a reply is not JSON (fenced, prose, cut off)
                       "reply_samples": [r[:REPLY_SAMPLE_CHARS] if isinstance(r, str) else r for r in replies[:REPLY_SAMPLES]]}
    for name, fn in (extras or {}).items():
        a = loop.snapshot() if loop else None
        s0 = time.monotonic()
        try:
            fn()
            err = None
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:300]
        rep[name] = {"seconds": round(time.monotonic() - s0, 3), "error": err,
                     "detector_fps": rate(a, loop.snapshot()) if loop else None}
    if loop:
        rep["detector_after"] = measure(loop, after_s, sleep)
        if loop.errors:
            rep["detector_errors"] = loop.errors[:5]
    return rep


# ---------------------------------------------------------------------------------------------
# steps and cleanup

class Report:
    def __init__(self, args: argparse.Namespace):
        self.data: dict = {"mode": args.mode, "order": args.order, "scheduler": args.scheduler,
                           "group_id_set": bool(args.group_id), "format_style": args.format_style, "steps": [],
                           "phases": {}}
        self.ok = True
        self._closers: list = []

    def step(self, name: str, fn, *, fatal: bool = False):
        """Run fn, record the outcome.  Returns (ok, value)."""
        t0 = time.monotonic()
        try:
            value = fn()
        except Exception as e:
            self.ok = False
            self.data["steps"].append({"step": name, "ok": False, "seconds": round(time.monotonic() - t0, 3),
                                       "error": f"{type(e).__name__}: {e}"[:400]})
            if fatal:
                raise
            return False, None
        self.data["steps"].append({"step": name, "ok": True, "seconds": round(time.monotonic() - t0, 3)})
        return True, value

    def on_close(self, name: str, fn) -> None:
        self._closers.append((name, fn))

    def close_all(self) -> None:
        errors = []
        while self._closers:
            name, fn = self._closers.pop()
            try:
                fn()
            except Exception as e:
                errors.append(f"{name}: {type(e).__name__}: {e}"[:300])
        if errors:
            self.ok = False
            self.data["cleanup_errors"] = errors


# ---------------------------------------------------------------------------------------------
# the chip: one VDevice, the detector, the GenAI models

def open_vdevice(args):
    from hailo_platform import HailoSchedulingAlgorithm, VDevice

    params = VDevice.create_params()
    if args.scheduler == "round_robin":
        params.scheduling_algorithm = HailoSchedulingAlgorithm.ROUND_ROBIN
    if args.group_id:
        params.group_id = args.group_id
    return VDevice(params)


def open_detector(vdevice, hef: str, batch: int, image: str | None = None):
    """The same calls as sayguard/detectors/hailo_backend.py, on a VDevice that the caller owns.
    Returns (run_batch, close)."""
    import numpy as np
    from hailo_platform import FormatType

    model = vdevice.create_infer_model(hef)
    model.set_batch_size(batch)
    model.output().set_format_type(FormatType.FLOAT32)
    configured = model.configure()
    h, w = model.input().shape[:2]
    if image:
        import cv2
        img = cv2.imread(image)
        if img is None:
            raise FileNotFoundError(f"cannot read the image {Path(image).name}")
        frame = cv2.cvtColor(cv2.resize(img, (w, h)), cv2.COLOR_BGR2RGB)
    else:
        frame = np.random.default_rng(0).integers(0, 255, (h, w, 3), dtype=np.uint8)
    frame = np.ascontiguousarray(frame)

    def run_batch():
        bindings = []
        for _ in range(batch):
            b = configured.create_bindings()
            b.input().set_buffer(frame)
            b.output().set_buffer(np.empty(model.output().shape, dtype=np.float32))
            bindings.append(b)
        if hasattr(configured, "run_async"):
            seen = []
            def on_done(completion_info):
                seen.append(getattr(completion_info, "exception", None))
            configured.run_async(bindings, on_done).wait(1000)
            if seen and seen[0] is not None:
                raise seen[0]
        else:
            configured.run(bindings, 1000)

    def close():
        nonlocal configured, model
        configured = model = None
        import gc
        gc.collect()

    return run_batch, close


def read_wav(path: str):
    """16 kHz mono PCM16 -> float32 in [-1, 1) (what Speech2Text takes)."""
    import wave

    import numpy as np
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise ValueError("the audio must be 16 kHz, mono, 16-bit PCM")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype("float32") / 32768.0


def with_schema_note(messages: list[dict], schema: dict | None) -> list[dict]:
    """The schema asked for in the last message, as sayguard/genai.py does when a server cannot take it as `format`.
    schema None: the messages as they are.  The messages must be the non-empty list llm_prompt gives, with string
    contents, and are not checked again for an earlier note: a caller builds them afresh for every sentence."""
    if schema is None:
        return messages
    note = "\n\nRespond strictly in valid JSON matching this schema: " + json.dumps(schema, ensure_ascii=False)
    return [*messages[:-1], {**messages[-1], "content": messages[-1]["content"] + note}]


def genai_drafter(llm, cameras, zones, temperature: float = 0.1, note_schema: dict | None = None):
    from sayguard.rules.parser import llm_prompt

    def draft(sentence: str) -> str:
        llm.clear_context()                      # every sentence on its own, as a request would be
        # HailoRT GenAI C++ requires temperature > 0
        return llm.generate_all(with_schema_note(llm_prompt(sentence, cameras, zones), note_schema),
                                temperature=temperature,
                                max_generated_tokens=PROMPT_TOKENS)
    return draft


# ---------------------------------------------------------------------------------------------
# the Ollama-style server

def http_json(method: str, url: str, body: dict | None = None, timeout: float = 5.0):
    import httpx

    r = httpx.request(method, url, json=body, timeout=timeout)
    return r.status_code, r


def server_up(base: str, timeout: float = 3.0) -> bool:
    try:
        return http_json("GET", f"{base}/api/tags", timeout=timeout)[0] == 200
    except Exception:
        return False


def chat(base: str, model: str, messages: list[dict], fmt, timeout_s: float, max_tokens: int = PROMPT_TOKENS) -> str:
    body = {"model": model, "messages": messages, "stream": False,
            "options": {"temperature": 0.0, "num_predict": max_tokens}}
    if fmt is not None:
        body["format"] = fmt
    status, r = http_json("POST", f"{base}/api/chat", body, timeout=timeout_s)
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {r.text[:200]}")
    return r.json()["message"]["content"]


def http_drafter(base: str, model: str, cameras, zones, fmt, timeout_s: float, note_schema: dict | None = None):
    from sayguard.rules.parser import llm_prompt

    def draft(sentence: str) -> str:
        return chat(base, model, with_schema_note(llm_prompt(sentence, cameras, zones), note_schema), fmt, timeout_s)
    return draft


def spawn_server(cmd: str, host: str, group_id: str, log_path: Path):
    """Start hailo-ollama as a child.  OLLAMA_HOST and HAILO_OLLAMA_VDEVICE_GROUP_ID only when given."""
    env = dict(os.environ)
    if host:
        env["OLLAMA_HOST"] = host
    if group_id:
        env["HAILO_OLLAMA_VDEVICE_GROUP_ID"] = group_id
    argv = [a.strip('"') for a in shlex.split(cmd, posix=os.name != "nt")]
    log = open(log_path, "wb")
    proc = subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    proc._probe_log = log                                  # closed in stop_server
    return proc


def stop_server(proc) -> None:
    """Stop the child we started.  On Windows terminate() is as hard as it gets and leaves the child's own
    children behind (a launcher in front of the real program), so the whole tree of our child goes."""
    try:
        if proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(10)
    finally:
        log = getattr(proc, "_probe_log", None)
        if log:
            log.close()


def wait_for_server(base: str, proc, timeout_s: float, sleep=time.sleep) -> dict:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        if proc is not None and proc.poll() is not None:
            return {"state": "exited", "returncode": proc.returncode, "seconds": round(time.monotonic() - t0, 1)}
        if server_up(base, timeout=1.0):
            return {"state": "up", "seconds": round(time.monotonic() - t0, 1)}
        sleep(0.5)
    return {"state": "timeout", "seconds": round(time.monotonic() - t0, 1)}


def tail(path: Path, n: int = 400) -> str:
    try:
        return path.read_bytes()[-n:].decode("utf-8", "replace")
    except OSError:
        return ""


def listening_scopes(netstat_text: str, pids: int | set[int] | list[int]) -> list[dict]:
    """The listening TCP sockets of one process from `netstat -ano`: scope (all/loopback/other) and port.
    No addresses: the report goes into places that must not carry them."""
    pid_strs = {str(pids)} if isinstance(pids, int) else {str(p) for p in pids}
    out = []
    for line in netstat_text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING" or parts[4] not in pid_strs:
            continue
        host, _, port = parts[1].rpartition(":")
        host = host.strip("[]")
        scope = "all" if host in ("0.0.0.0", "::", "*") else "loopback" if host in ("127.0.0.1", "::1") else "other"
        if port.isdigit():
            out.append({"scope": scope, "port": int(port)})
    return out


def where_it_listens(pid: int) -> list[dict] | None:
    if os.name != "nt":
        return None
    pids = {pid}
    try:
        import psutil
        p = psutil.Process(pid)
        for c in p.children(recursive=True):
            pids.add(c.pid)
    except Exception:
        pass
    try:
        # errors=replace: the output is in the machine's code page, and a byte that does not decode would otherwise
        # leave stdout None (the reader thread dies) and stop the whole run here
        r = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, errors="replace", timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return listening_scopes(r.stdout or "", pids)


def base_from_host(host: str) -> str:
    host = re.sub(r"^https?://", "", host.strip().rstrip("/"))
    return f"http://{host}"


# ---------------------------------------------------------------------------------------------
# the modes

def run_inproc(args, rep: Report, cameras, zones, sentences, deadline) -> None:
    import numpy as np
    from sayguard.rules.parser import RULE_TYPES, llm_schema

    from hailo_platform.genai import LLM, Speech2Text, Speech2TextTask      # an ImportError here is the answer

    ok, vd = rep.step("open the VDevice", lambda: open_vdevice(args), fatal=True)
    rep.on_close("release the VDevice", vd.release)
    loop, llm, s2t = None, None, None

    def load_detector():
        nonlocal loop
        run_batch, close = open_detector(vd, args.hef, args.batch, args.image)
        rep.on_close("close the detector", close)
        loop = DetectorLoop(run_batch, args.batch)
        loop.start()

    def load_llm():
        nonlocal llm
        llm = LLM(vd, args.llm_hef)
        rep.on_close("release the language model", llm.release)

    try:
        loaders = [("load the detector", load_detector), ("load the language model", load_llm)]
        for name, fn in (loaders if args.order == "detector-first" else loaders[::-1]):
            rep.step(name, fn)
        if args.whisper_hef:
            def load_s2t():
                nonlocal s2t
                s2t = Speech2Text(vd, args.whisper_hef)
                rep.on_close("release speech", s2t.release)
            rep.step("load speech", load_s2t)
        if llm is None:
            return
        extras = {}
        if s2t is not None:
            audio = read_wav(args.audio) if args.audio else np.zeros(16000 * 5, dtype="float32")
            extras["speech"] = lambda: s2t.generate_all_text(audio, task=Speech2TextTask.TRANSCRIBE, language=args.language)
        judge = lambda t: judge_reply(t, llm_schema()["required"], RULE_TYPES)
        note = llm_schema() if args.format_style == "json" else None
        rep.data["phases"] = run_phases(loop, genai_drafter(llm, cameras, zones, note_schema=note), sentences, judge,
                                        baseline_s=args.baseline_s, after_s=args.after_s, alone_n=args.alone_n,
                                        extras=extras, deadline=deadline)
    finally:
        if loop is not None:
            loop.stop()


def run_http(args, rep: Report, cameras, zones, sentences, deadline) -> None:
    """--mode ollama (hailo-ollama as a child) and --mode cpu (an Ollama that is already running)."""
    from sayguard.rules.parser import RULE_TYPES, llm_schema

    base = args.url or (base_from_host(args.ollama_host) if args.ollama_host else DEFAULT_URL[args.mode])
    spawn = args.mode == "ollama" and not args.no_spawn
    proc = None
    log_path = Path(args.out).with_suffix(".server.log") if args.out else WORK / "results" / "probe_share_server.log"
    loop = None
    chat_timeout = args.chat_timeout_s

    ok, vd = rep.step("open the VDevice", lambda: open_vdevice(args), fatal=True)
    rep.on_close("release the VDevice", vd.release)

    def load_detector():
        nonlocal loop
        run_batch, close = open_detector(vd, args.hef, args.batch, args.image)
        rep.on_close("close the detector", close)
        loop = DetectorLoop(run_batch, args.batch)
        loop.start()

    def start_server():
        nonlocal proc
        if spawn:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            proc = spawn_server(args.ollama_cmd, args.ollama_host, args.group_id, log_path)
            rep.on_close("stop the server", lambda: stop_server(proc))
            print(f"started the server, process id {proc.pid}", flush=True)
        state = wait_for_server(base, proc, args.server_wait_s if spawn else min(args.server_wait_s, 5.0))
        rep.data["server"] = {"spawned": spawn, **state}
        if args.mode == "ollama":
            default = f"http://127.0.0.1:{OLLAMA_PORT_DEFAULT}"
            where = {"requested_address_answers": server_up(base),
                     "default_port_answers": server_up(default) if base != default else None,
                     "listening": where_it_listens(proc.pid) if proc is not None else None}
            rep.data["server"]["where"] = where
        if state["state"] != "up":
            rep.data["server"]["log_tail"] = tail(log_path) if spawn else ""
            raise RuntimeError(f"the server did not come up ({state['state']})")

    def first_chat():
        chat(base, args.model, [{"role": "user", "content": "Reply with the word ok."}], None, chat_timeout, max_tokens=8)

    def server_part():
        ok_s, _ = rep.step("start or reach the server", start_server)
        if not ok_s:
            return False
        ok_c, _ = rep.step("first chat (the model has to load)", first_chat)
        return ok_c

    try:
        parts = [("detector", lambda: rep.step("load the detector", load_detector)[0]), ("server", server_part)]
        if args.order == "llm-first":
            parts = parts[::-1]
        results = {}
        for name, fn in parts:
            results[name] = fn()
        if not (results.get("detector") and results.get("server")):
            return
        fmt = llm_schema()
        judge = lambda t: judge_reply(t, fmt["required"], RULE_TYPES)
        # "json": `format` is the word json and the schema goes into the prompt (what sayguard/genai.py and the
        # llm client do for a server that answers HTTP 500 to a schema as `format`)
        as_json = args.format_style == "json"
        rep.data["phases"] = run_phases(loop, http_drafter(base, args.model, cameras, zones, "json" if as_json else fmt,
                                                           chat_timeout, fmt if as_json else None),
                                        sentences, judge, baseline_s=args.baseline_s, after_s=args.after_s,
                                        alone_n=args.alone_n, deadline=deadline)
        if args.also_without_format:
            res = draft_all(http_drafter(base, args.model, cameras, zones, None, chat_timeout), sentences, deadline)
            rep.data["phases"]["without_format"] = {
                "failed": res["failed"], "format": tally([judge(r) for r in res["replies"]])}
    finally:
        if loop is not None:
            loop.stop()


# ---------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", required=True, choices=["inproc", "ollama", "cpu"])
    p.add_argument("--hef", help="the detector HEF (the hard-hat one), on the machine that runs this")
    p.add_argument("--batch", type=int, default=8)
    p.add_argument("--image", help="one image for the detector frames (default: a fixed noise frame)")
    p.add_argument("--scheduler", choices=["round_robin", "none"], default="round_robin",
                   help="the VDevice's scheduling algorithm (the detector uses round_robin)")
    p.add_argument("--group-id", default="", help="VDevice group id; with --mode ollama also set for hailo-ollama")
    p.add_argument("--order", choices=["detector-first", "llm-first"], default="detector-first")
    p.add_argument("--format-style", choices=["schema", "json"], default="schema",
                   help="schema: the JSON schema is sent as `format` (ollama, cpu) and not asked for at all (inproc). "
                        "json: `format` is the word json (ollama, cpu) and the schema is written into the last message "
                        "(ollama, cpu, inproc)")
    p.add_argument("--sentences", type=int, default=20, help="development sentences to draft (default 20)")
    p.add_argument("--alone-n", type=int, default=3, help="sentences drafted with the detector held still")
    p.add_argument("--baseline-s", type=float, default=10.0)
    p.add_argument("--after-s", type=float, default=5.0)
    p.add_argument("--max-minutes", type=float, default=25.0, help="stop drafting after this long")
    g = p.add_argument_group("--mode inproc")
    g.add_argument("--llm-hef", help="Qwen2.5-1.5B GenAI HEF")
    g.add_argument("--whisper-hef", help="Whisper-Small GenAI HEF (optional)")
    g.add_argument("--audio", help="16 kHz mono 16-bit WAV for speech (default: 5 s of silence)")
    g.add_argument("--language", default=None, help="ISO-639-1 code for speech (default: detect)")
    g = p.add_argument_group("--mode ollama and cpu")
    g.add_argument("--model", help="the model name the server knows")
    g.add_argument("--url", help="base URL of the server (default: from --ollama-host, else the mode's usual port)")
    g.add_argument("--ollama-cmd", default="hailo-ollama", help="command that starts hailo-ollama")
    g.add_argument("--ollama-host", default="", help="value for OLLAMA_HOST of the child (empty: not set)")
    g.add_argument("--no-spawn", action="store_true", help="use a hailo-ollama that is already running")
    g.add_argument("--server-wait-s", type=float, default=60.0)
    g.add_argument("--chat-timeout-s", type=float, default=120.0)
    g.add_argument("--also-without-format", action="store_true", help="draft once more without `format` (control)")
    p.add_argument("--out", help="where to save the report (default: SAYGUARD_WORK/results)")
    return p


def check_args(p: argparse.ArgumentParser, a: argparse.Namespace) -> None:
    if not a.hef:
        p.error("--hef is required: the detector is the other half of every test")
    if a.mode == "inproc" and not a.llm_hef:
        p.error("--mode inproc needs --llm-hef")
    if a.mode in ("ollama", "cpu") and not a.model:
        p.error(f"--mode {a.mode} needs --model")
    if a.mode == "cpu" and (a.no_spawn or a.ollama_host):
        p.error("--mode cpu does not start a server; --no-spawn and --ollama-host are for --mode ollama")
    if a.sentences < 1 or a.alone_n < 0 or a.alone_n > a.sentences:
        p.error("--sentences must be at least 1 and --alone-n between 0 and --sentences")
    for name in ("hef", "llm_hef", "whisper_hef", "audio", "image"):
        v = getattr(a, name, None)
        if v and not Path(v).is_file():
            p.error(f"--{name.replace('_', '-')}: no such file: {Path(v).name}")


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    check_args(p, args)
    sys.path.insert(0, str(ROOT))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if not args.out:
        args.out = str(WORK / "results" / f"probe_share_{args.mode}_{stamp}.json")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)

    sentences = dev_sentences(args.sentences)
    cameras, zones = site_config()
    deadline = time.monotonic() + args.max_minutes * 60
    rep = Report(args)
    atexit.register(rep.close_all)
    try:
        {"inproc": run_inproc, "ollama": run_http, "cpu": run_http}[args.mode](args, rep, cameras, zones, sentences, deadline)
    except Exception as e:
        rep.ok = False
        rep.data["aborted"] = f"{type(e).__name__}: {e}"[:400]
    finally:
        rep.close_all()
    rep.data["ok"] = rep.ok and "aborted" not in rep.data
    text = json.dumps(rep.data, ensure_ascii=False, indent=2)
    Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    print(f"\nreport saved: {Path(args.out).name} (in the results folder)", flush=True)
    return 0 if rep.data["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

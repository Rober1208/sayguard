"""hailo/probe_share.py: the chip experiment of A2 (#16).

The experiment itself needs the chip.  What can be checked here is everything around it: the
sentences it uses, how a reply is judged, the detector loop and the phases, how it starts and stops
hailo-ollama, and the order in which it opens and closes things on a stand-in for HailoRT.  A pass
here says the script does what it claims on a stand-in; it says nothing about the chip.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import socket
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "hailo" / "probe_share.py"


@pytest.fixture(scope="module")
def ps():
    spec = importlib.util.spec_from_file_location("probe_share", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["probe_share"] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("probe_share", None)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------- the script itself

def test_help_runs_without_the_chip_libraries():
    r = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "--mode" in r.stdout and "--group-id" in r.stdout


@pytest.mark.parametrize("argv, message", [
    (["--mode", "cpu"], "--hef is required"),
    (["--mode", "inproc", "--hef", "{hef}"], "needs --llm-hef"),
    (["--mode", "ollama", "--hef", "{hef}"], "needs --model"),
    (["--mode", "cpu", "--hef", "{hef}", "--model", "m", "--ollama-host", "x:1"], "does not start a server"),
    (["--mode", "cpu", "--hef", "{hef}", "--model", "m", "--sentences", "3", "--alone-n", "4"], "--alone-n"),
    (["--mode", "cpu", "--hef", "nope.hef", "--model", "m"], "no such file"),
])
def test_arguments_that_cannot_work_are_refused_before_the_chip_is_touched(ps, tmp_path, capsys, argv, message):
    hef = tmp_path / "d.hef"
    hef.write_bytes(b"x")
    with pytest.raises(SystemExit) as e:
        ps.check_args(ps.build_parser(), ps.build_parser().parse_args([a.replace("{hef}", str(hef)) for a in argv]))
    assert e.value.code == 2 and message in capsys.readouterr().err


# ---------------------------------------------------------------------------- the sentences

def test_the_sentences_are_the_development_sentences(ps):
    from tests.test_parser import CASES

    got = ps.dev_sentences(20)
    assert got == [c[0] for c in CASES[:20]] and len(set(got)) == 20


def test_no_held_out_sentence_is_ever_used(ps):
    site = json.loads((ROOT / "tests" / "site_rule_sentences.json").read_text(encoding="utf-8"))
    held = {x["text"] for k in ("heldout", "heldout2") for x in site[k]}
    tree = ast.parse((ROOT / "scripts" / "eval_rules.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "HELDOUT" for t in node.targets):
            held |= {e.elts[0].value if isinstance(e, ast.Tuple) else e.value for e in node.value.elts}
    assert len(held) > 40
    assert not held & set(ps.dev_sentences(32))


def test_asking_for_more_sentences_than_there_are_stops(ps):
    with pytest.raises(SystemExit, match="development sentences"):
        ps.dev_sentences(10_000)


@pytest.mark.parametrize("text, valid, required, known", [
    ('{"name": "a", "type": "no_helmet", "message": "m"}', True, True, True),
    ('{"name": "a", "type": "made_up", "message": "m"}', True, True, False),
    ('{"name": "a", "type": "no_helmet"}', True, False, True),
    ("[1, 2]", False, False, False),
    ("Sure! Here you go: {}", False, False, False),
    ("", False, False, False),
    (None, False, False, False),
])
def test_judging_a_reply(ps, text, valid, required, known):
    got = ps.judge_reply(text, ["name", "type", "message"], {"no_helmet", "person_present"})
    assert (got["valid_json"], got["required_ok"], got["type_known"]) == (valid, required, known)


def test_tally_counts_each_check(ps):
    j = [{"valid_json": True, "required_ok": True, "type_known": False},
         {"valid_json": True, "required_ok": False, "type_known": False},
         {"valid_json": False, "required_ok": False, "type_known": False}]
    assert ps.tally(j) == {"sentences": 3, "valid_json": 2, "required_ok": 1, "type_known": 0}


# ---------------------------------------------------------------------------- the detector loop

def test_the_loop_counts_frames_by_batch(ps):
    calls = []
    loop = ps.DetectorLoop(lambda: (calls.append(1), time.sleep(0.001)), batch=8)
    loop.start()
    time.sleep(0.1)
    loop.stop()
    assert len(calls) > 3 and loop.frames == 8 * len(calls) and not loop.errors


def test_a_held_loop_is_quiet_until_it_is_released(ps):
    loop = ps.DetectorLoop(lambda: time.sleep(0.002), batch=1)
    loop.start()
    time.sleep(0.05)
    assert loop.hold() is True
    frozen = loop.snapshot()[1]
    time.sleep(0.1)
    assert loop.snapshot()[1] == frozen
    loop.release()
    time.sleep(0.1)
    assert loop.snapshot()[1] > frozen
    loop.stop()


def test_a_failing_chip_call_is_recorded_and_ends_the_loop(ps):
    def boom():
        raise RuntimeError("libhailort failed with error: 98 (HAILO_LIBUSB_FAILURE)")

    loop = ps.DetectorLoop(boom, batch=1, max_errors=3)
    loop.start()
    loop._thread.join(timeout=5)
    assert not loop._thread.is_alive() and loop.failed and loop.frames == 0
    assert len(loop.errors) == 3 and "HAILO_LIBUSB_FAILURE" in loop.errors[0]
    assert loop.hold() is True                       # a dead loop does not hang the phases
    loop.stop()


def test_rate_and_measure(ps):
    assert ps.rate((10.0, 100), (12.0, 160)) == 30.0
    assert ps.rate((10.0, 100), (10.0, 160)) is None


def test_spread(ps):
    assert ps.spread([]) == {"n": 0}
    assert ps.spread([1.0, 3.0, 2.0]) == {"n": 3, "median": 2.0, "max": 3.0}


# ---------------------------------------------------------------------------- the phases

def test_drafting_survives_a_failing_reply_and_stops_at_the_deadline(ps):
    def draft(s):
        if s == "bad":
            raise TimeoutError("took too long")
        return s.upper()

    out = ps.draft_all(draft, ["a", "bad", "b"], deadline=None)
    assert out["replies"] == ["A", None, "B"] and out["failed"] == 1 and "TimeoutError" in out["failures"][0]
    assert out["latency_s"]["n"] == 3

    late = ps.draft_all(draft, ["a", "b"], deadline=time.monotonic() - 1)
    assert late["replies"] == [] and late["stopped_at_deadline"] is True and late["latency_s"] == {"n": 0}


def test_the_phases_hold_the_detector_still_for_the_model_alone_run(ps):
    loop = ps.DetectorLoop(lambda: time.sleep(0.002), batch=4)
    loop.start()
    seen = []

    def draft(s):
        before = loop.snapshot()[1]
        time.sleep(0.03)
        seen.append((before, loop.snapshot()[1]))
        return json.dumps({"name": "n", "type": "no_helmet", "message": "m"})

    judge = lambda t: ps.judge_reply(t, ["name", "type", "message"], {"no_helmet"})
    rep = ps.run_phases(loop, draft, ["s"] * 5, judge, baseline_s=0.05, after_s=0.05, alone_n=2,
                        extras={"speech": lambda: time.sleep(0.03)})
    loop.stop()

    assert [a == b for a, b in seen[:2]] == [True, True]          # held still while the model was alone
    assert all(b > a for a, b in seen[2:])                        # running while both were busy
    assert rep["detector_alone"]["fps"] > 0 and rep["detector_after"]["fps"] > 0
    assert rep["model_alone"]["latency_s"]["n"] == 2 and rep["together"]["latency_s"]["n"] == 5
    assert rep["together"]["detector_fps"] > 0
    assert rep["together"]["format"] == {"sentences": 5, "valid_json": 5, "required_ok": 5, "type_known": 5}
    assert rep["speech"]["error"] is None and rep["speech"]["detector_fps"] > 0
    assert len(seen) == 7                                         # 2 alone + 5 together, nothing twice


def test_a_phase_that_fails_is_reported_not_raised(ps):
    loop = ps.DetectorLoop(lambda: time.sleep(0.001), batch=1)
    loop.start()

    def broken():
        raise RuntimeError("speech model not loaded")

    rep = ps.run_phases(loop, lambda s: "{}", ["s"], lambda t: ps.judge_reply(t, [], set()), baseline_s=0.02,
                        after_s=0.02, alone_n=0, extras={"speech": broken})
    loop.stop()
    assert "not loaded" in rep["speech"]["error"]


def test_without_a_detector_the_model_is_still_timed(ps):
    rep = ps.run_phases(None, lambda s: "{}", ["a", "b"], lambda t: ps.judge_reply(t, [], set()), baseline_s=0,
                        after_s=0, alone_n=1)
    assert rep["together"]["latency_s"]["n"] == 2 and rep["together"]["detector_fps"] is None
    assert "detector_alone" not in rep


# ---------------------------------------------------------------------------- the report and cleanup

def test_steps_record_their_outcome_and_cleanup_runs_in_reverse_order(ps):
    rep = ps.Report(ps.build_parser().parse_args(["--mode", "cpu"]))
    order = []
    assert rep.step("fine", lambda: 5) == (True, 5)
    ok, _ = rep.step("broken", lambda: (_ for _ in ()).throw(OSError("no device")))
    assert not ok and not rep.ok and "OSError: no device" in rep.data["steps"][1]["error"]
    with pytest.raises(OSError):
        rep.step("fatal", lambda: (_ for _ in ()).throw(OSError("x")), fatal=True)
    rep.on_close("first", lambda: order.append("first"))
    rep.on_close("second", lambda: (_ for _ in ()).throw(RuntimeError("stuck")))
    rep.on_close("third", lambda: order.append("third"))
    rep.close_all()
    assert order == ["third", "first"]                            # a closer that fails does not stop the rest
    assert "second: RuntimeError: stuck" in rep.data["cleanup_errors"][0]
    rep.close_all()                                               # a second call is harmless
    assert order == ["third", "first"]


# ---------------------------------------------------------------------------- the server

CHILD = r'''
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

port = int(os.environ["OLLAMA_HOST"].rsplit(":", 1)[1]) if os.environ.get("OLLAMA_HOST") else int(sys.argv[1])
env = {"host": os.environ.get("OLLAMA_HOST"), "group": os.environ.get("HAILO_OLLAMA_VDEVICE_GROUP_ID")}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self): self._send({"models": [], "env": env})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        content = json.dumps({"name": "n", "type": "no_helmet", "message": "m"}) if "format" in body else "ok"
        self._send({"message": {"role": "assistant", "content": content}})

HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


@pytest.fixture
def child(tmp_path):
    path = tmp_path / "fake_hailo_ollama.py"
    path.write_text(CHILD, encoding="utf-8")
    return f'"{sys.executable}" "{path}"'


def test_the_server_is_started_with_the_settings_it_was_given(ps, child, tmp_path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("HAILO_OLLAMA_VDEVICE_GROUP_ID", raising=False)
    port = free_port()
    proc = ps.spawn_server(child, f"127.0.0.1:{port}", "shared", tmp_path / "server.log")
    try:
        state = ps.wait_for_server(f"http://127.0.0.1:{port}", proc, 20)
        assert state["state"] == "up"
        env = ps.http_json("GET", f"http://127.0.0.1:{port}/api/tags")[1].json()["env"]
        assert env == {"host": f"127.0.0.1:{port}", "group": "shared"}
    finally:
        ps.stop_server(proc)
    assert proc.poll() is not None and not ps.server_up(f"http://127.0.0.1:{port}")


def test_settings_that_were_not_given_are_not_passed_on(ps, child, tmp_path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("HAILO_OLLAMA_VDEVICE_GROUP_ID", raising=False)
    port = free_port()
    proc = ps.spawn_server(f"{child} {port}", "", "", tmp_path / "server.log")
    try:
        assert ps.wait_for_server(f"http://127.0.0.1:{port}", proc, 20)["state"] == "up"
        assert ps.http_json("GET", f"http://127.0.0.1:{port}/api/tags")[1].json()["env"] == {"host": None, "group": None}
    finally:
        ps.stop_server(proc)


def test_a_server_that_exits_at_once_or_never_answers_is_told_apart(ps, tmp_path):
    gone = ps.spawn_server(f'"{sys.executable}" -c "import sys; sys.exit(3)"', "", "", tmp_path / "a.log")
    try:
        assert ps.wait_for_server(f"http://127.0.0.1:{free_port()}", gone, 20) | {"seconds": 0} == {
            "state": "exited", "returncode": 3, "seconds": 0}
    finally:
        ps.stop_server(gone)
    silent = ps.spawn_server(f'"{sys.executable}" -c "import time; time.sleep(60)"', "", "", tmp_path / "b.log")
    try:
        assert ps.wait_for_server(f"http://127.0.0.1:{free_port()}", silent, 0.6)["state"] == "timeout"
    finally:
        ps.stop_server(silent)
    assert silent.poll() is not None


def test_what_the_server_printed_is_kept_for_the_report(ps, tmp_path):
    proc = ps.spawn_server(f'"{sys.executable}" -c "print(\'could not open the device\')"', "", "", tmp_path / "c.log")
    proc.wait(20)
    ps.stop_server(proc)
    assert "could not open the device" in ps.tail(tmp_path / "c.log")
    assert ps.tail(tmp_path / "missing.log") == ""


NETSTAT = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:8000           0.0.0.0:0              LISTENING       4321
  TCP    [::]:8000              [::]:0                 LISTENING       4321
  TCP    127.0.0.1:11434        0.0.0.0:0              LISTENING       4321
  TCP    203.0.113.7:9000        0.0.0.0:0              LISTENING       4321
  TCP    127.0.0.1:8000         127.0.0.1:50000        ESTABLISHED     4321
  TCP    0.0.0.0:445            0.0.0.0:0              LISTENING       4
"""


def test_where_a_process_listens_names_the_scope_and_never_an_address(ps):
    got = ps.listening_scopes(NETSTAT, 4321)
    assert got == [{"scope": "all", "port": 8000}, {"scope": "all", "port": 8000},
                   {"scope": "loopback", "port": 11434}, {"scope": "other", "port": 9000}]
    assert "203.0.113" not in json.dumps(got)
    assert ps.listening_scopes(NETSTAT, 99) == []


@pytest.mark.parametrize("host, base", [("127.0.0.1:11434", "http://127.0.0.1:11434"),
                                        ("http://localhost:8000/", "http://localhost:8000")])
def test_base_url_from_the_host_setting(ps, host, base):
    assert ps.base_from_host(host) == base


class FakeOllama:
    """An Ollama on a thread.  `bad_every`: every n-th reply to a request with `format` is not JSON."""

    def __init__(self, bad_every: int = 0):
        self.bodies: list[dict] = []
        self.bad_every = bad_every
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._send(200, {"models": []})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append(body)
                if body["model"] == "missing":
                    return self._send(500, {"error": "model not found"})
                n = sum(1 for b in outer.bodies if "format" in b)
                if "format" not in body:
                    content = "Sure, here is a rule."
                elif outer.bad_every and n % outer.bad_every == 0:
                    content = "{not json"
                else:
                    content = json.dumps({"name": "n", "type": "no_helmet", "message": "m"})
                self._send(200, {"message": {"role": "assistant", "content": content}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ollama():
    srv = FakeOllama()
    yield srv
    srv.close()


def test_chat_sends_the_schema_as_format_and_reads_the_reply(ps, ollama):
    fmt = {"type": "object"}
    out = ps.chat(ollama.url, "m", [{"role": "user", "content": "hi"}], fmt, 5)
    assert json.loads(out)["type"] == "no_helmet"
    body = ollama.bodies[0]
    assert body["format"] == fmt and body["stream"] is False and body["options"]["temperature"] == 0.0
    ps.chat(ollama.url, "m", [{"role": "user", "content": "hi"}], None, 5)
    assert "format" not in ollama.bodies[1]


def test_chat_error_status_is_an_error_with_the_reason(ps, ollama):
    with pytest.raises(RuntimeError, match="HTTP 500.*model not found"):
        ps.chat(ollama.url, "missing", [], None, 5)


def test_the_drafter_sends_the_parsers_own_prompt_and_schema(ps, ollama):
    from sayguard.rules.parser import llm_schema

    cameras, zones = ps.site_config()
    draft = ps.http_drafter(ollama.url, "m", cameras, zones, llm_schema(), 5)
    draft("B區超過3個人就提醒我")
    body = ollama.bodies[0]
    assert body["format"] == llm_schema() and body["messages"][-1] == {"role": "user", "content": "B區超過3個人就提醒我"}
    assert body["messages"][0]["role"] == "system"


# ---------------------------------------------------------------------------- the chip, on a stand-in

class Events(list):
    pass


def install_fake_hailo(monkeypatch, *, llm_error: Exception | None = None, detector_error: Exception | None = None):
    """A stand-in for hailo_platform with the calls the script makes.  Returns the event log."""
    ev = Events()

    class Buf:
        shape = (3, 3)

        def set_format_type(self, t):
            pass

        def set_buffer(self, b):
            pass

    class Bindings:
        def input(self):
            return Buf()

        def output(self):
            return Buf()

    class Configured:
        def create_bindings(self):
            return Bindings()

        def run(self, bindings, timeout_ms):
            time.sleep(0.001)

        def run_async(self, bindings, callback):
            class Job:
                def wait(self, timeout_ms):
                    callback(types.SimpleNamespace(exception=None))
            return Job()

    class Model:
        def set_batch_size(self, n):
            ev.append(("batch", n))

        def output(self):
            return Buf()

        def input(self):
            b = Buf()
            b.shape = (8, 8, 3)
            return b

        def configure(self):
            if detector_error:
                raise detector_error
            ev.append("detector configured")
            return Configured()

    class VDevice:
        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None, group_id=None)

        def __init__(self, params=None):
            ev.append(("vdevice", params.scheduling_algorithm, params.group_id))

        def create_infer_model(self, hef):
            return Model()

        def release(self):
            ev.append("vdevice released")

    hp = types.ModuleType("hailo_platform")
    hp.VDevice = VDevice
    hp.HailoSchedulingAlgorithm = types.SimpleNamespace(ROUND_ROBIN="round_robin")
    hp.FormatType = types.SimpleNamespace(FLOAT32="f32")
    genai = types.ModuleType("hailo_platform.genai")

    class LLM:
        def __init__(self, vdevice, path):
            if llm_error:
                raise llm_error
            ev.append("llm loaded")

        def clear_context(self):
            ev.append("clear")

        def generate_all(self, prompt, temperature=None, max_generated_tokens=None):
            assert isinstance(prompt, list) and temperature in (0.1, 0.0)
            ev.append(("generate", prompt))
            return json.dumps({"name": "n", "type": "no_helmet", "message": "m"})

        def release(self):
            ev.append("llm released")

    class Speech2Text:
        def __init__(self, vdevice, path):
            ev.append("speech loaded")

        def generate_all_text(self, audio, task=None, language=None):
            assert len(audio) == 16000 * 5
            return ""

        def release(self):
            ev.append("speech released")

    genai.LLM, genai.Speech2Text = LLM, Speech2Text
    genai.Speech2TextTask = types.SimpleNamespace(TRANSCRIBE="t")
    hp.genai = genai
    monkeypatch.setitem(sys.modules, "hailo_platform", hp)
    monkeypatch.setitem(sys.modules, "hailo_platform.genai", genai)
    return ev


def fast(out: Path, *extra: str) -> list[str]:
    return ["--sentences", "4", "--alone-n", "1", "--baseline-s", "0.05", "--after-s", "0.05", "--out", str(out), *extra]


@pytest.fixture
def files(tmp_path):
    for n in ("det.hef", "llm.hef", "speech.hef"):
        (tmp_path / n).write_bytes(b"x")
    return tmp_path


def run_main(ps, argv):
    return ps.main(argv)


def test_inproc_loads_both_on_one_vdevice_and_releases_them_in_reverse(ps, files, monkeypatch):
    ev = install_fake_hailo(monkeypatch)
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "inproc", "--hef", str(files / "det.hef"), "--llm-hef", str(files / "llm.hef"),
                       "--whisper-hef", str(files / "speech.hef"), "--group-id", "g", *fast(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 0 and rep["ok"] is True
    assert ev[0] == ("vdevice", "round_robin", "g")                      # the detector's scheduler, the group id
    names = [e for e in ev if isinstance(e, str)]
    assert names.index("detector configured") < names.index("llm loaded") < names.index("speech loaded")
    assert names[-3:] == ["speech released", "llm released", "vdevice released"]
    assert rep["phases"]["together"]["format"]["valid_json"] == 4 and rep["phases"]["speech"]["error"] is None
    assert rep["phases"]["detector_alone"]["fps"] > 0 and rep["steps"][0]["step"] == "open the VDevice"
    assert not [t for t in threading.enumerate() if t.name == "detector-loop"]


def test_inproc_llm_first_changes_the_order_and_nothing_else(ps, files, monkeypatch):
    ev = install_fake_hailo(monkeypatch)
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "inproc", "--hef", str(files / "det.hef"), "--llm-hef", str(files / "llm.hef"),
                       "--order", "llm-first", "--scheduler", "none", *fast(out)])
    names = [e for e in ev if isinstance(e, str)]
    assert rc == 0 and ev[0] == ("vdevice", None, None)
    assert names.index("llm loaded") < names.index("detector configured")


def test_inproc_a_model_that_will_not_load_is_the_result_and_everything_is_released(ps, files, monkeypatch):
    ev = install_fake_hailo(monkeypatch, llm_error=RuntimeError("libhailort failed with error: 4 (HAILO_OUT_OF_HOST_MEMORY)"))
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "inproc", "--hef", str(files / "det.hef"), "--llm-hef", str(files / "llm.hef"), *fast(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    failed = [s for s in rep["steps"] if not s["ok"]]
    assert rc == 1 and rep["ok"] is False and rep["phases"] == {}
    assert [s["step"] for s in failed] == ["load the language model"] and "HAILO_OUT_OF_HOST_MEMORY" in failed[0]["error"]
    assert ev[-1] == "vdevice released"
    assert not [t for t in threading.enumerate() if t.name == "detector-loop"]


def test_inproc_a_detector_that_will_not_configure_still_times_the_model(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch, detector_error=RuntimeError("HAILO_OUT_OF_PHYSICAL_DEVICES"))
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "inproc", "--hef", str(files / "det.hef"), "--llm-hef", str(files / "llm.hef"), *fast(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 1 and rep["phases"]["together"]["detector_fps"] is None and "detector_alone" not in rep["phases"]


def test_cpu_mode_counts_the_replies_that_are_json(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    srv = FakeOllama(bad_every=4)
    try:
        out = files / "r.json"
        rc = run_main(ps, ["--mode", "cpu", "--hef", str(files / "det.hef"), "--model", "m", "--url", srv.url,
                           "--also-without-format", *fast(out)])
    finally:
        srv.close()
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 0
    assert rep["phases"]["together"]["format"] == {"sentences": 4, "valid_json": 3, "required_ok": 3, "type_known": 3}
    assert rep["phases"]["without_format"]["format"]["valid_json"] == 0
    assert len([b for b in srv.bodies if "format" in b]) == 1 + 4       # one alone, four together
    assert len([b for b in srv.bodies if "format" not in b]) == 1 + 4   # the first chat, the control run
    assert rep["phases"]["model_alone"]["latency_s"]["n"] == 1 and "server" in rep and rep["server"]["spawned"] is False


def test_cpu_mode_without_a_running_server_says_so(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "cpu", "--hef", str(files / "det.hef"), "--model", "m",
                       "--url", f"http://127.0.0.1:{free_port()}", "--server-wait-s", "0.5", *fast(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 1 and rep["server"]["state"] in ("timeout",) and rep["phases"] == {}


def test_ollama_mode_starts_the_server_as_a_child_and_stops_it(ps, files, child, monkeypatch):
    install_fake_hailo(monkeypatch)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    port = free_port()
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "ollama", "--hef", str(files / "det.hef"), "--model", "m", "--ollama-cmd", child,
                       "--ollama-host", f"127.0.0.1:{port}", "--group-id", "shared", "--server-wait-s", "30", *fast(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 0 and rep["server"]["spawned"] is True and rep["server"]["state"] == "up"
    assert rep["server"]["where"]["requested_address_answers"] is True and "listening" in rep["server"]["where"]
    assert rep["phases"]["together"]["format"]["valid_json"] == 4
    assert not ps.server_up(f"http://127.0.0.1:{port}")                  # the child is gone
    assert [s["step"] for s in rep["steps"]] == ["open the VDevice", "load the detector", "start or reach the server",
                                                 "first chat (the model has to load)"]


def test_ollama_mode_that_cannot_start_the_server_keeps_the_log_and_stops_the_detector(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    out = files / "r.json"
    rc = run_main(ps, ["--mode", "ollama", "--hef", str(files / "det.hef"), "--model", "m", "--order", "llm-first",
                       "--ollama-cmd", f'"{sys.executable}" -c "print(\'HAILO_DEVICE_IN_USE\'); raise SystemExit(5)"',
                       *fast(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 1 and rep["server"]["state"] == "exited" and rep["server"]["returncode"] == 5
    assert "HAILO_DEVICE_IN_USE" in rep["server"]["log_tail"] and rep["phases"] == {}
    assert [s["step"] for s in rep["steps"]][:3] == ["open the VDevice", "start or reach the server", "load the detector"]
    assert not [t for t in threading.enumerate() if t.name == "detector-loop"]


def test_the_report_goes_to_the_work_folder_not_into_the_repo(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    srv = FakeOllama()
    monkeypatch.setattr(ps, "WORK", files / "work")
    try:
        rc = ps.main(["--mode", "cpu", "--hef", str(files / "det.hef"), "--model", "m", "--url", srv.url,
                      "--sentences", "2", "--alone-n", "0", "--baseline-s", "0.02", "--after-s", "0.02"])
    finally:
        srv.close()
    saved = list((files / "work" / "results").glob("probe_share_cpu_*.json"))
    assert rc == 0 and len(saved) == 1 and json.loads(saved[0].read_text(encoding="utf-8"))["ok"] is True
    assert not list(ROOT.glob("**/probe_share_cpu_*.json"))


# ---------------------------------------------------------------------------- review round 1: gaps found by mutation

def _vdevice_whose_job_reports(exception):
    """A VDevice stand-in whose run_async job tells its callback `exception` (None = it went well)."""
    class Buf:
        shape = (3, 3)

        def set_format_type(self, t):
            pass

        def set_buffer(self, b):
            pass

    class Bindings:
        def input(self):
            return Buf()

        def output(self):
            return Buf()

    class Configured:
        def create_bindings(self):
            return Bindings()

        def run_async(self, bindings, callback):
            class Job:
                def wait(self, timeout_ms):
                    callback(types.SimpleNamespace(exception=exception))
            return Job()

    class Model:
        def set_batch_size(self, n):
            pass

        def output(self):
            return Buf()

        def input(self):
            b = Buf()
            b.shape = (8, 8, 3)
            return b

        def configure(self):
            return Configured()

    class VDevice:
        def create_infer_model(self, hef):
            return Model()

    return VDevice()


def test_a_failed_job_reported_in_the_callback_is_raised_not_counted_as_a_frame(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    run_batch, close = ps.open_detector(_vdevice_whose_job_reports(RuntimeError("HAILO_USB_FAILURE")), "x.hef", 2)
    with pytest.raises(RuntimeError, match="HAILO_USB_FAILURE"):
        run_batch()
    close()


def test_a_job_that_reports_nothing_wrong_is_a_frame(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    run_batch, close = ps.open_detector(_vdevice_whose_job_reports(None), "x.hef", 2)
    run_batch()
    close()


def test_the_drafter_clears_the_context_before_every_sentence(ps):
    calls = []

    class LLM:
        def clear_context(self):
            calls.append("clear")

        def generate_all(self, prompt, temperature=None, max_generated_tokens=None):
            calls.append("generate")
            return "{}"

    cameras, zones = ps.site_config()
    draft = ps.genai_drafter(LLM(), cameras, zones)
    draft("B區超過3個人就提醒我")
    draft("沒戴安全帽就提醒我")
    assert calls == ["clear", "generate", "clear", "generate"]


def test_the_report_keeps_the_first_replies_as_they_came(ps):
    """Why a reply is not JSON (fenced, prose, cut off) can only be seen in the reply itself."""
    fenced = "```json {} ```"
    replies = iter([fenced, "Sure, here is the rule", None, "x" * 5000, "later"])
    rep = ps.run_phases(None, lambda s: next(replies), ["a"] * 5, lambda t: ps.judge_reply(t, [], set()), baseline_s=0,
                        after_s=0, alone_n=0)
    samples = rep["together"]["reply_samples"]
    assert ps.REPLY_SAMPLES == 3 and len(samples) == 3
    assert samples[:2] == [fenced, "Sure, here is the rule"] and samples[2] is None   # a failed draft stays visible
    assert rep["together"]["format"]["valid_json"] == 0


def test_the_schema_note_goes_into_the_last_message_only(ps):
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    out = ps.with_schema_note(msgs, {"required": ["a"]})
    assert out[0] == msgs[0] and out[1]["content"].startswith("u")
    assert "valid JSON matching this schema" in out[1]["content"] and '"required"' in out[1]["content"]
    assert msgs[1]["content"] == "u"                                  # the caller's messages are not changed
    assert ps.with_schema_note(msgs, None) is msgs


def test_the_json_style_sends_the_word_json_and_the_schema_in_the_prompt(ps, monkeypatch):
    seen = []
    monkeypatch.setattr(ps, "chat", lambda base, model, messages, fmt, timeout, max_tokens=0: seen.append((fmt, messages)) or "{}")
    cams, zones = ps.site_config()
    ps.http_drafter("http://x", "m", cams, zones, "json", 1, {"required": ["x"]})("a sentence")
    assert seen[0][0] == "json" and '"required"' in seen[0][1][-1]["content"]
    ps.http_drafter("http://x", "m", cams, zones, {"required": ["x"]}, 1)("a sentence")
    assert seen[1][0] == {"required": ["x"]} and '"required"' not in seen[1][1][-1]["content"]


def test_the_format_style_defaults_to_the_schema_as_format(ps):
    assert ps.build_parser().parse_args(["--mode", "cpu"]).format_style == "schema"
    assert ps.build_parser().parse_args(["--mode", "cpu", "--format-style", "json"]).format_style == "json"


def test_where_it_listens_survives_netstat_output_that_did_not_decode(ps, monkeypatch):
    """On a machine whose code page cannot decode every byte of netstat, subprocess.run hands back stdout None; the
    run used to stop on it with AttributeError before any measurement."""
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return type("R", (), {"stdout": None})()
    monkeypatch.setattr(ps.os, "name", "nt")
    monkeypatch.setattr(ps.subprocess, "run", fake_run)
    assert ps.where_it_listens(4321) == []
    assert seen.get("errors") == "replace"


def test_an_end_of_turn_marker_is_what_makes_a_genai_reply_not_json(ps):
    reply = '{"type": "no_helmet"}<|im_end|>'
    judge = lambda t: ps.judge_reply(t, [], {"no_helmet"})
    rep = ps.run_phases(None, lambda s: reply, ["a", "b"], judge, baseline_s=0, after_s=0, alone_n=0)
    assert rep["together"]["format"]["valid_json"] == 0                       # as the rule parser would see it
    assert rep["together"]["format_without_end_marker"]["valid_json"] == 2    # the marker alone was the problem
    assert ps.strip_end_of_turn('{"a": 1}<|endoftext|>' + chr(10)) == '{"a": 1}'
    assert ps.strip_end_of_turn("no marker <|im_end|> inside") == "no marker <|im_end|> inside"
    assert ps.strip_end_of_turn(None) is None
    assert ps.strip_end_of_turn("{}<|im_end|><|endoftext|>") == "{}" == ps.strip_end_of_turn("{}<|endoftext|><|im_end|>")
    assert ps.strip_end_of_turn("{}<|im_end|><|im_end|>") == "{}"


NOTE = "valid JSON matching this schema"


def test_cpu_mode_sends_the_schema_as_format_by_default_and_the_word_json_with_the_json_style(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    seen = {}
    for style in ("schema", "json"):
        srv = FakeOllama()
        try:
            out = files / f"{style}.json"
            rc = run_main(ps, ["--mode", "cpu", "--hef", str(files / "det.hef"), "--model", "m", "--url", srv.url,
                               "--format-style", style, *fast(out)])
        finally:
            srv.close()
        assert rc == 0 and json.loads(out.read_text(encoding="utf-8"))["format_style"] == style
        seen[style] = [b for b in srv.bodies if "format" in b]
        assert len(seen[style]) == 1 + 4                                  # one alone, four together
    assert all(isinstance(b["format"], dict) and NOTE not in b["messages"][-1]["content"] for b in seen["schema"])
    assert all(b["format"] == "json" and NOTE in b["messages"][-1]["content"] for b in seen["json"])
    assert '"required"' in seen["json"][0]["messages"][-1]["content"]      # the schema itself is in the prompt


def test_inproc_asks_for_the_schema_in_the_last_message_only_with_the_json_style(ps, files, monkeypatch):
    prompts = {}
    for style in ("schema", "json"):
        ev = install_fake_hailo(monkeypatch)
        out = files / f"{style}.json"
        rc = run_main(ps, ["--mode", "inproc", "--hef", str(files / "det.hef"), "--llm-hef", str(files / "llm.hef"),
                           "--format-style", style, *fast(out)])
        assert rc == 0 and json.loads(out.read_text(encoding="utf-8"))["format_style"] == style
        prompts[style] = [e[1] for e in ev if isinstance(e, tuple) and e[0] == "generate"]
        assert len(prompts[style]) == 1 + 4                               # one with the detector held still, four together
    assert not any(NOTE in p[-1]["content"] for p in prompts["schema"])
    assert all(NOTE in p[-1]["content"] and NOTE not in p[0]["content"] for p in prompts["json"])


def test_the_marker_tally_and_the_samples_reach_the_saved_report(ps, files, monkeypatch):
    install_fake_hailo(monkeypatch)
    out = files / "r.json"
    srv = FakeOllama()
    try:
        run_main(ps, ["--mode", "cpu", "--hef", str(files / "det.hef"), "--model", "m", "--url", srv.url, *fast(out)])
    finally:
        srv.close()
    t = json.loads(out.read_text(encoding="utf-8"))["phases"]["together"]
    assert len(t["reply_samples"]) == 3 and t["format_without_end_marker"]["sentences"] == 4

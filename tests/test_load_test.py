"""scripts/load_test.py (A13, #29): the derived config, the summary numbers, the spoken-rule calls and the
recommendation.  The run itself needs the chip, mediamtx and FFmpeg; it is checked on the chip, not here."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import load_test as lt  # noqa: E402


def test_parse_set_types_values_and_refuses_a_missing_equals():
    assert lt.parse_set(["streams.fps=5", "verifier.enabled=false", "verifier.probe=@work/models/p.npz"]) == [
        (["streams", "fps"], 5), (["verifier", "enabled"], False), (["verifier", "probe"], "@work/models/p.npz")]
    with pytest.raises(ValueError):
        lt.parse_set(["streams.fps"])


def test_derive_config_from_the_demo_config(tmp_path):
    base = yaml.safe_load((ROOT / "configs" / "demo_helmet.yaml").read_text(encoding="utf-8"))
    urls = [f"rtsp://127.0.0.1:1/ch{k}" for k in range(1, 8)]
    cfg = lt.derive_config(base, urls, tmp_path, lt.parse_set(["streams.fps=5", "llm.timeout_s=90", "new.key=1"]))
    assert "local_file" not in cfg                         # saves no settings: no PIN, no local.yaml touched
    assert [c["source"] for c in cfg["cameras"]] == urls
    assert len({c["id"] for c in cfg["cameras"]}) == 7
    assert all(c["zone"] != "office" and c["zone"] in cfg["zones"] for c in cfg["cameras"])
    assert {cfg["rules_file"], cfg["events_db"], cfg["snapshots_dir"]} == {
        str(tmp_path / "rules.json"), str(tmp_path / "events.db"), str(tmp_path / "snapshots")}
    assert cfg["streams"]["fps"] == 5 and cfg["llm"]["timeout_s"] == 90 and cfg["new"] == {"key": 1}
    assert cfg["detector"]["backend"] == "hailo" and cfg["verifier"]["backend"] == "clip_hailo"
    assert base["local_file"] and base["streams"]["fps"] == 10 and len(base["cameras"]) == 4   # base untouched
    # the default hard-hat rule runs on every camera: it only leaves out office
    assert base["default_rules"][0]["zones_exclude"] == ["office"]


def _sample(t, fps, frames_per_s=None, batch=2.0, ms=50.0, cpu=200.0, sys_cpu=40.0, gen=False, online=True,
            wait=0.05):
    return {"t": t, "state_s": wait, "fps": fps, "online": {c: online for c in fps},
            "frames_per_s": frames_per_s or sum(fps.values()), "det_batch_ms": ms, "batch_size": batch,
            "cpu_serve": cpu, "cpu_sys": sys_cpu, "cpu_sender": 8.0, "detector_code": "ok", "chip_code": "ok",
            "generating": gen}


def test_summarise_keeps_the_rule_time_apart_and_measures_each_part():
    samples = [_sample(5, {"cam01": 1.0, "cam02": 1.0})]                       # warm-up: left out
    samples += [_sample(t, {"cam01": 10.0, "cam02": 9.5}) for t in range(10, 20)]
    # while a rule is heard and drafted: slower, one sample with the cameras offline and a long wait
    samples += [_sample(t, {"cam01": 6.0, "cam02": 4.0}, gen=True, cpu=900.0) for t in range(20, 24)]
    samples += [_sample(24, {"cam01": 0.0, "cam02": 0.0}, online=False, wait=12.5)]
    samples += [_sample(t, {"cam01": 10.0, "cam02": 9.5}) for t in range(25, 30)]
    alerts = {"a": {"ts": 12.0, "seen": 12.5, "verified": True, "verified_seen": 13.0},
              "b": {"ts": 21.0, "seen": 22.0, "verified": False, "verified_seen": 24.0},
              "c": {"ts": 23.0, "seen": 23.25, "verified": None, "verified_seen": None},
              "w": {"ts": 6.0, "seen": 6.1, "verified": True, "verified_seen": 6.2}}   # warm-up alert
    rules = [{"t_start": 20.0, "t_end": 24.5}, {"t_start": None, "t_end": 1.0}]   # a broken record is skipped
    r = lt.summarise(2, 10.0, samples, alerts, rules, (10.0, 30.0), cores=4)
    assert (r["samples"], r["samples_while_rule"]) == (20, 5)
    assert r["fps_per_camera"] == {"cam01": 10.0, "cam02": 9.5}          # steady time only
    assert r["fps_min_camera"] == 9.5 and r["keeps_up"] is True and r["online_share"] == 1.0
    assert r["fps_mean_while_rule"] == 4.0 and r["fps_min_while_rule"] == 0.0
    assert r["online_share_while_rule"] == 0.8
    assert r["longest_state_wait_s"] == 12.5 and r["longest_state_wait_while_rule_s"] == 12.5
    assert r["alerts"] == 3 and r["alert_latency_s"] == {"median": 0.5, "p95": 1.0, "max": 1.0}
    assert (r["checked"], r["confirmed"], r["false_alarms"]) == (2, 1, 1)
    assert r["check_latency_s"]["median"] == 1.0 and r["check_latency_s"]["max"] == 3.0
    assert r["cpu_sayguard_pct"] == 50.0 and r["cpu_sayguard_pct_of_one_core"] == 200.0 and r["cpu_sayguard_pct_max"] == 225.0
    assert r["cpu_machine_pct"] == 40.0 and r["cpu_sender_pct"] == 2.0
    # batches per second = frames_per_s / batch_size; x 50 ms per batch: 19.5 / 2 x 0.05 = 48.75 %
    assert r["chip_detector_pct_est"] == 48.75
    assert r["generating_samples"] == 4 and r["detector_codes"] == ["ok"] and r["rules"] is rules


def test_summarise_leaves_out_the_recovery_after_a_rule_and_state_reads_that_failed():
    samples = [_sample(t, {"cam01": 10.0}) for t in range(0, 10)]
    samples += [_sample(t, {"cam01": 2.0}) for t in (10, 11)]                       # while the rule
    # the running average climbs back after the pause: not the camera's steady rate
    samples += [_sample(12 + k, {"cam01": v}) for k, v in enumerate([4.0, 7.0, 8.5])]
    samples += [_sample(t, {"cam01": 10.0}) for t in range(15, 20)]
    samples.insert(-2, {"t": 17.5, "fps": {}, "online": {}, "cpu_serve": 200.0, "cpu_sys": 40.0,
                        "cpu_sender": 8.0, "error": "ReadTimeout: timed out"})       # says nothing about the cameras
    r = lt.summarise(1, 10.0, samples, {}, [{"t_start": 9.5, "t_end": 11.5}], (0.0, 20.0), cores=4)
    assert lt.RECOVER_S >= 3.0 and r["samples_while_rule"] == 2
    assert r["fps_per_camera"] == {"cam01": 10.0} and r["keeps_up"] is True
    assert r["online_share"] == 1.0 and r["online_share_while_rule"] == 1.0


def test_summarise_says_when_one_camera_falls_behind():
    samples = [_sample(t, {"cam01": 10.0, "cam02": 8.0}) for t in range(0, 10)]
    r = lt.summarise(2, 10.0, samples, {}, [], (0.0, 10.0), cores=4)
    assert r["fps_min_camera"] == 8.0 and r["keeps_up"] is False and r["fps_mean_while_rule"] is None


def test_summarise_with_no_samples_or_alerts_says_so():
    r = lt.summarise(4, 10.0, [], {}, [], (0.0, 10.0), cores=8)
    assert r["fps_mean"] is None and r["keeps_up"] is False and r["alerts"] == 0
    assert r["alert_latency_s"] == {"median": None, "p95": None, "max": None}


def test_recommend_takes_the_most_cameras_that_kept_up_without_a_fault():
    ok = {"keeps_up": True, "detector_codes": ["ok"], "chip_codes": ["ok"]}
    results = [{"cameras": 4, **ok}, {"cameras": 8, **ok},
               {"cameras": 12, **ok, "chip_codes": ["ok", "fault"]},
               {"cameras": 16, "keeps_up": False, "detector_codes": ["ok"], "chip_codes": ["ok"]},
               {"cameras": 20, "error": "serve ended"}]
    assert lt.recommend(results) == 8
    assert lt.recommend([{"cameras": 4, "keeps_up": True, "detector_codes": ["ok", "busy"], "chip_codes": []}]) is None


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        return self._body


class _Client:
    """Records the calls of speak_rule and answers like the server."""

    def __init__(self, heard="", parse_ok=True):
        self.calls, self.heard, self.parse_ok = [], heard, parse_ok

    def post(self, path, **kw):
        self.calls.append((path, kw))
        if path == "/api/asr":
            return _Resp(200, {"text": self.heard, "ms": 900, "device": "hailo"})
        if path == "/api/rules/parse":
            return _Resp(200, {"ok": self.parse_ok, "parser": "llm+check", "ms": 1200, "problems": [],
                               "rule": {"name": "r", "type": "no_helmet"} if self.parse_ok else None})
        if path == "/api/rules":
            return _Resp(200, kw["json"]["rule"])
        raise AssertionError(path)


def test_speak_rule_sends_what_it_heard_and_adds_the_rule(tmp_path):
    wav = tmp_path / "rule.wav"
    wav.write_bytes(b"RIFF....WAVE")
    c = _Client(heard=" Warn me if more than 3 people are at the entrance ")
    out = lt.speak_rule(c, wav, "fallback", "en")
    assert [p for p, _ in c.calls] == ["/api/asr", "/api/rules/parse", "/api/rules"]
    assert c.calls[0][1]["data"] == {"lang": "en"} and c.calls[0][1]["files"]["audio"][1] == wav.read_bytes()
    assert c.calls[1][1]["json"] == {"text": "Warn me if more than 3 people are at the entrance"}
    assert out["text_source"] == "speech" and out["parse"]["parser"] == "llm+check" and out["added"]["status"] == 200
    assert out["t_start"] <= out["t_end"]


def test_speak_rule_falls_back_to_the_text_and_never_adds_a_rule_that_did_not_parse(tmp_path):
    wav = tmp_path / "rule.wav"
    wav.write_bytes(b"x")
    c = _Client(heard="   ", parse_ok=False)
    out = lt.speak_rule(c, wav, "Alert me if anyone in Zone A is without a hard hat", None)
    assert c.calls[0][1]["data"] == {}
    assert c.calls[1][1]["json"]["text"] == "Alert me if anyone in Zone A is without a hard hat"
    assert out["text_source"] == "rule-text" and "added" not in out
    out = lt.speak_rule(_Client(), None, "just text", None)       # no recording: only the language model
    assert "asr" not in out and out["added"]["status"] == 200


class _StateClient:
    def __init__(self, *states):
        self.states, self.n = list(states), 0

    def get(self, path, **kw):
        assert path == "/api/state"
        s = self.states[min(self.n, len(self.states) - 1)]
        self.n += 1
        return _Resp(200, s)


class _Proc:
    returncode = None

    def poll(self):
        return None


def test_wait_ready_returns_once_every_camera_has_frames_and_stops_at_a_detector_that_cannot_run(monkeypatch):
    monkeypatch.setattr(lt.time, "sleep", lambda s: None)
    connecting = {"cameras": {"cam01": {"online": False, "fps": 0.0}, "cam02": {"online": True, "fps": 3.0}},
                  "detector_state": {"code": "loading"}}
    ready = {"cameras": {"cam01": {"online": True, "fps": 2.0}, "cam02": {"online": True, "fps": 3.0}},
             "detector_state": {"code": "ok"}}
    assert lt.wait_ready(_StateClient(connecting, ready), _Proc(), 2, timeout=30) is ready
    broken = {"cameras": {"cam01": {"online": True, "fps": 0.0}}, "detector_state": {"code": "no_runtime",
                                                                                  "error": "no hailo_platform"}}
    with pytest.raises(RuntimeError, match="no_runtime"):
        lt.wait_ready(_StateClient(broken), _Proc(), 1, timeout=30)


def test_the_rtp_port_is_even_with_its_rtcp_port_free():
    import socket
    for _ in range(5):
        p = lt.free_rtp_port()
        assert p % 2 == 0
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as a, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as b:
            a.bind(("127.0.0.1", p))
            b.bind(("127.0.0.1", p + 1))


def test_the_cpu_meter_counts_the_cpu_time_of_the_whole_tree():
    import subprocess
    busy = "import time\nt=time.time()\nwhile time.time()-t<8: pass\n"
    parent = subprocess.Popen([sys.executable, "-c",
                               f"import subprocess,sys; subprocess.run([sys.executable,'-c',{busy!r}])"])
    try:
        m = lt.CpuMeter(parent.pid)
        lt.time.sleep(3.0)               # a venv's python.exe starts the real one as its child: give both time
        m.sample()                       # the child is seen from here on
        lt.time.sleep(1.5)
        # one busy grandchild: up to 100 % of one core (a busy loop got 44 % on the shared PC, Windows throttles
        # background processes); the old meter read about 0 here because it never counted the children
        assert m.sample() > 20
    finally:
        parent.kill()
        parent.wait(10)


def test_bad_arguments_stop_before_anything_starts(tmp_path):
    for argv in (["--cams", "x"], ["--cams", "0"], ["--set", "nokey"], ["--speech", str(tmp_path / "none.wav")]):
        with pytest.raises(SystemExit):
            lt.main(argv + ["--out", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


def test_serve_is_started_with_the_arguments_it_was_given():
    import subprocess
    r = subprocess.run([sys.executable, "-c", lt.SERVE, "--help"], cwd=ROOT, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0 and "--config" in r.stdout and "--port" in r.stdout


@pytest.mark.skipif(not lt.WIN, reason="Ctrl+Break is Windows only")
def test_ctrl_break_ends_serve_the_normal_way_so_the_chip_is_released_at_exit(tmp_path):
    """uvicorn raises Ctrl+Break again after its shutdown; with Windows's default handler that ends the process
    at once, past the atexit handlers that release the chip (exit code 3).  The same uvicorn, started like
    SERVE, has to end with 0 and run atexit."""
    import socket
    port = lt.free_port()
    done = tmp_path / "atexit_ran"
    stub = f"""\
import atexit, pathlib, uvicorn
def main():
    atexit.register(lambda: pathlib.Path({str(done)!r}).write_text('yes'))
    async def app(scope, receive, send):
        while scope['type'] == 'lifespan':
            m = await receive()
            await send({{'type': m['type'] + '.complete'}})
            if m['type'] == 'lifespan.shutdown':
                return
    uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port={port}, log_level='warning')).run()
"""
    code = lt.SERVE.replace("from sayguard.__main__ import main\n", stub)
    assert code != lt.SERVE
    p = lt.popen([sys.executable, "-c", code], tmp_path / "serve.log")
    try:
        deadline = lt.time.time() + 30
        while lt.time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                lt.time.sleep(0.2)
        else:
            pytest.fail("the server did not start")
        assert lt.stop(p) == 0
    finally:
        if p.poll() is None:
            p.kill()
    assert done.read_text() == "yes"

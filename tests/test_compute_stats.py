"""GET /api/compute and sayguard/compute_stats.py: the share of time the chip had SayGuard work (from ChipSession's
edges), SayGuard's own CPU by kind of thread, and the endpoint's access rules (a read: local yes, LAN needs a
session, like /api/state)."""
from __future__ import annotations

import sys
import types

import pytest

from sayguard import compute_stats
from sayguard.compute_stats import BusyClock, ProcessStats, classify

from tests.test_auth import LAN_PEER, app, browser, env, owner  # noqa: F401  (fixtures and helpers of the auth suite)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_share_is_the_union_of_the_users_busy_time_within_the_window():
    c = Clock()
    b = BusyClock(clock=c)
    b.edge("detector", True)          # 100.0
    c.t = 100.25
    b.edge("llm", True)
    c.t = 100.5
    b.edge("detector", False)
    c.t = 100.75
    b.edge("llm", False)
    s = b.share(1.0, now=101.0)
    assert s["any"] == pytest.approx(0.75)
    assert s["by_user"] == {"detector": pytest.approx(0.5), "llm": pytest.approx(0.5)}
    # the window cuts the stretches: only 100.5 .. 100.75 (llm) lies in the last 0.5 s
    s = b.share(0.5, now=101.0)
    assert s["any"] == pytest.approx(0.5) and s["by_user"]["llm"] == pytest.approx(0.5)
    assert "detector" not in b.share(0.25, now=101.0)["by_user"]      # idle and outside the window: left out


def test_a_job_still_on_the_chip_counts_up_to_now_and_long_stretches_are_capped():
    c = Clock()
    b = BusyClock(clock=c)
    b.edge("asr", True)
    s = b.share(1.0, now=100.4)
    assert s["any"] == pytest.approx(0.4) and s["by_user"]["asr"] == pytest.approx(0.4)
    s = b.share(5.0, now=130.0)          # busy all the window long: 1.0, never more
    assert s["any"] == 1.0 and s["by_user"]["asr"] == 1.0


def test_old_stretches_are_dropped_and_a_late_end_without_start_is_ignored():
    c = Clock()
    b = BusyClock(clock=c)
    b.edge("detector", True)
    c.t = 100.1
    b.edge("detector", False)
    c.t = 100.1 + compute_stats.KEEP_S + 1
    b.edge("verifier", False)            # no start seen: nothing recorded, no error
    assert b.share(1.0)["any"] == 0.0
    assert not b._done["detector"]       # trimmed


def test_chip_session_reports_each_users_first_start_and_last_end(monkeypatch, tmp_path):
    mod = types.SimpleNamespace(
        VDevice=type("V", (), {"__init__": lambda self, params: None, "release": lambda self: None,
                               "create_params": staticmethod(lambda: types.SimpleNamespace(scheduling_algorithm=None))}),
        HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1),
        FormatType=types.SimpleNamespace(FLOAT32=1),
    )
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    edges = []
    monkeypatch.setattr(compute_stats.CHIP_BUSY, "edge", lambda user, busy: edges.append((user, busy)))
    chip_session._reset_session()
    try:
        session = chip_session.get_session()
        h = session.attach("detector", lambda vd: "model", lambda built: None)
        with h.use():
            with h.use():                # a second run of the same user inside the first: no new edge
                pass
            assert edges == [("detector", True)]
        assert edges == [("detector", True), ("detector", False)]
        assert h.run(lambda m: m) == "model"
        assert edges[-2:] == [("detector", True), ("detector", False)]
        h.close()
    finally:
        chip_session._reset_session()


def test_bookkeeping_that_fails_does_not_fail_the_run(monkeypatch, tmp_path):
    mod = types.SimpleNamespace(
        VDevice=type("V", (), {"__init__": lambda self, params: None, "release": lambda self: None,
                               "create_params": staticmethod(lambda: types.SimpleNamespace(scheduling_algorithm=None))}),
        HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1),
        FormatType=types.SimpleNamespace(FLOAT32=1),
    )
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)

    def broken(user, busy):
        raise RuntimeError("clock broken")

    monkeypatch.setattr(compute_stats.CHIP_BUSY, "edge", broken)
    chip_session._reset_session()
    try:
        h = chip_session.get_session().attach("verifier", lambda vd: "m", lambda built: None)
        assert h.run(lambda m: m + "!") == "m!"
        h.close()
    finally:
        chip_session._reset_session()


def test_thread_kinds_match_the_monitor_probe():
    assert classify("ucrtbase.dll", "av:h264:df0") == "decode"
    assert classify("msvcrt.dll", "") == "decode"
    assert classify("opencv_videoio_ffmpeg4110_64.dll", "") == "decode"
    assert classify("cv2.pyd", "") == "opencv"
    assert classify("libscipy_openblas64_-abc.dll", "") == "blas"
    assert classify("ucrtbase.dll", "") == "python"
    assert classify("python.exe", "") == "main"
    assert classify("", "") == "other"


def test_own_process_sample_needs_no_rights_and_splits_on_windows():
    p = ProcessStats()
    first = p.sample()
    assert first["cores"] is None and first["threads"] >= 1 and first["rss"] > 0
    x = 0
    for i in range(200000):       # a little CPU so the second sample has something to split
        x += i * i
    second = p.sample()
    assert second["cores"] is not None and second["cores"] >= 0
    if sys.platform == "win32":
        assert "split_error" not in second, second.get("split_error")
        assert set(second["groups"]) <= {"decode", "opencv", "blas", "python", "main", "other"}
        libs, chip = p.libs()
        assert isinstance(libs, list) and chip in (True, False)


def test_model_files_name_the_chip_models_without_their_folders(tmp_path, monkeypatch):
    hef = tmp_path / "models" / "helmet.hef"
    hef.parent.mkdir()
    hef.write_bytes(b"x" * (3 * 2**20))
    cfg = {"detector": {"backend": "hailo", "hef": str(hef)},
           "verifier": {"backend": "clip_hailo", "hef": str(tmp_path / "missing.hef")},
           "asr": {"backend": "cpu"},                                  # not on the chip: left out
           "llm": {"backend": "ollama", "hef": "x.hef"}}
    m = compute_stats.model_files(cfg)
    assert m == {"detector": {"name": "helmet.hef", "mb": 3.0}, "verifier": {"name": "missing.hef", "mb": None}}
    assert str(tmp_path) not in repr(m)
    assert compute_stats.model_files(None) == {}
    # SenseVoice names a folder: the encoder HEF in it is what goes to the chip
    sv = tmp_path / "sv"
    sv.mkdir()
    (sv / "SenseVoiceSmall_encoder.hef").write_bytes(b"x" * (2 * 2**20))
    m = compute_stats.model_files({"asr": {"backend": "hailo_sensevoice", "sensevoice_dir": str(sv)}})
    assert m == {"asr": {"name": "SenseVoiceSmall_encoder.hef", "mb": 2.0}}


def test_snapshot_never_raises(monkeypatch):
    monkeypatch.setattr(compute_stats.PROCESS, "sample", lambda: (_ for _ in ()).throw(OSError("denied")))
    s = compute_stats.snapshot(8000, ("127.0.0.1", 50000))
    assert s["process"] is None and "denied" in s["process_error"]
    assert set(s["chip_busy"]) == {"1s", "5s"} and "any" in s["chip_busy"]["1s"]


def test_api_compute_is_a_read_open_locally_and_closed_to_the_lan_without_a_session(app):  # noqa: F811
    here = browser(app)
    res = here.get("/api/compute")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["v"] == 1 and set(body["chip_busy"]) == {"1s", "5s"}
    assert body["process"]["threads"] >= 1
    assert body["chip_perf"] == {"state": "not_requested"}            # the chip is read only with ?chip=1
    asked = here.get("/api/compute?chip=1").json()["chip_perf"]
    assert asked["state"] in ("not_installed", "starting", "no_chip", "error")   # no DLL in the repo
    owner(app)
    assert browser(app, LAN_PEER).get("/api/compute").status_code == 401
    assert here.post("/api/compute").status_code in (401, 405)       # nothing to write here

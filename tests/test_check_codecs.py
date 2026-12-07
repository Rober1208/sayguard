"""scripts/check_codecs.py: the licence scan of OpenCV's bundled FFmpeg, decoding H.264 and
H.265 with the installed OpenCV, and the bookkeeping of the decode-load measurement.

The licence test reads the real opencv-python wheel: SayGuard may only ship an LGPL FFmpeg, so
a GPL build turning up there must fail the tests.  The decode test needs ffmpeg on PATH to make
its samples (CI installs it) and is skipped otherwise."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_codecs as cc  # noqa: E402
from sayguard import sources  # noqa: E402

BUILD_INFO = """
  Video I/O:
    FFMPEG:                      YES (prebuilt binaries)
      avcodec:                   YES (61.19.100)
    GStreamer:                   NO

  Parallel framework:            pthreads

  Other third-party libraries:
    Lapack:                      NO x264
"""


def test_video_io_section_stops_at_the_next_section():
    sec = cc.video_io_section(BUILD_INFO)
    assert "avcodec" in sec and "Lapack" not in sec and "Parallel" not in sec


def test_buildinfo_hits_count_gpl_encoders_but_not_lgpl():
    assert cc.buildinfo_gpl_hits(BUILD_INFO) == []
    gpl = BUILD_INFO.replace("GStreamer:                   NO", "x264: YES\n    licence: GPL")
    assert cc.buildinfo_gpl_hits(gpl) == ["x264", "GPL"]
    assert cc.buildinfo_gpl_hits(BUILD_INFO.replace("NO\n\n", "NO LGPL\n\n", 1)) == []


@pytest.mark.parametrize("data,verdict", [
    (b"..LGPL version 2.1 or later..hevc..", "LGPL"),
    (b"..LGPL version 2.1 or later..libx264..", "GPL"),
    (b"..--enable-gpl --enable-libx265..LGPL version 2.1 or later", "GPL"),
    (b"..GPL version 2 or later..", "GPL"),
    (b"..nonfree and unredistributable..", "GPL"),
    (b"..nothing useful..", "unknown"),
])
def test_licence_verdict_from_library_bytes(data, verdict):
    assert cc.license_verdict([cc.scan_library(data)]) == verdict


def test_no_library_means_unknown():
    assert cc.license_verdict([]) == "unknown"


def _opencv_wheel() -> str | None:
    import importlib.metadata as md
    for name in ("opencv-python", "opencv-python-headless", "opencv-contrib-python", "opencv-contrib-python-headless"):
        try:
            return f"{name} {md.version(name)}"
        except md.PackageNotFoundError:
            pass
    return None


def test_installed_opencv_bundles_an_lgpl_ffmpeg():
    if not cc.bundled_ffmpeg_libs():
        wheel = _opencv_wheel()
        if wheel:      # the wheel moved or renamed its FFmpeg library: the licence check went blind
            pytest.fail(f"{wheel} is installed but check_codecs finds no bundled FFmpeg library in it")
        pytest.skip("this OpenCV has no bundled FFmpeg library (not an opencv-python wheel)")
    rep = cc.license_report()
    assert rep["verdict"] == "LGPL", rep


def _tool(name):
    """Found the way the scripts find it (flag, variable, PATH, work dir tools/)."""
    try:
        return str(cc.fc.find_tool(name))
    except cc.fc.FakeCamError:
        return None


FFMPEG, MEDIAMTX = _tool("ffmpeg"), _tool("mediamtx")


def test_opencv_decodes_h264_and_h265(tmp_path):
    if not FFMPEG:
        pytest.skip("no ffmpeg found")
    res = cc.decode_check(Path(FFMPEG), tmp_path)
    for codec in ("h264", "h265"):
        if res[codec].startswith("skipped"):
            pytest.skip(res[codec])
        assert res[codec].startswith("OK"), res


def test_transport_note(monkeypatch):
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", raising=False)
    assert "TCP" in cc.transport_note()
    monkeypatch.setenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")
    assert "RTSP over TCP" in cc.transport_note()
    monkeypatch.setenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", "stimeout;5000000")
    assert cc.transport_note().startswith("WARNING")


def test_hwaccel_patch_adds_the_property_and_restores_sources():
    orig = sources._stream_open_args
    with cc.HwAccelPatch(cv2.VIDEO_ACCELERATION_ANY):
        _, params = sources._stream_open_args()
        assert params[-2:] == [cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_ANY]
    assert sources._stream_open_args is orig
    with cc.HwAccelPatch(None):
        assert sources._stream_open_args is orig


def test_summary_counts_drops_against_frames_sent():
    row = cc.summarize(2, 10.0, 4.0, 8, decoded=[150, 120], sent=[150, 150], outages=1)
    assert row["cpu_one_core_pct"] == 40.0 and row["cpu_all_cores_pct"] == 5.0
    assert row["dropped_pct"] == 10.0 and row["worst_stream_dropped_pct"] == 20.0
    assert row["fps_per_stream_mean"] == 13.5 and row["fps_per_stream_min"] == 12.0
    ahead = cc.summarize(1, 10.0, 0.0, 8, decoded=[160], sent=[150], outages=0)   # FFmpeg's count lags
    assert ahead["dropped_pct"] == 0.0 and ahead["worst_stream_dropped_pct"] == 0.0


def test_markdown_table_has_one_row_per_run():
    row = cc.summarize(4, 60.0, 30.0, 8, [900] * 4, [900] * 4, 0)
    row.update(system_cpu_pct=12.0, hwaccel_requested="none", hwaccel_in_use="none", transport="TCP")
    lines = cc.markdown_table([row, row], "h265", "640x360", 15).splitlines()
    assert len(lines) == 4 and lines[0].count("|") == lines[2].count("|") == 13
    assert lines[2].startswith("| H265 | 4 | 640x360@15 | 60 |")


class _Cams:
    control_port = 1

    def status(self):
        return {"channels": [{"readers": 0}]}


@pytest.mark.parametrize("rc,why", [
    (0xC0000005, "crashed (exit code 0xc0000005)"),       # Windows access violation
    (-11, "crashed (signal 11)"),                         # POSIX segfault
    (1, "failed (exit code 1)"),
])
def test_a_crashing_reader_process_becomes_a_row_not_the_end_of_the_run(monkeypatch, capsys, rc, why):
    """The hardware decoder crashed the process once, which lost every row measured before.
    What the reader printed (here the decoder's error) is shown by the parent."""
    seen = []

    def fake_run(cmd, timeout, **kw):
        seen.append(cmd)
        assert kw["stderr"] == subprocess.STDOUT
        kw["stdout"].write(b"[hevc] Failed to execute: 0x80070057\r\n"      # a file: see measure_isolated
                           b"[hevc] hardware accelerator failed to decode picture\r\n")
        return type("R", (), {"returncode": rc})()

    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    args = type("A", (), {"seconds": 1.0, "warmup": 0.0})()
    row = cc.measure_isolated(12, "any", _Cams(), args)
    assert row["streams"] == 12 and row["hwaccel_requested"] == "any" and why in row["hwaccel_in_use"]
    assert "--measure-one" in seen[0] and "12" in seen[0]
    out = capsys.readouterr()
    assert out.err == ("[hevc] Failed to execute: 0x80070057\n"
                       "[hevc] hardware accelerator failed to decode picture\n") and out.out == ""
    line = cc.markdown_table([row], "h265", "640x360", 15).splitlines()[-1]
    assert line.startswith("| H265 | 12 | 640x360@15 | - |") and why in line and line.count("|") == 13


def test_an_output_folder_that_cannot_be_made_is_a_clear_error(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))      # the blocker lies outside it
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    assert cc.main(["--grab", "--out", str(blocker / "shots"), "--url", "rtsp://127.0.0.1:1/x"]) == 2
    err = capsys.readouterr().err
    assert "cannot create the folder" in err and "Check the path you gave" in err


def test_settled_status_waits_only_for_the_codecs_asked_for(monkeypatch):
    status = {"channels": [{"id": "cam1", "codec": "h264", "state": "sending"},
                           {"id": "cam2", "codec": "h265", "state": "restarting"}]}
    monkeypatch.setattr(cc.fc, "control_request", lambda *a, **k: status)
    t0 = time.monotonic()
    assert cc.settled_status(1, timeout=5, codecs=("h264",))[1] == []
    assert time.monotonic() - t0 < 1                     # no wait for the h265 channel
    assert cc.settled_status(1, timeout=0.5)[1] == ["cam2"]


def test_png_is_saved_under_a_non_ascii_folder(tmp_path):
    """cv2.imwrite returns False for such a path on Windows; the PNG was listed but missing."""
    folder = tmp_path / "輸出 證據"
    folder.mkdir()
    img = np.full((8, 8, 3), 200, np.uint8)
    assert cc.save_png(folder / "cam1_h264.png", img)
    back = cv2.imdecode(np.frombuffer((folder / "cam1_h264.png").read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert back.shape == (8, 8, 3) and int(back[0, 0, 0]) == 200


def test_a_hung_reader_process_becomes_a_row(monkeypatch, capsys):
    def fake_run(cmd, timeout, **kw):
        kw["stdout"].write(b"  no frame from r3 within 30 s\n")
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    args = type("A", (), {"seconds": 1.0, "warmup": 0.0})()
    assert cc.measure_isolated(8, "any", _Cams(), args)["hwaccel_in_use"] == "reader process hung"
    assert "no frame from r3 within 30 s" in capsys.readouterr().err       # what it said before it hung


def test_a_hung_reader_whose_output_stays_open_does_not_hang_the_run(tmp_path, monkeypatch):
    """The reader's output goes to a file, not a pipe: after the timeout only the child is
    waited for, even if another process still holds the output open (here a grandchild the
    test starts on purpose; with a pipe the run waited for it)."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))     # the folder it cannot remove stays here
    pid_file = tmp_path / "grandchild.pid"
    child = ("import subprocess, sys, time; "
             "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)']); "
             f"open({str(pid_file)!r}, 'w').write(str(g.pid)); print('started', flush=True); time.sleep(25)")
    real_run = subprocess.run
    seen = {}

    def run(cmd, timeout, **kw):
        seen["kw"] = kw
        return real_run([sys.executable, "-c", child], timeout=3, **kw)

    t0 = time.monotonic()
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cc.subprocess, "run", run)
            row = cc.measure_isolated(1, "none", _Cams(), types.SimpleNamespace(seconds=1.0, warmup=0.0))
        assert row["hwaccel_in_use"] == "reader process hung" and time.monotonic() - t0 < 15
        assert seen["kw"]["stdout"] not in (subprocess.PIPE, None)
    finally:
        if pid_file.is_file():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGTERM)
            except OSError:
                pass


def test_reader_output_is_shown_whatever_stderr_can_encode(monkeypatch):
    """A cp950 file cannot take an e-acute: shown escaped, not a UnicodeEncodeError that would end
    the whole measurement."""
    import io
    raw = io.BytesIO()
    err = io.TextIOWrapper(raw, encoding="cp950")
    monkeypatch.setattr(sys, "stderr", err)
    cc.echo_err("café ✓ ok")
    err.flush()
    assert raw.getvalue().decode("cp950").strip() == "caf\\xe9 \\u2713 ok"
    monkeypatch.setattr(sys, "stderr", None)      # pythonw.exe
    cc.echo_err("nothing to write to")


def _fake_psutil(monkeypatch, cpu_seconds=(0.0,)):
    """A stand-in for psutil (CI does not install it): cpu_times() returns the given totals in
    turn, each a user time or a (user, system) pair."""
    times = list(cpu_seconds)
    mod = types.ModuleType("psutil")
    mod.cpu_count = lambda logical=True: 8
    mod.cpu_percent = lambda interval=None: 10.0

    class Process:
        def cpu_times(self):
            t = times.pop(0) if len(times) > 1 else times[0]
            user, system = t if isinstance(t, tuple) else (t, 0.0)
            return types.SimpleNamespace(user=user, system=system)

    mod.Process = Process
    monkeypatch.setitem(sys.modules, "psutil", mod)
    monkeypatch.setattr(cc, "pc_specs", lambda: {"cpu": "test", "cores_physical": 4, "cores_logical": 8,
                                                 "ram_gb": 8, "os": "test", "python": "3", "opencv": "5"})


def test_measure_runs_every_row_in_its_own_reader_process(monkeypatch, tmp_path, capsys):
    _fake_psutil(monkeypatch)
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))      # no recordings there
    calls = []

    class FakeCams:
        control_port = 1

        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    def isolated(n, hw, cams, args):
        calls.append((n, hw))
        return cc.failed_row(n, hw, "stub")

    monkeypatch.setattr(cc, "TempCameras", FakeCams)
    monkeypatch.setattr(cc, "measure_once", lambda *a, **k: pytest.fail("measured in this process"))
    monkeypatch.setattr(cc, "measure_isolated", isolated)
    out = tmp_path / "rows.json"
    assert cc.main(["--streams", "8,4", "--hwaccel", "none,any", "--seconds", "1", "--json", str(out)]) == 0
    assert calls == [(4, "none"), (8, "none"), (4, "any"), (8, "any")]
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(saved["rows"]) == 4
    synthetic = "synthetic test pattern (no recordings in the work dir)"
    assert saved["input"] == synthetic and f"input {synthetic};" in capsys.readouterr().out


def test_measure_once_counts_from_frames_total_and_decoded_frames(monkeypatch):
    """The arithmetic of one row on fakes: frames sent come from frames_total (frames_sent starts
    again at 0 when a channel restarts), frames decoded from VideoSource's frame index, and with
    hardware decoding asked for, the streams are opened with the hardware property."""
    _fake_psutil(monkeypatch, cpu_seconds=(1.0, 4.0))
    opened = []

    class FakeSource:
        def __init__(self, cam_id, url):
            self.cam_id, self.online, self.calls = cam_id, True, 0
            opened.append(sources._stream_open_args()[1])        # parameters as opened now

        def start(self):
            return self

        def latest(self):
            self.calls += 1                    # 1st: wait_frames, 2nd: start of window, 3rd: end
            return type("P", (), {"index": {1: 5, 2: 10, 3: 100}.get(self.calls, 100)})()

        def stop(self):
            pass

    statuses = iter([
        {"listen": "127.0.0.1", "channels": [{"id": "cam1", "url_sub": "rtsp://h:1/a", "frames_total": 0, "readers": 0}]},
        {"channels": [{"id": "cam1", "frames_total": 50, "frames_sent": 50, "readers": 1}]},
        {"channels": [{"id": "cam1", "frames_total": 150, "frames_sent": 20, "readers": 1}]},   # restarted
    ])

    class Cams:
        control_port = 1

        def status(self):
            return next(statuses, {"channels": [{"id": "cam1", "readers": 0}]})

    monkeypatch.setattr(cc, "VideoSource", FakeSource)
    monkeypatch.setattr(cc, "reader_transports", lambda port: {"a": {"TCP"}})
    monkeypatch.setattr(cc, "hwaccel_in_use", lambda url, accel: "d3d11")
    args = type("A", (), {"warmup": 0.0, "seconds": 0.01})()
    row = cc.measure_once(1, "any", Cams(), args, 8)
    assert row["frames_sent"] == 100 and row["frames_decoded"] == 90 and row["dropped_pct"] == 10.0
    assert row["cpu_one_core_pct"] > 0 and row["hwaccel_in_use"] == "d3d11" and row["transport"] == "TCP"
    assert opened[0][-2:] == [cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_ANY]


@pytest.mark.skipif(not (FFMPEG and MEDIAMTX), reason="ffmpeg and mediamtx are needed")
def test_grab_waits_for_a_restarting_channel_and_reads_codec_and_transport(tmp_path, monkeypatch, capsys):
    """The quick start: switch a channel to H.264, grab at once.  Both codecs must be saved,
    with mediamtx's codec and the transport read through the control API."""
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    control, port = cc.fc.free_port(), cc.fc.free_port()
    proc = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "fake_cameras.py"), "--ffmpeg", FFMPEG,
                             "--mediamtx", MEDIAMTX, "--channels", "2", "--codec", "h265", "--size", "320x180",
                             "--listen", "127.0.0.1", "--tcp-only", "--port", str(port), "--control-port", str(control),
                             "--status-file", str(tmp_path / "s.json"), "--run-dir", str(tmp_path / "run"),
                             "--duration", "120"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 60
        while True:                     # until the control API is up (a refused connect is immediate on POSIX)
            try:
                st, busy = cc.settled_status(control, timeout=60)
                break
            except cc.fc.FakeCamError:
                assert proc.poll() is None and time.monotonic() < end, "fake_cameras did not come up"
                time.sleep(0.3)
        assert not busy
        cc.fc.control_request(control, "POST", "/channels/cam2/start", {"codec": "h264"})
        out = tmp_path / "shots"
        assert cc.main(["--grab", "--control-port", str(control), "--out", str(out), "--settle", "1"]) == 0
        assert sorted(p.name for p in out.glob("cam*.png")) == ["cam1_h265.png", "cam2_h264.png"]
        table = capsys.readouterr().out
        assert "| cam1 | h265 | H265 | 320x180 | TCP |" in table and "| cam2 | h264 | H264 | 320x180 | TCP |" in table
    finally:
        try:
            cc.fc.control_request(control, "POST", "/shutdown", timeout=5)
            proc.wait(30)
        except (cc.fc.FakeCamError, subprocess.TimeoutExpired):
            proc.kill()


@pytest.mark.skipif(not (FFMPEG and MEDIAMTX), reason="ffmpeg and mediamtx are needed")
def test_decode_load_reads_real_streams_in_a_reader_process(tmp_path, monkeypatch):
    """Acceptance 3 end to end, small: real fake cameras (copy mode), a real reader process,
    VideoSource decoding; the row must add up."""
    pytest.importorskip("psutil")
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    out = tmp_path / "rows.json"
    rc = cc.main(["--streams", "2", "--seconds", "4", "--warmup", "2", "--size", "320x180", "--json", str(out),
                  "--ffmpeg", FFMPEG, "--mediamtx", MEDIAMTX])
    assert rc == 0
    (row,) = json.loads(out.read_text(encoding="utf-8"))["rows"]
    assert row["streams"] == 2 and row["frames_sent"] > 0 and row["frames_decoded"] > 0
    assert abs(row["frames_sent"] - row["frames_decoded"]) <= 2 * 15 * 2    # FFmpeg reports once a second
    assert row["dropped_pct"] >= 0 and row["worst_stream_dropped_pct"] >= 0 and row["outages"] == 0
    assert row["hwaccel_in_use"] == "none" and row["transport"] == "TCP"


def test_a_reader_process_that_reports_gives_its_row(monkeypatch, tmp_path):
    def fake_run(cmd, timeout, **kw):
        out = Path(cmd[cmd.index("--json") + 1])
        out.write_text('{"streams": 4, "cpu_one_core_pct": 12.5}', encoding="utf-8")
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    args = type("A", (), {"seconds": 1.0, "warmup": 0.0})()
    assert cc.measure_isolated(4, "none", _Cams(), args) == {"streams": 4, "cpu_one_core_pct": 12.5}


def test_local_url_adds_the_login():
    ch = {"url_sub": "rtsp://192.0.2.10:8554/Streaming/Channels/102"}
    assert cc.local_url(ch, "admin", "a&b") == "rtsp://admin:a%26b@127.0.0.1:8554/Streaming/Channels/102"
    assert cc.local_url(ch) == "rtsp://127.0.0.1:8554/Streaming/Channels/102"
    dahua = {"url_sub": "rtsp://192.0.2.10:8554/cam/realmonitor?channel=2&subtype=1"}
    assert cc.local_url(dahua).endswith(":8554/cam/realmonitor?channel=2&subtype=1")
    xm = {"url_sub": "rtsp://192.0.2.10:8554/user=admin&password=***&channel=1&stream=1.sdp"}
    assert cc.local_url(xm, "admin", "a&b") == "rtsp://127.0.0.1:8554/user=admin&password=a%26b&channel=1&stream=1.sdp"


def test_contact_sheet_tiles_frames():
    frames = [np.full((36, 64, 3), i, np.uint8) for i in range(5)]
    sheet = cc.contact_sheet(frames)
    assert sheet.shape == (72, 256, 3)
    assert sheet[40, 10, 0] == 4 and sheet[40, 100, 0] == 0


# ---------------------------------------------------------------------------
# --grab against a running instance, on fakes (no mediamtx needed)

def _chan(n: int, codec: str, state: str = "sending") -> dict:
    return {"id": f"cam{n}", "channel": n, "codec": codec, "state": state, "sending": state == "sending",
            "url_sub": f"rtsp://192.0.2.10:8554/Streaming/Channels/{n}02"}


def _fake_running_cameras(monkeypatch, channels: list[dict]) -> list[str]:
    """A running fake_cameras as its control API shows it, and VideoSources that always have a
    frame.  Returns the ids of the channels grab() opened a reader for."""
    status = {"brand": "hikvision", "auth": False, "listen": None, "channels": channels}
    monkeypatch.setattr(cc.fc, "control_request", lambda *a, **k: status)
    opened: list[str] = []

    class Source:
        def __init__(self, cam_id, url):
            opened.append(cam_id)

        def start(self):
            return self

        def latest(self):
            return types.SimpleNamespace(frame=np.full((36, 64, 3), 90, np.uint8), index=1)

        def stop(self):
            pass

    monkeypatch.setattr(cc, "VideoSource", Source)
    monkeypatch.setattr(cc, "server_paths", lambda port: {
        f"Streaming/Channels/{c['channel']}02": {"tracks": [c["codec"].upper()]} for c in channels})
    monkeypatch.setattr(cc, "reader_transports", lambda port: {
        f"Streaming/Channels/{c['channel']}02": {"TCP"} for c in channels})
    return opened


def test_grab_skips_stopped_channels(monkeypatch, tmp_path, capsys):
    opened = _fake_running_cameras(monkeypatch, [_chan(1, "h265"), _chan(2, "h265", "stopped"), _chan(3, "h264")])
    assert cc.main(["--grab", "--out", str(tmp_path), "--settle", "0"]) == 0
    assert opened == ["cam1", "cam3"]
    assert sorted(p.name for p in tmp_path.glob("cam*.png")) == ["cam1_h265.png", "cam3_h264.png"]
    table = capsys.readouterr().out
    assert "| cam1 | h265 | H265 | 64x36 | TCP |" in table and "| cam3 | h264 | H264 | 64x36 | TCP |" in table
    assert "cam2" not in table


def test_grab_of_urls_saves_files_windows_can_name(monkeypatch, tmp_path, capsys):
    """--url readers have no known codec; the PNG used to be url1_?.png, which Windows refuses."""
    opened = _fake_running_cameras(monkeypatch, [])
    assert cc.main(["--grab", "--url", "rtsp://192.0.2.10:8554/a", "--url", "rtsp://192.0.2.10:8554/b",
                    "--out", str(tmp_path), "--settle", "0"]) == 0
    assert opened == ["url1", "url2"]
    assert sorted(p.name for p in tmp_path.glob("url*")) == ["url1.png", "url2.png"]
    assert "| url1 | ? |  | 64x36 | - |" in capsys.readouterr().out


def test_grab_of_a_codec_no_channel_sends_fails_and_says_which_channel_to_switch(monkeypatch, tmp_path, capsys):
    opened = _fake_running_cameras(monkeypatch, [_chan(1, "h264", "stopped"), _chan(2, "h264"), _chan(3, "h264")])
    assert cc.main(["--grab", "--codec", "h265", "--out", str(tmp_path), "--settle", "0"]) == 1
    err = capsys.readouterr().err
    assert "send no h265 channel" in err
    assert "python scripts/fake_cameras.py --start cam2 --codec h265" in err      # a channel that sends
    assert "--control-port" not in err and opened == []
    # with both codecs asked for, the H.264 frames are saved, but the run still fails
    assert cc.main(["--grab", "--codec", "h264,h265", "--control-port", "9981", "--out", str(tmp_path),
                    "--settle", "0"]) == 1
    assert "--start cam2 --codec h265 --control-port 9981" in capsys.readouterr().err
    assert opened == ["cam2", "cam3"]


# ---------------------------------------------------------------------------
# One row of the decode-load measurement, on fakes, with a fixed clock

def _fake_clock(monkeypatch, readings: list[float]) -> None:
    """check_codecs' perf_counter returns these readings in turn, then the last one for ever.
    Only check_codecs sees this clock (its own `time`), not the time module other threads use."""
    it = iter(readings)
    last = [readings[-1]]

    def perf_counter():
        last[0] = next(it, last[0])
        return last[0]

    monkeypatch.setattr(cc, "time", types.SimpleNamespace(perf_counter=perf_counter, sleep=time.sleep,
                                                          monotonic=time.monotonic, time=time.time))


def _measure_one_row(monkeypatch, n: int, online: dict, args) -> dict:
    """online: cam_id -> the value Source.online gives at each check in turn (then the last)."""
    class Source:
        def __init__(self, cam_id, url):
            self.cam_id, self.calls = cam_id, 0
            self._online = list(online.get(cam_id, [True]))

        @property
        def online(self):
            return self._online.pop(0) if len(self._online) > 1 else self._online[0]

        def start(self):
            return self

        def latest(self):
            self.calls += 1                   # 1st: wait_frames, 2nd: start of the window, 3rd: end
            return types.SimpleNamespace(index={1: 1, 2: 10}.get(self.calls, 160))

        def stop(self):
            pass

    chans = [{"id": f"cam{i}", "url_sub": f"rtsp://h:1/Streaming/Channels/{i}02"} for i in range(1, n + 1)]
    statuses = iter([
        {"listen": "127.0.0.1", "channels": [{**c, "frames_total": 0, "readers": 0} for c in chans]},
        {"channels": [{**c, "frames_total": 100, "readers": 1} for c in chans]},          # window start
        {"channels": [{**c, "frames_total": 250, "readers": 1} for c in chans]},          # window end
    ])

    class Cams:
        control_port = 1

        def status(self):
            return next(statuses, {"channels": [{**c, "readers": 0} for c in chans]})

    monkeypatch.setattr(cc, "VideoSource", Source)
    monkeypatch.setattr(cc, "reader_transports", lambda port: {"Streaming/Channels/102": {"TCP"}})
    return cc.measure_once(n, "none", Cams(), args, 8)


def test_reader_cpu_is_cpu_time_over_the_measured_window(monkeypatch):
    """3 s of CPU (user 2 + system 1) in a 10 s window is 30 % of one core: the window is the
    clock's, not --seconds (here 4), and system time counts too."""
    _fake_psutil(monkeypatch, cpu_seconds=((2.0, 0.5), (4.0, 1.5)))
    _fake_clock(monkeypatch, [100.0, 110.0])        # start of the window; every later reading
    row = _measure_one_row(monkeypatch, 1, {}, types.SimpleNamespace(warmup=0.0, seconds=4.0))
    assert row["seconds"] == 10.0 and row["cpu_one_core_pct"] == 30.0 and row["cpu_all_cores_pct"] == 3.8
    assert row["frames_sent"] == 150 and row["frames_decoded"] == 150 and row["dropped_pct"] == 0.0
    assert row["outages"] == 0 and row["transport"] == "TCP" and row["system_cpu_pct"] == 10.0


def test_a_stream_that_drops_during_the_window_is_one_outage(monkeypatch):
    """r2 is up at the first check, down at the next two, back at the last: one outage, not
    two (one per check) and not zero (it came back); r1 stays up."""
    _fake_psutil(monkeypatch)
    _fake_clock(monkeypatch, [100.0] * 5 + [110.0])     # t0, four passes of the loop, then done
    row = _measure_one_row(monkeypatch, 2, {"r2": [True, False, False, True]},
                           types.SimpleNamespace(warmup=0.0, seconds=4.0))
    assert row["outages"] == 1 and row["streams"] == 2


# ---------------------------------------------------------------------------
# Options and child processes

@pytest.mark.parametrize("argv", [
    ["--streams", "8x"], ["--streams", "0"], ["--streams", "65"], ["--streams", ","],
    ["--seconds", "0"], ["--seconds", "nan"], ["--warmup", "-1"], ["--settle", "-1"], ["--timeout", "0"],
    ["--settle", "1e10"], ["--warmup", "86401"], ["--seconds", "1e10"], ["--timeout", "86400.5"],  # sleep overflow
    ["--control-port", "70000"], ["--control-port", "0"], ["--fps", "0"], ["--fps", "121"], ["--fps", "15.5"],
])
def test_bad_numbers_are_an_option_error_not_a_traceback(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cc.build_parser().parse_args(argv)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert f"argument {argv[0]}" in err and repr(argv[1]) in err and "Traceback" not in err


def test_good_numbers_parse():
    a = cc.build_parser().parse_args(["--streams", "16, 4,8,4", "--seconds", "0.5", "--warmup", "0",
                                      "--control-port", "65535", "--fps", "120"])
    assert a.streams == [4, 8, 16] and a.seconds == 0.5 and a.warmup == 0 and a.control_port == 65535 and a.fps == 120
    a = cc.build_parser().parse_args(["--settle", "86400", "--timeout", "86400"])     # the upper end: one day
    assert a.settle == 86400 and a.timeout == 86400


@pytest.mark.parametrize("console", [False, True])
def test_child_processes_open_no_console_window(monkeypatch, tmp_path, console):
    """The sample encodes and the reader processes, as on Windows.  Started without a console
    (pythonw.exe), each would open a window: CREATE_NO_WINDOW.  In a console they share it and
    open none: no flag (it would give each a hidden console and a conhost of its own)."""
    seen = []

    def fake_run(cmd, **kw):
        seen.append(kw)
        out = " V....D libx264  H.264\n V....D libx265  H.265\n" if "-encoders" in cmd else ""
        return types.SimpleNamespace(returncode=1, stdout=out, stderr="stub")

    monkeypatch.setattr(cc.fc, "WINDOWS", True)
    monkeypatch.setattr(cc.fc, "_has_console", lambda: console)
    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    res = cc.decode_check(Path("ffmpeg"), tmp_path)
    assert all(v.startswith("skipped (encoding the sample failed") for v in res.values()), res
    cc.measure_isolated(4, "none", _Cams(), types.SimpleNamespace(seconds=1.0, warmup=0.0))
    assert len(seen) == 5            # encoder list and sample, for each codec; one reader process
    for kw in seen:
        assert bool(kw.get("creationflags", 0) & cc.fc.CREATE_NO_WINDOW) is not console


def test_the_sample_encodes_do_not_read_the_terminal(monkeypatch, tmp_path):
    """FFmpeg reads keys from stdin while it runs unless told -nostdin: the sample encodes must not
    take what is typed in the terminal that runs this check."""
    cmds = []

    def fake_run(cmd, **kw):
        cmds.append(cmd)
        out = " V....D libx264  H.264\n V....D libx265  H.265\n" if "-encoders" in cmd else ""
        return types.SimpleNamespace(returncode=1, stdout=out, stderr="stub")

    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    cc.decode_check(Path("ffmpeg"), tmp_path)
    encodes = [c for c in cmds if "-encoders" not in c]
    assert len(encodes) == 2 and all("-nostdin" in c for c in encodes), encodes


def test_a_failed_start_of_our_own_cameras_is_shown_as_written(monkeypatch):
    """The fake_cameras child writes its log in UTF-8 (PYTHONIOENCODING) and the log is read back
    as UTF-8, so an error that names a Chinese path is shown as written.  Read in the locale's code
    page (cp950 on a Taiwanese Windows) it came out garbled or as a UnicodeDecodeError that hid
    the real error.  On a UTF-8 locale (CI) only the PYTHONIOENCODING half can fail."""
    message = "fake_cameras: mediamtx not found: D:/工作目錄/tools/mediamtx/mediamtx.exe"
    seen = {}

    def fake_popen(self, cmd, **kw):
        seen.update(kw, cmd=cmd)
        os.write(kw["stdout"].fileno(), (message + "\n").encode("utf-8"))
        return types.SimpleNamespace(poll=lambda: 1)          # exited at once

    monkeypatch.setattr(cc.fc._ChildJob, "popen", fake_popen)
    monkeypatch.setenv("PYTHONIOENCODING", "cp950")          # the child must not inherit this
    with pytest.raises(cc.fc.FakeCamError) as e:
        with cc.TempCameras(cc.build_parser().parse_args([]), 1, ("h264",), "live"):
            pass
    assert seen["env"]["PYTHONIOENCODING"] == "utf-8"
    assert str(e.value) == "fake_cameras exited:\n" + message
    cmd = seen["cmd"]
    assert cmd[cmd.index("--listen") + 1] == "127.0.0.1"          # its own cameras: this PC only


LGPL_REPORT = {"opencv": "5.0.0", "ffmpeg_backend": True, "avcodec": "61", "buildinfo_gpl_hits": [],
               "libraries": [], "verdict": "LGPL"}


@pytest.mark.parametrize("verdict,decodes,code", [
    ("LGPL", {"h264": "OK, 20/20 frames decoded", "h265": "OK, 20/20 frames decoded"}, 0),
    ("GPL", {"h264": "OK, 20/20 frames decoded", "h265": "OK, 20/20 frames decoded"}, 1),
    ("LGPL", {"h264": "OK, 20/20 frames decoded", "h265": "FAILED, 0/20 frames decoded"}, 1),
    ("LGPL", {"h264": "skipped (no FFmpeg command line to make a sample)",
              "h265": "skipped (no FFmpeg command line to make a sample)"}, 0),
])
def test_the_report_fails_on_a_gpl_build_or_a_failed_decode(monkeypatch, capsys, verdict, decodes, code):
    """The task is to confirm that OpenCV's FFmpeg is LGPL and decodes HEVC: either failing is
    exit code 1.  A sample that could not be made (no FFmpeg) is reported, not a failure."""
    monkeypatch.setattr(cc, "license_report", lambda: dict(LGPL_REPORT, verdict=verdict))
    monkeypatch.setattr(cc.fc, "find_tool", lambda name, flag=None: Path("ffmpeg"))
    monkeypatch.setattr(cc, "decode_check", lambda ffmpeg, workdir: decodes)
    assert cc.report(cc.build_parser().parse_args([])) == code
    assert f"Licence verdict: {verdict}" in capsys.readouterr().out


class _NoFrames:
    """cv2.VideoCapture that opens but decodes nothing."""

    def __init__(self, *a):
        pass

    def isOpened(self):
        return True

    def read(self):
        return False, None

    def release(self):
        pass


def test_a_sample_opencv_cannot_decode_fails_the_report(monkeypatch, capsys):
    """Through the real decode_check, not a stub of it: OpenCV reads no frame of the samples."""
    monkeypatch.setattr(cc, "license_report", lambda: dict(LGPL_REPORT))
    monkeypatch.setattr(cc.fc, "find_tool", lambda name, flag=None: Path("ffmpeg"))
    monkeypatch.setattr(cc.fc, "ffmpeg_encoders", lambda path: {"libx264", "libx265"})
    monkeypatch.setattr(cc.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout="",
                                                                                     stderr=""))
    monkeypatch.setattr(cc.cv2, "VideoCapture", _NoFrames)
    assert cc.report(cc.build_parser().parse_args([])) == 1
    assert "Decode H265 with OpenCV: FAILED, 0/20 frames decoded" in capsys.readouterr().out


def test_a_sample_that_could_not_be_made_is_reported_as_not_verified(monkeypatch, capsys):
    def no_ffmpeg(name, flag=None):
        raise cc.fc.FakeCamError("ffmpeg not found")

    monkeypatch.setattr(cc, "license_report", lambda: dict(LGPL_REPORT))
    monkeypatch.setattr(cc.fc, "find_tool", no_ffmpeg)
    assert cc.report(cc.build_parser().parse_args([])) == 0        # the licence check still counts
    assert "NOT verified: decoding H264 and H265" in capsys.readouterr().out


def test_an_ffmpeg_named_on_purpose_must_exist_and_run(monkeypatch, tmp_path, capsys):
    """A mistyped --ffmpeg used to be reported as 'skipped (no FFmpeg ...)' with exit code 0."""
    monkeypatch.setattr(cc, "license_report", lambda: dict(LGPL_REPORT))
    assert cc.main(["--ffmpeg", str(tmp_path / "missing.exe")]) == 2
    assert "which is not a file" in capsys.readouterr().err
    bogus = tmp_path / "ffmpeg.txt"
    bogus.write_text("not a program")
    assert cc.main(["--ffmpeg", str(bogus)]) == 2
    assert "check_codecs: cannot run" in capsys.readouterr().err


def test_an_ffmpeg_that_cannot_run_skips_the_samples(monkeypatch, tmp_path):
    def cannot_run(ffmpeg):
        raise cc.fc.FakeCamError(f"cannot run {ffmpeg}: [WinError 193]")

    monkeypatch.setattr(cc.fc, "ffmpeg_encoders", cannot_run)
    res = cc.decode_check(Path("ffmpeg.txt"), tmp_path)
    assert res == {c: "skipped (cannot run ffmpeg.txt: [WinError 193])" for c in ("h264", "h265")}


def test_the_table_says_what_the_cameras_played(monkeypatch, tmp_path):
    """Synthetic frames decode differently from recordings: 'input default' did not say which."""
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    assert cc.input_note(None) == "synthetic test pattern (no recordings in the work dir)"
    assert cc.input_note(["D:/v/a.mp4", "testsrc"]) == "D:/v/a.mp4, testsrc"
    (tmp_path / "videos" / "streams").mkdir(parents=True)
    for n in (1, 2):
        (tmp_path / "videos" / "streams" / f"cam0{n}.mp4").write_bytes(b"")
    assert cc.input_note(None) == "2 recording(s) from the work dir"


def test_our_own_cameras_are_asked_only_once_they_hold_the_control_port(monkeypatch):
    """Asked before that, a connection to the free port could reach itself and read back its own
    request (BadStatusLine).  The child writes its status file only once it holds the port."""
    seen = {}

    class Child:
        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    def fake_popen(self, cmd, **kw):
        seen["status_file"] = Path(cmd[cmd.index("--status-file") + 1])
        threading.Timer(0.5, lambda: seen["status_file"].write_text("{}", encoding="utf-8")).start()
        return Child()

    def control(port, method, path, body=None, timeout=120):
        assert seen["status_file"].exists(), "asked before the status file was written"
        return {"channels": [{"sending": True}]}

    monkeypatch.setattr(cc.fc._ChildJob, "popen", fake_popen)
    monkeypatch.setattr(cc.fc, "control_request", control)
    with cc.TempCameras(cc.build_parser().parse_args([]), 1, ("h264",), "live"):
        pass


@pytest.mark.parametrize("argv,msg", [
    (["--streams", "4", "--codec", "h264,h265"], "--streams measures one codec, not h264,h265"),
    (["--grab", "--json", "grab.json"], "--grab saves PNGs only"),
])
def test_options_that_used_to_be_ignored_are_an_error(argv, msg, capsys, monkeypatch):
    for name in ("measure", "grab"):              # refused before anything starts
        monkeypatch.setattr(cc, name, lambda a, name=name: pytest.fail(f"{name} ran"))
    assert cc.main(argv) == 2
    assert msg in capsys.readouterr().err

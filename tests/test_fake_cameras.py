"""scripts/fake_cameras.py: brand URLs, the URL-rewriting RTSP proxy, FFmpeg filter escaping,
the mediamtx config, the control/status API and the documented status fields.

Most tests need neither FFmpeg nor mediamtx.  The escaping test runs FFmpeg's own option
parser when ffmpeg is on PATH (CI installs it).  The end-to-end tests at the bottom need both
binaries; they find them like the script does (SAYGUARD_FFMPEG / SAYGUARD_MEDIAMTX, PATH or the
work directory's tools/ folder) and are skipped when either is missing, as on CI."""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fake_cameras as fc  # noqa: E402

DOC = ROOT / "docs" / "CAMERAS.md"


# ---------------------------------------------------------------------------
# Brand URLs

@pytest.mark.parametrize("brand,ch,main,sub", [
    ("hikvision", 1, "/Streaming/Channels/101", "/Streaming/Channels/102"),
    ("hikvision", 12, "/Streaming/Channels/1201", "/Streaming/Channels/1202"),
    ("dahua", 3, "/cam/realmonitor?channel=3&subtype=0", "/cam/realmonitor?channel=3&subtype=1"),
    ("uniview", 2, "/unicast/c2/s0/live", "/unicast/c2/s1/live"),
    ("hanwha", 5, "/profile1/media.smp", "/profile2/media.smp"),
    ("vivotek", 5, "/live.sdp", "/live2.sdp"),
    ("xmeye", 4, "/user=admin&password=a%26b&channel=4&stream=0.sdp",
     "/user=admin&password=a%26b&channel=4&stream=1.sdp"),
])
def test_client_paths_follow_the_camera_dialog_templates(brand, ch, main, sub):
    b = fc.BRANDS[brand]
    assert b.client_path(ch, "main", "admin", "a&b") == main
    assert b.client_path(ch, "sub", "admin", "a&b") == sub


def test_only_brands_mediamtx_can_serve_as_is_are_native():
    native = {k for k, b in fc.BRANDS.items() if b.native}
    assert native == {"hikvision", "uniview", "generic"}


def test_server_paths_are_valid_and_distinct():
    # mediamtx: "can contain only alphanumeric characters, underscore, dot, minus, slash"
    for b in fc.BRANDS.values():
        names = [b.server_path(ch, s) for ch in range(1, 17) for s in ("main", "sub")]
        assert all(re.fullmatch(r"[A-Za-z0-9_./-]+", n) for n in names), b.key
        assert len(set(names)) == len(names), b.key


def test_redact_url_hides_passwords():
    assert fc.redact_url("rtsp://admin:secret@192.0.2.10:554/x") == "rtsp://***@192.0.2.10:554/x"
    assert "secret" not in fc.redact_url("rtsp://192.0.2.10/user=admin&password=secret&channel=1&stream=1.sdp")


# ---------------------------------------------------------------------------
# Proxy routing

def test_dahua_query_selects_channel_and_stream():
    r = fc.Router(fc.BRANDS["dahua"], 8554)
    assert r.map_path(8554, "/cam/realmonitor?channel=2&subtype=1") == ("/ch2/sub", None)
    assert r.map_path(8554, "/cam/realmonitor?channel=7&subtype=0&unicast=true&proto=Onvif") == ("/ch7/main", None)
    assert r.map_path(8554, "/cam/realmonitor?channel=2&subtype=1/trackID=0") == ("/ch2/sub/trackID=0", None)
    assert r.map_path(8554, "/cam/realmonitor?channel=x") == (None, None)
    assert r.map_path(8554, "/ch2/sub/trackID=0") == (None, None)       # mediamtx's own paths pass through


def test_xmeye_credentials_in_the_path_are_checked():
    r = fc.Router(fc.BRANDS["xmeye"], 8554, "admin", "a&b")
    good = fc.BRANDS["xmeye"].client_path(3, "sub", "admin", "a&b")
    assert r.map_path(8554, good) == ("/ch3/sub", True)
    assert r.map_path(8554, good.replace("a%26b", "wrong")) == ("/ch3/sub", False)
    open_r = fc.Router(fc.BRANDS["xmeye"], 8554)                          # no login configured
    assert open_r.map_path(8554, "/user=&password=&channel=1&stream=0.sdp") == ("/ch1/main", True)


def test_per_port_brands_take_the_channel_from_the_port():
    r = fc.Router(fc.BRANDS["vivotek"], 9000)
    assert r.map_path(9000, "/live.sdp") == ("/ch1/main", None)
    assert r.map_path(9002, "/live2.sdp") == ("/ch3/sub", None)
    assert r.map_path(9002, "/live2.sdp/trackID=0") == ("/ch3/sub/trackID=0", None)
    assert r.map_path(9002, "/live3.sdp") == (None, None)


def test_rewrite_uri_keeps_scheme_and_host():
    r = fc.Router(fc.BRANDS["dahua"], 554)
    assert r.rewrite_uri(554, "rtsp://192.0.2.7:554/cam/realmonitor?channel=1&subtype=1") == \
        ("rtsp://192.0.2.7:554/ch1/sub", None)
    assert r.rewrite_uri(554, "*") == ("*", None)


def test_xmeye_session_gets_basic_auth_on_every_request():
    r = fc.Router(fc.BRANDS["xmeye"], 554, "admin", "a&b")
    state: dict = {}
    path = fc.BRANDS["xmeye"].client_path(1, "sub", "admin", "a&b")
    head = f"DESCRIBE rtsp://192.0.2.7:554{path} RTSP/1.0\r\nCSeq: 2\r\n\r\n".encode()
    out = fc._rewrite_request_head(head, r, 554, state)
    token = base64.b64encode(b"admin:a&b").decode()
    assert out.startswith(b"DESCRIBE rtsp://192.0.2.7:554/ch1/sub RTSP/1.0\r\n")
    assert f"Authorization: Basic {token}".encode() in out
    setup = b"SETUP rtsp://192.0.2.7:554/ch1/sub/trackID=0 RTSP/1.0\r\nCSeq: 3\r\n\r\n"
    assert f"Authorization: Basic {token}".encode() in fc._rewrite_request_head(setup, r, 554, state)
    own = b"PLAY rtsp://192.0.2.7:554/ch1/sub/ RTSP/1.0\r\nAuthorization: Basic eDp5\r\n\r\n"
    assert fc._rewrite_request_head(own, r, 554, state).count(b"Authorization") == 1


@pytest.mark.parametrize("brand,path", [
    ("dahua", "/cam/realmonitor?channel=1&subtype=1"),
    ("vivotek", "/live2.sdp"),
    ("xmeye", "/ch1/sub"),                   # mediamtx's own path, asked for directly
])
def test_the_proxy_never_logs_in_for_a_reader_who_did_not(brand, path):
    """Only XMEye's path credentials, when they match, make the proxy add a login; a client
    without one must get mediamtx's 401, not the stream."""
    r = fc.Router(fc.BRANDS[brand], 554, "admin", "pw")
    state: dict = {}
    for method in ("OPTIONS", "DESCRIBE", "SETUP", "PLAY"):
        head = f"{method} rtsp://192.0.2.7:554{path} RTSP/1.0\r\nCSeq: 2\r\n\r\n".encode()
        assert b"Authorization" not in fc._rewrite_request_head(head, r, 554, state)


def test_xmeye_wrong_password_gets_no_credentials():
    r = fc.Router(fc.BRANDS["xmeye"], 554, "admin", "a&b")
    state: dict = {}
    head = b"DESCRIBE rtsp://192.0.2.7:554/user=admin&password=nope&channel=1&stream=1.sdp RTSP/1.0\r\nCSeq: 2\r\n\r\n"
    out = fc._rewrite_request_head(head, r, 554, state)
    assert b"Authorization" not in out and b"/ch1/sub " in out


def test_proxy_rewrites_requests_and_relays_both_directions():
    upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(1)
    blob = os.urandom(1_500_000)
    seen = bytearray()

    def serve():
        conn, _ = upstream.accept()
        conn.settimeout(10)
        while not seen.endswith(b"hello"):
            data = conn.recv(65536)
            if not data:
                break
            seen.extend(data)
        conn.sendall(blob)
        conn.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    port = fc.free_port()
    proxy = fc.RtspProxy(fc.Router(fc.BRANDS["dahua"], port), "127.0.0.1", [port],
                         ("127.0.0.1", upstream.getsockname()[1])).start()
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=10)
        frame = b"$\x01\x00\x0a" + b"0123456789"                        # interleaved RTCP, 10 bytes
        req1 = f"DESCRIBE rtsp://192.0.2.7:{port}/cam/realmonitor?channel=2&subtype=1 RTSP/1.0\r\nCSeq: 1\r\n\r\n"
        req2 = f"SET_PARAMETER rtsp://192.0.2.7:{port}/ch2/sub/ RTSP/1.0\r\nCSeq: 2\r\nContent-Length: 5\r\n\r\nhello"
        data = req1.encode() + frame + req2.encode()
        for i in range(0, len(data), 7):                                 # split across TCP segments
            c.sendall(data[i:i + 7])
        got = bytearray()
        while len(got) < len(blob):
            chunk = c.recv(65536)
            if not chunk:
                break
            got.extend(chunk)
        c.close()
    finally:
        proxy.stop()
        upstream.close()
    t.join(5)
    assert bytes(got) == blob
    expected = (req1.replace("/cam/realmonitor?channel=2&subtype=1", "/ch2/sub").encode() + frame + req2.encode())
    assert bytes(seen) == expected


def _proxy_on_a_silent_upstream(monkeypatch, **limits):
    """A proxy whose upstream accepts and never answers, with small limits for the test."""
    for name, value in limits.items():
        monkeypatch.setattr(fc, name, value)
    upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(64)
    port = fc.free_port()
    proxy = fc.RtspProxy(fc.Router(fc.BRANDS["dahua"], port), "127.0.0.1", [port],
                         ("127.0.0.1", upstream.getsockname()[1])).start()
    return proxy, upstream, port


def _closed_by_peer(sock: socket.socket, seconds: float) -> bool:
    sock.settimeout(seconds)
    try:
        return sock.recv(1) == b""
    except socket.timeout:
        return False
    except OSError:          # reset
        return True


OPTIONS = b"OPTIONS rtsp://x/cam/realmonitor?channel=1&subtype=1 RTSP/1.0\r\nCSeq: 1\r\n\r\n"


def test_proxy_drops_a_client_that_sends_no_request(monkeypatch):
    """Silent connections used to hold their slots for good."""
    proxy, upstream, port = _proxy_on_a_silent_upstream(monkeypatch, REQUEST_TIMEOUT_S=0.5)
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        assert _closed_by_peer(c, 5)
        c.close()
    finally:
        proxy.stop()
        upstream.close()


def test_proxy_drops_a_client_that_trickles_a_request(monkeypatch):
    """The time limit is for the whole request, not between two bytes (slowloris)."""
    proxy, upstream, port = _proxy_on_a_silent_upstream(monkeypatch, REQUEST_TIMEOUT_S=1.0)
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        t0 = time.monotonic()
        closed = False
        for byte in OPTIONS[:40]:
            try:
                c.sendall(bytes([byte]))
            except OSError:
                closed = True
                break
            if _closed_by_peer(c, 0.3):
                closed = True
                break
        assert closed and time.monotonic() - t0 < 3
        c.close()
    finally:
        proxy.stop()
        upstream.close()


def test_proxy_leaves_a_quiet_reader_alone_after_its_request(monkeypatch):
    """A playing reader may send nothing for a long time: no time limit between requests."""
    proxy, upstream, port = _proxy_on_a_silent_upstream(monkeypatch, REQUEST_TIMEOUT_S=0.5)
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        c.sendall(OPTIONS)
        assert not _closed_by_peer(c, 2.0)
        c.close()
    finally:
        proxy.stop()
        upstream.close()


def test_proxy_drops_a_reader_that_stops_reading(monkeypatch):
    """A client that asks for the stream and then takes nothing used to hold its place for ever."""
    monkeypatch.setattr(fc, "PROXY_SEND_TIMEOUT_S", 1.0)
    upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(1)

    sent = []

    def flood():                       # the 'camera' sends media as long as it can
        try:
            conn, _ = upstream.accept()
        except OSError:
            return
        conn.recv(65536)
        try:
            while True:
                conn.sendall(b"$\x00\x05\xdc" + b"x" * 1500)
                sent.append(1)
        except OSError:
            pass
        finally:
            conn.close()

    threading.Thread(target=flood, daemon=True).start()
    port = fc.free_port()
    proxy = fc.RtspProxy(fc.Router(fc.BRANDS["dahua"], port), "127.0.0.1", [port],
                         ("127.0.0.1", upstream.getsockname()[1])).start()
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        c.sendall(OPTIONS)                                  # ... and then never reads
        end = time.monotonic() + 10
        while not (proxy._conns and sent) and time.monotonic() < end:
            time.sleep(0.05)
        assert proxy._conns and sent                        # connected, media flowing
        end = time.monotonic() + 20
        while proxy._conns and time.monotonic() < end:
            time.sleep(0.2)
        assert not proxy._conns                             # the proxy gave its place back
        c.close()
    finally:
        proxy.stop()
        upstream.close()


def test_proxy_refuses_a_large_request_body(monkeypatch):
    proxy, upstream, port = _proxy_on_a_silent_upstream(monkeypatch, MAX_RTSP_BODY=1000, REQUEST_TIMEOUT_S=30.0)
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        c.sendall(b"ANNOUNCE rtsp://x/cam/realmonitor?channel=1&subtype=1 RTSP/1.0\r\nCSeq: 1\r\n"
                  b"Content-Length: 5000\r\n\r\n" + b"x" * 100)
        assert _closed_by_peer(c, 1.0)       # at once, not by the request time limit
        c.close()
    finally:
        proxy.stop()
        upstream.close()


def test_proxy_limits_waiting_connections_per_address_but_not_readers(monkeypatch):
    """Connections that have not sent a request are limited per address; once a client has
    sent one it no longer counts, so one PC can read every stream."""
    proxy, upstream, port = _proxy_on_a_silent_upstream(monkeypatch, MAX_PENDING_PER_HOST=2,
                                                        REQUEST_TIMEOUT_S=30.0)
    conns = []
    try:
        for _ in range(3):
            conns.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        assert _closed_by_peer(conns[2], 5)                 # a third one waiting: refused
        assert not _closed_by_peer(conns[0], 0.5)           # the first two stay
        conns[0].sendall(OPTIONS)                           # now a reader: its place is free
        conns[1].sendall(OPTIONS)
        time.sleep(0.3)
        for _ in range(2):
            conns.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        assert not any(_closed_by_peer(c, 0.5) for c in (conns[0], conns[1], conns[3], conns[4]))
    finally:
        for c in conns:
            c.close()
        proxy.stop()
        upstream.close()


def test_proxy_total_limit_frees_its_places(monkeypatch):
    proxy, upstream, port = _proxy_on_a_silent_upstream(monkeypatch, MAX_PROXY_CONNECTIONS=2,
                                                        REQUEST_TIMEOUT_S=30.0)
    conns = []
    try:
        for _ in range(3):
            conns.append(socket.create_connection(("127.0.0.1", port), timeout=5))
            conns[-1].sendall(OPTIONS)
        assert _closed_by_peer(conns[2], 5)                 # over the total: refused
        for _ in range(30):     # a refusal must not leak the address's count of waiting connections
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            _closed_by_peer(s, 1)
            s.close()
        conns[0].close()
        time.sleep(0.5)
        conns.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        assert not _closed_by_peer(conns[-1], 0.5)          # a freed place can be used again
    finally:
        for c in conns:
            c.close()
        proxy.stop()
        upstream.close()


def test_proxy_reports_a_busy_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        with pytest.raises(fc.FakeCamError, match="in use"):
            fc.RtspProxy(fc.Router(fc.BRANDS["dahua"], port), "127.0.0.1", [port], ("127.0.0.1", 9)).start()


# ---------------------------------------------------------------------------
# FFmpeg arguments

def _ffmpeg() -> str | None:
    """Found the way the scripts find it (flag, variable, PATH, work dir tools/)."""
    try:
        return str(fc.find_tool("ffmpeg"))
    except fc.FakeCamError:
        return None


def test_escaping_survives_ffmpegs_own_parser():
    """The two escaping levels round-trip through FFmpeg's filtergraph and option parsers
    (checked with the metadata filter, which prints the value it received)."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        pytest.skip("no ffmpeg found")
    values = ["C:/Windows/Fonts/arial.ttf", "it's [x],y;z", "back\\slash: 50%"]
    chain = ",".join("metadata=" + fc.esc_graph(f"mode=add:key=k{i}:value=" + fc.esc_option(v))
                     for i, v in enumerate(values)) + ",metadata=mode=print"
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "info", "-f", "lavfi", "-i", "color=size=16x16:rate=1",
                        "-vf", chain, "-frames:v", "1", "-f", "null", "-"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-500:]
    for i, v in enumerate(values):
        assert f"k{i}={v}" in r.stderr


def test_esc_text_protects_drawtext_expansion():
    assert fc.esc_text("50% \\ ok") == "50\\% \\\\ ok"


def spec(**kw) -> fc.StreamSpec:
    base = dict(cam_id="cam3", channel=3, name="cam3 Gate", codec="h265", encoder="libx265", source="testsrc",
                font="C:/Windows/Fonts/arial.ttf")
    base.update(kw)
    return fc.StreamSpec(**base)


def test_live_command_overlays_name_clock_and_frame_number_and_publishes_over_tcp():
    urls = ["rtsp://u:p@127.0.0.1:8554/a", "rtsp://u:p@127.0.0.1:8554/b"]
    cmd = fc.live_command("ffmpeg", spec(), urls)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.count("drawtext=") == 3
    assert vf.count("fontsize=36") == 3                 # a tenth of 360: readable on a projector
    assert "cam3 Gate" in vf and "text=#%{frame_num}:" in vf
    # the wall clock to a tenth of a second (the word "localtime" alone passed a %{pts} clock)
    assert re.search(r"text=%\{localtime\\+:%Y-%m-%d %H\\+:%M\\+:%S\.%1N\}:", vf), vf
    assert "fontfile=C\\\\:/Windows/Fonts/arial.ttf" in vf
    assert "-re" in cmd and cmd[cmd.index("-c:v") + 1] == "libx265"
    tee = cmd[cmd.index("tee") + 1]
    assert tee == "|".join(f"[f=rtsp:rtsp_transport=tcp:pkt_size=1400]{u}" for u in urls)
    single = fc.live_command("ffmpeg", spec(codec="h264", encoder="libx264"), urls[:1])
    assert single[-7:] == ["-f", "rtsp", "-rtsp_transport", "tcp", "-pkt_size", "1400", urls[0]]


def test_copy_mode_streams_a_pre_encoded_loop_without_encoding():
    cmd = fc.copy_command("ffmpeg", "clip.mkv", ["rtsp://x/a"])
    assert cmd[cmd.index("-c") + 1] == "copy"
    assert "-re" in cmd and cmd[cmd.index("-stream_loop") + 1] == "-1"
    assert "-vf" not in cmd and "libx265" not in cmd
    pre = fc.preencode_command("ffmpeg", spec(), "out.mkv", 20)
    assert pre[pre.index("-t") + 1] == "20" and "localtime" not in pre[pre.index("-vf") + 1]
    assert "-re" not in pre


def test_file_input_is_looped_and_scaled():
    cmd = fc.live_command("ffmpeg", spec(source="D:/v/cam01.mp4"), ["rtsp://x/a"])
    assert cmd[cmd.index("-stream_loop") + 1] == "-1" and cmd[cmd.index("-i") + 1] == "D:/v/cam01.mp4"
    assert "scale=640:360" in cmd[cmd.index("-vf") + 1]


def test_a_looped_file_is_paced_by_the_realtime_filter_not_by_re():
    # -re with -stream_loop let about 2 s of frames out at once at every wrap, then sent nothing for about 2 s: the
    # 12 cameras of a scene (300 s clips started together) froze together every 5 minutes (12/5)
    cmd = fc.live_command("ffmpeg", spec(source="D:/v/cam01.mp4", fps=10), ["rtsp://x/a"])
    vf = cmd[cmd.index("-vf") + 1]
    assert "-re" not in cmd
    assert vf.startswith("fps=10,realtime,scale=")             # paced on the steady timestamps fps makes
    assert vf.index("realtime") < vf.index("localtime")         # the clock is drawn after the pacing: send time
    pre = fc.preencode_command("ffmpeg", spec(source="D:/v/cam01.mp4"), "out.mkv", 20)
    assert "realtime" not in pre[pre.index("-vf") + 1] and "-re" not in pre     # a pre-encode runs flat out
    pattern = fc.live_command("ffmpeg", spec(), ["rtsp://x/a"])                 # testsrc: no loop, -re as before
    assert "-re" in pattern and "realtime" not in pattern[pattern.index("-vf") + 1]


def test_a_webcam_is_read_live_from_directshow_without_looping(monkeypatch):
    """#138: the demo's hard-hat webcam is one more channel of laptop 1."""
    monkeypatch.delenv(fc.WEBCAM_OPTS_ENV, raising=False)
    cmd = fc.live_command("ffmpeg", spec(source="dshow:video=USB Camera", codec="h264", encoder="libx264"),
                          ["rtsp://x/a"])
    i = cmd.index("-i")
    assert cmd[i - 4:i + 2] == ["-f", "dshow", "-rtbufsize", "100M", "-i", "video=USB Camera"]
    assert "-re" not in cmd and "-stream_loop" not in cmd and "-t" not in cmd
    vf = cmd[cmd.index("-vf") + 1]
    assert "scale=640:360" in vf and "cam3 Gate" in vf and "localtime" in vf     # same picture as the others
    assert "realtime" not in vf                         # a webcam has its own clock: not paced again (#163)
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    monkeypatch.setenv(fc.WEBCAM_OPTS_ENV, "-video_size 1280x720 -vcodec mjpeg")
    cmd = fc.live_command("ffmpeg", spec(source="dshow:video=USB Camera"), ["rtsp://x/a"])
    i = cmd.index("-i")
    assert cmd[i - 4:i] == ["-video_size", "1280x720", "-vcodec", "mjpeg"] and cmd[i + 1] == "video=USB Camera"


def test_input_webcam_takes_its_name_from_the_environment(tmp_path, monkeypatch):
    for n in range(1, 9):
        (tmp_path / f"cam{n:02d}.mp4").write_bytes(b"")
    monkeypatch.setenv(fc.WEBCAM_ENV, " USB Camera ")
    assert fc.expand_inputs(["webcam"]) == ["dshow:video=USB Camera"]
    got = fc.expand_inputs([str(tmp_path), "webcam"])
    assert got[:8] == [str(tmp_path / f"cam{n:02d}.mp4") for n in range(1, 9)]
    assert got[8] == "dshow:video=USB Camera" and len(got) == 9
    # given as a device, it is not looked up as a file
    assert fc.expand_inputs(["dshow:video=Integrated Camera"]) == ["dshow:video=Integrated Camera"]
    monkeypatch.delenv(fc.WEBCAM_ENV)
    with pytest.raises(fc.FakeCamError, match=fc.WEBCAM_ENV):
        fc.expand_inputs(["webcam"])


def test_a_webcam_must_get_exactly_one_channel_in_live_mode():
    files, cam = [f"Camera_{n:04d}.mp4" for n in range(12)], "dshow:video=X"
    fc.check_device_inputs(files + [cam], 13, "live")                # the demo: 12 videos, the webcam 13th
    fc.check_device_inputs([cam], 1, "live")
    fc.check_device_inputs(files + [cam], 14, "live")               # channel 14 plays Camera_0000 again: fine
    with pytest.raises(fc.FakeCamError, match="needs --mode live"):
        fc.check_device_inputs(files + [cam], 13, "copy")
    with pytest.raises(fc.FakeCamError, match="exactly 12"):        # a 13th video pushed the webcam out
        fc.check_device_inputs(files + ["Camera_0012.mp4", cam], 13, "live")
    with pytest.raises(fc.FakeCamError, match="both open"):         # channels 1 and 3 would share it
        fc.check_device_inputs([cam, "a.mp4"], 3, "live")
    fc.check_device_inputs(files, 12, "copy")                       # no device: nothing changes


def test_a_webcam_setting_is_refused_before_any_tool_is_looked_up(tmp_path, monkeypatch):
    monkeypatch.setenv(fc.WEBCAM_ENV, "USB Camera")
    monkeypatch.setattr(fc, "find_tool", lambda *a: pytest.fail("checked after the tools"))
    for n in range(13):                                             # one video too many: the webcam is pushed out
        (tmp_path / f"Camera_{n:04d}.mp4").write_bytes(b"")
    a = fc.build_parser().parse_args(["--channels", "13", "--input", str(tmp_path), "--input", "webcam"])
    with pytest.raises(fc.FakeCamError, match="exactly 12"):
        fc.settings_from_args(a)


def test_bitrate_scales_with_size_and_codec():
    assert spec(codec="h264").kbps > spec().kbps
    assert spec(width=1280, height=720).kbps == 4 * spec().kbps
    assert spec(bitrate_k=900).kbps == 900


def test_clip_key_changes_with_what_is_encoded():
    assert fc.clip_key(spec(), 20) == fc.clip_key(spec(), 20)
    assert fc.clip_key(spec(), 20) != fc.clip_key(spec(codec="h264", encoder="libx264"), 20)
    assert fc.clip_key(spec(), 20) != fc.clip_key(spec(name="cam3 Dock"), 20)


# ---------------------------------------------------------------------------
# mediamtx config

def test_mediamtx_config_needs_a_login_to_read_and_keeps_extras_off():
    conf = fc.mediamtx_config(rtsp_address=":8554", api_port=9997, tcp_only=False, rtp_port=8000,
                              publisher=("pub", "s3cret"), reader=("admin", "pw"), api_login=("api", "k3y"))
    users = conf["authInternalUsers"]
    readers = [u for u in users if any(p["action"] == "read" for p in u["permissions"])]
    assert readers == [{"user": "admin", "pass": "pw", "ips": [], "permissions": [{"action": "read"}]}]
    pub = [u for u in users if any(p["action"] == "publish" for p in u["permissions"])]
    assert pub == [{"user": "pub", "pass": "s3cret", "ips": ["127.0.0.1", "::1"], "permissions": [{"action": "publish"}]}]
    # the API can add paths that run commands: a login only this script knows, never "any"
    api = [u for u in users if any(p["action"] == "api" for p in u["permissions"])]
    assert api == [{"user": "api", "pass": "k3y", "ips": ["127.0.0.1", "::1"], "permissions": [{"action": "api"}]}]
    assert conf["apiAddress"].startswith("127.0.0.1:")
    assert not any(conf[k] for k in ("rtmp", "hls", "webrtc", "srt", "moq", "playback", "metrics", "pprof"))
    assert conf["rtspTransports"] == ["udp", "tcp"]
    open_conf = fc.mediamtx_config(rtsp_address="127.0.0.1:1", api_port=1, tcp_only=True, rtp_port=8000,
                                   publisher=("pub", "x"), reader=None, api_login=("api", "k"))
    assert {"user": "any", "pass": "", "ips": [], "permissions": [{"action": "read"}]} in open_conf["authInternalUsers"]
    assert open_conf["rtspTransports"] == ["tcp"]
    assert (conf["rtpAddress"], conf["rtcpAddress"]) == (":8000", ":8001")       # every interface


def test_listen_address_also_limits_the_udp_ports(tmp_path, monkeypatch):
    """--listen 127.0.0.1 used to keep RTSP on this PC but leave RTP/RTCP open on every interface."""
    cfg = fc.Settings(brand="hikvision", channels=1, listen="127.0.0.1", runtime_dir=str(tmp_path),
                      control_port=fc.free_port(), port=fc.free_port())
    sup = fc.Supervisor(cfg)
    seen = {}
    real = fc.mediamtx_config

    def capture(**kw):
        seen.update(real(**kw))
        raise fc.FakeCamError("stop here")      # only the config is of interest

    monkeypatch.setattr(fc, "mediamtx_config", capture)
    try:
        with pytest.raises(fc.FakeCamError, match="stop here"):
            sup.start()
    finally:
        if sup.http:
            sup.http.shutdown()
            sup.http.server_close()
    assert seen["rtpAddress"] == f"127.0.0.1:{cfg.rtp_port}"
    assert seen["rtcpAddress"] == f"127.0.0.1:{cfg.rtp_port + 1}"
    assert seen["rtspAddress"] == f"127.0.0.1:{cfg.port}"


# ---------------------------------------------------------------------------
# Tools, inputs, options

def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    path.chmod(0o755)
    return path


def test_find_tool_order_flag_env_path_workdir(tmp_path, monkeypatch):
    ext = ".exe" if os.name == "nt" else ""
    work = tmp_path / "work"
    monkeypatch.setenv("SAYGUARD_WORK", str(work))
    monkeypatch.delenv("SAYGUARD_FFMPEG", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    in_work = _exe(work / "tools" / "ffmpeg" / "bin" / f"ffmpeg{ext}")
    assert fc.find_tool("ffmpeg") == in_work
    on_path = _exe(tmp_path / "bin" / f"ffmpeg{ext}")
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert Path(fc.find_tool("ffmpeg")).resolve() == on_path.resolve()
    by_env = _exe(tmp_path / "env" / f"ffmpeg{ext}")
    monkeypatch.setenv("SAYGUARD_FFMPEG", str(by_env))
    assert fc.find_tool("ffmpeg") == by_env
    by_flag = _exe(tmp_path / "flag" / f"ffmpeg{ext}")
    assert fc.find_tool("ffmpeg", str(by_flag)) == by_flag
    with pytest.raises(fc.FakeCamError, match="not a file"):
        fc.find_tool("ffmpeg", str(tmp_path / "missing"))


def test_find_tool_says_where_to_put_a_missing_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.delenv("SAYGUARD_MEDIAMTX", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(fc.FakeCamError, match="mediamtx not found"):
        fc.find_tool("mediamtx")


def test_inputs_default_to_work_dir_recordings_else_testsrc(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    assert fc.expand_inputs(None) == ["testsrc"]
    streams = tmp_path / "videos" / "streams"
    streams.mkdir(parents=True)
    for n in ("cam02.mp4", "cam01.mp4"):
        (streams / n).write_bytes(b"")
    assert [Path(p).name for p in fc.expand_inputs(None)] == ["cam01.mp4", "cam02.mp4"]
    assert [Path(p).name for p in fc.expand_inputs([str(streams), "testsrc"])] == ["cam01.mp4", "cam02.mp4", "testsrc"]
    with pytest.raises(fc.FakeCamError):
        fc.expand_inputs([str(tmp_path / "nothing*.mp4")])


def test_option_parsing():
    assert fc.parse_codecs("h264,HEVC") == ("h264", "h265")
    assert fc.parse_size("1280x720") == (1280, 720)
    for bad in ("vp9", ""):
        with pytest.raises(Exception):
            fc.parse_codecs(bad)
    with pytest.raises(Exception):
        fc.parse_size("641x360")


@pytest.mark.parametrize("argv,msg", [
    (["--user", "admin"], "both"),
    (["--user", "admin", "--password", "a:b"], "mediamtx accepts"),
    (["--user", "admin", "--password", "demo,pass"], "mediamtx accepts"),   # mediamtx refuses ','
    (["--channels", "0"], "channels"),
])
def test_bad_run_options_are_refused_before_anything_starts(argv, msg):
    with pytest.raises(fc.FakeCamError, match=msg):
        fc.settings_from_args(fc.build_parser().parse_args(argv))


@pytest.mark.parametrize("argv,msg", [
    (["--port", "0"], r"--port must be 1\.\.65535, not 0"),
    (["--port", "70000"], r"--port must be 1\.\.65535, not 70000"),
    (["--control-port", "65536"], r"--control-port must be 1\.\.65535"),
    (["--brand", "hanwha", "--port", "65530", "--channels", "8"], r"one port per channel.*up to 65537"),
    (["--brand", "vivotek", "--port", "65535", "--channels", "2"], r"up to 65536"),
    (["--rtp-port", "8001"], r"--rtp-port must be an even number"),
    (["--rtp-port", "65536"], r"--rtp-port must be an even number"),
    (["--rtp-port", "0"], r"--rtp-port must be an even number"),
    (["--fps", "0"], r"--fps must be 1\.\.120, not 0"),
    (["--fps", "121"], r"--fps must be 1\.\.120"),
    (["--loop-seconds", "0"], r"--loop-seconds must be a number above 0"),     # pre-encoded for ever
    (["--loop-seconds", "-3"], r"--loop-seconds must be a number above 0"),
    (["--loop-seconds", "nan"], r"--loop-seconds must be a number above 0"),
    (["--loop-seconds", "inf"], r"--loop-seconds must be a number above 0"),
    (["--loop-seconds", "3600.5"], r"--loop-seconds must be 3600 or less, not 3600\.5"),
    (["--loop-seconds", "1e9", "--mode", "copy"], r"--loop-seconds must be 3600 or less"),   # 31 years
    (["--font-scale", "0"], r"--font-scale must be a number above 0"),
    (["--font-scale", "-1"], r"--font-scale must be a number above 0"),
    (["--bitrate", "-1"], r"--bitrate must be 0"),
    (["--duration", "-5"], r"--duration must be 0"),
])
def test_numbers_out_of_range_are_refused_with_the_option_named(argv, msg, monkeypatch):
    """Checked before the tools are looked for: this runs without FFmpeg and mediamtx."""
    monkeypatch.setattr(fc, "find_tool", lambda *a, **k: pytest.fail("got past the number checks"))
    with pytest.raises(fc.FakeCamError, match=msg):
        fc.settings_from_args(fc.build_parser().parse_args(argv))


@pytest.mark.parametrize("argv", [
    ["--port", "1"], ["--port", "65535"], ["--control-port", "65535"],
    ["--brand", "vivotek", "--port", "65528", "--channels", "8"],        # last port exactly 65535
    ["--brand", "hikvision", "--port", "65535", "--channels", "64"],     # one port for every channel
    ["--rtp-port", "2"], ["--rtp-port", "65534"], ["--fps", "1"], ["--fps", "120"],
    ["--loop-seconds", "0.5"], ["--loop-seconds", "3600", "--mode", "copy"], ["--font-scale", "0.1"], ["--bitrate", "0"], ["--duration", "0"],
])
def test_numbers_at_the_edges_of_their_range_pass(argv):
    fc.check_numbers(fc.build_parser().parse_args(argv))


def test_a_control_port_out_of_range_is_an_error_for_the_client_commands_too(capsys):
    """--status used to end in an OverflowError traceback from the socket module."""
    assert fc.main(["--status", "--control-port", "70000"]) == 2
    assert "--control-port must be 1..65535, not 70000" in capsys.readouterr().err


def test_the_pre_encode_always_has_a_length():
    spec = fc.StreamSpec("cam1", 1, "cam1", "h264", "libx264", "testsrc")
    assert fc.input_args(spec, realtime=False, seconds=0)[-2:] == ["-t", "0"]   # not: no limit
    assert "-t" not in fc.input_args(spec, realtime=True)
    for seconds, text in ((20, "20"), (0.5, "0.5"), (2e6, "2000000"), (1e-5, "0.00001")):
        assert fc.input_args(spec, realtime=False, seconds=seconds)[-1] == text   # FFmpeg reads no "2e+06"


@pytest.mark.parametrize("argv", [["--loop-seconds", "0.05"], ["--loop-seconds", "0.5", "--fps", "1"]])
def test_a_loop_shorter_than_one_frame_is_refused(argv, monkeypatch):
    monkeypatch.setattr(fc, "find_tool", lambda *a, **k: pytest.fail("got past the number checks"))
    with pytest.raises(fc.FakeCamError, match="shorter than one frame"):
        fc.settings_from_args(fc.build_parser().parse_args(argv + ["--mode", "copy"]))
    fc.check_numbers(fc.build_parser().parse_args(argv))         # live mode has no loop to check


def _pe_subsystem(path: Path) -> int | None:
    try:
        with open(path, "rb") as f:
            f.seek(0x3C)
            pe_offset = int.from_bytes(f.read(4), "little")
            f.seek(pe_offset)
            if f.read(4) != b"PE\0\0":
                return None
            f.seek(pe_offset + 24 + 68)
            return int.from_bytes(f.read(2), "little")
    except Exception:
        return None


@pytest.mark.skipif(os.name != "nt", reason="Windows consoles")
def test_has_console_tells_a_console_process_from_pythonw(tmp_path):
    """The real check, in child processes: python.exe started without a window still has a
    (hidden) console; pythonw.exe has none."""
    # Find a pythonw.exe that actually uses the GUI subsystem (2): in a venv made by some uv
    # versions it is a console program (3).  Fall back to the base interpreter's pythonw.exe, and
    # skip if neither is a GUI program.
    candidates = [
        Path(sys.executable).with_name("pythonw.exe"),
        Path(getattr(sys, "_base_executable", sys.executable)).with_name("pythonw.exe"),
    ]
    pythonw = None
    for cand in candidates:
        if cand.is_file() and _pe_subsystem(cand) == 2:  # IMAGE_SUBSYSTEM_WINDOWS_GUI
            pythonw = cand
            break
    if not pythonw:
        pytest.skip("no GUI-subsystem pythonw.exe found next to this python or its base interpreter")

    code = ("import sys; sys.path.insert(0, {scripts!r}); import fake_cameras as fc; "
            "open({out!r}, 'w').write(str(fc._has_console()))")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "scripts") + os.pathsep + os.pathsep.join(sys.path)}
    results = {}
    for kind, exe, flags in (("python", sys.executable, fc.CREATE_NO_WINDOW), ("pythonw", str(pythonw), 0)):
        out = tmp_path / f"{kind}.txt"
        subprocess.run([exe, "-c", code.format(scripts=str(ROOT / "scripts"), out=str(out))],
                       env=env, creationflags=flags, timeout=60, check=True)
        results[kind] = out.read_text()
    assert results == {"python": "True", "pythonw": "False"}


def _record_child_calls(monkeypatch, console: bool = False) -> list[dict]:
    """subprocess.run and Popen replaced by recorders, as on Windows (fc.WINDOWS), in a process
    with or without a console of its own."""
    seen: list[dict] = []

    def fake_run(cmd, **kw):
        seen.append({"cmd": cmd, **kw})
        out = " V....D libx264  H.264\n V....D libx265  H.265\n" if "-encoders" in cmd else ""
        return type("R", (), {"returncode": 1, "stdout": out, "stderr": "stub"})()

    def fake_popen(cmd, **kw):
        seen.append({"cmd": cmd, **kw})
        return type("P", (), {"pid": 1})()

    monkeypatch.setattr(fc, "WINDOWS", True)
    monkeypatch.setattr(fc, "_has_console", lambda: console)
    monkeypatch.setattr(fc.subprocess, "run", fake_run)
    monkeypatch.setattr(fc.subprocess, "Popen", fake_popen)
    return seen


def _start_every_kind_of_child() -> None:
    assert fc.ffmpeg_encoders(Path("ffmpeg")) == {"libx264", "libx265"}
    fc.mediamtx_version(Path("mediamtx"))
    fc._ChildJob().popen(["mediamtx", "x.yml"], stdout=subprocess.DEVNULL)
    fc._ChildJob().popen(["ffmpeg"], creationflags=0x4000, stdin=subprocess.PIPE)   # BELOW_NORMAL_PRIORITY_CLASS


def test_child_processes_open_no_console_window(monkeypatch):
    """Started from pythonw.exe (no console), each mediamtx and FFmpeg used to open a black
    window of its own.  Every way this script starts a child must ask for none."""
    seen = _record_child_calls(monkeypatch, console=False)
    _start_every_kind_of_child()
    assert len(seen) == 4
    for kw in seen:
        assert kw["creationflags"] & fc.CREATE_NO_WINDOW, kw["cmd"]
    assert seen[2]["creationflags"] & fc.CREATE_NEW_PROCESS_GROUP          # Ctrl+C reaches only the supervisor
    assert seen[2]["stdout"] == subprocess.DEVNULL and "stdin" not in seen[0]
    assert seen[3]["creationflags"] & 0x4000 and seen[3]["stdin"] == subprocess.PIPE   # the caller's own kept


def test_children_share_a_console_the_supervisor_has(monkeypatch):
    """In a console the children share it (no window of their own).  CREATE_NO_WINDOW would give
    each a hidden console instead, where a reader process's messages were lost."""
    seen = _record_child_calls(monkeypatch, console=True)
    _start_every_kind_of_child()
    assert len(seen) == 4
    for kw in seen:
        assert not kw.get("creationflags", 0) & fc.CREATE_NO_WINDOW, kw["cmd"]
    assert seen[2]["creationflags"] == fc.CREATE_NEW_PROCESS_GROUP


def test_every_child_is_asked_out_of_power_throttling(monkeypatch):
    """#157: each mediamtx and FFmpeg is opted out of Windows' power throttling (EcoQoS), with or
    without a console: started from the desktop shortcut they ran at 0.45-0.7x real time."""
    for console in (False, True):
        asked: list[list[str]] = []
        seen = _record_child_calls(monkeypatch, console=console)
        monkeypatch.setattr(fc, "no_power_throttling", lambda p: asked.append(seen[-1]["cmd"]) or True)
        _start_every_kind_of_child()
        assert asked == [["mediamtx", "x.yml"], ["ffmpeg"]]


def test_a_refused_exemption_is_said_once(monkeypatch, capsys):
    """Without a word, a Windows that refuses the call would bring back the slow streams with
    nothing pointing at the cause; with one per child, the console would fill up."""
    _record_child_calls(monkeypatch)
    monkeypatch.setattr(fc, "no_power_throttling", lambda p: False)
    monkeypatch.setattr(fc._ChildJob, "throttle_warned", False)
    _start_every_kind_of_child()
    assert capsys.readouterr().err.count("power throttling") == 1
    monkeypatch.setattr(fc, "WINDOWS", False)          # elsewhere there is nothing to refuse
    monkeypatch.setattr(fc._ChildJob, "throttle_warned", False)
    fc._ChildJob().popen(["ffmpeg"])
    assert "power throttling" not in capsys.readouterr().err


def test_power_throttling_is_left_alone_off_windows_or_without_a_handle(monkeypatch):
    monkeypatch.setattr(fc, "WINDOWS", False)
    assert fc.no_power_throttling(types.SimpleNamespace(_handle=1)) is False
    monkeypatch.setattr(fc, "WINDOWS", True)
    assert fc.no_power_throttling(types.SimpleNamespace(pid=1)) is False     # no process handle: no error either


@pytest.mark.skipif(os.name != "nt", reason="Windows power throttling")
def test_a_real_child_runs_without_power_throttling():
    """A real process started the way the supervisor starts mediamtx and FFmpeg: Windows itself
    reports that the process asked out of execution-speed throttling (control bit set, state bit clear)."""
    import ctypes
    from ctypes import wintypes

    class State(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.GetProcessInformation.restype = wintypes.BOOL
    p = fc._ChildJob().popen([sys.executable, "-c", "import time; time.sleep(30)"], stdin=subprocess.DEVNULL)
    try:
        state = State(1, 0, 0)
        if not k32.GetProcessInformation(int(p._handle), fc.PROCESS_POWER_THROTTLING,
                                         ctypes.byref(state), ctypes.sizeof(state)):
            err = ctypes.get_last_error()
            if err == 87:      # ERROR_INVALID_PARAMETER: this Windows cannot read the setting back (older 10)
                pytest.skip("GetProcessInformation(ProcessPowerThrottling) is not supported here")
            pytest.fail(f"GetProcessInformation failed: {err}")
        assert state.ControlMask & fc.POWER_THROTTLING_EXECUTION_SPEED
        assert not state.StateMask & fc.POWER_THROTTLING_EXECUTION_SPEED
    finally:
        p.kill()
        p.wait(10)


def test_no_window_changes_nothing_off_windows(monkeypatch):
    monkeypatch.setattr(fc, "WINDOWS", False)
    monkeypatch.setattr(fc, "_has_console", lambda: False)
    assert fc.no_window(timeout=3) == {"timeout": 3}


def test_credential_characters_are_those_mediamtx_accepts():
    assert fc.CREDENTIAL_RE.match("a{b}!$()*+.;<=>[]^_-@#&Z9")
    assert not fc.CREDENTIAL_RE.match("a,b") and not fc.CREDENTIAL_RE.match("a b")


def test_a_work_dir_on_a_missing_drive_is_a_clear_error(tmp_path, monkeypatch):
    """The default work dir is D:/ugen-work; on a PC without D: the user used to get a traceback."""
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    monkeypatch.setenv("SAYGUARD_WORK", str(blocker / "work"))   # cannot be created, on any OS
    with pytest.raises(fc.FakeCamError, match="SAYGUARD_WORK"):
        fc.ensure_dir(fc.work_dir() / "fake_cameras")


def test_each_control_port_has_its_own_default_status_file(monkeypatch, tmp_path):
    assert fc.default_status_name(fc.DEFAULT_CONTROL_PORT) == "status.json"
    assert fc.default_status_name(9981) == "status-9981.json"
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setattr(fc, "find_tool", lambda name, flag=None: Path(name))
    monkeypatch.setattr(fc, "ffmpeg_encoders", lambda ffmpeg: {"libx264", "libx265"})
    other = fc.settings_from_args(fc.build_parser().parse_args(["--control-port", "9981"]))
    usual = fc.settings_from_args(fc.build_parser().parse_args([]))
    assert Path(other.status_file).name == "status-9981.json" and Path(usual.status_file).name == "status.json"


def test_a_run_dir_that_cannot_be_made_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))      # the blocker lies outside it
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    sup = fc.Supervisor(fc.Settings(runtime_dir=str(blocker / "run"), status_file=str(tmp_path / "s.json")))
    with pytest.raises(fc.FakeCamError, match="Check the path you gave"):
        sup.start()


# ---------------------------------------------------------------------------
# Copy-mode pre-encode: stand-in encoders (python), no FFmpeg needed

def _copy_supervisor(tmp_path, monkeypatch, behaviour: dict) -> fc.Supervisor:
    """A copy-mode supervisor whose pre-encoders are small python programs: behaviour maps a
    channel id to ("fail", seconds) or ("ok", seconds)."""
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))

    def fake_preencode(ffmpeg, spec, out, seconds):
        kind, wait = behaviour[spec.cam_id]
        code = (f"import time,sys; time.sleep({wait}); "
                + ("sys.exit(1)" if kind == "fail" else f"open(r'{out}','wb').write(b'clip')"))
        return [sys.executable, "-c", code]

    monkeypatch.setattr(fc, "preencode_command", fake_preencode)
    cfg = fc.Settings(channels=len(behaviour), mode="copy", runtime_dir=str(tmp_path / "run"),
                      status_file=str(tmp_path / "s.json"))
    return fc.Supervisor(cfg)


def _in_thread(fn, *args):
    out = {}

    def run():
        try:
            fn(*args)
            out["ok"] = True
        except Exception as e:      # noqa: BLE001 - the test looks at it
            out["error"] = e

    t = threading.Thread(target=run)
    t.start()
    return t, out


def test_a_failed_pre_encode_leaves_other_channels_encodes_alone(tmp_path, monkeypatch):
    """Two codec switches at once: cam1's encode fails.  That used to kill cam2's encoder too."""
    sup = _copy_supervisor(tmp_path, monkeypatch, {"cam1": ("fail", 0.5), "cam2": ("ok", 2.0)})
    cam1, cam2 = sup.channels
    t2, r2 = _in_thread(sup._prepare_clips, [cam2])
    time.sleep(0.2)
    t1, r1 = _in_thread(sup._prepare_clips, [cam1])
    t1.join(30)
    t2.join(30)
    assert isinstance(r1.get("error"), fc.FakeCamError) and "cam1" in str(r1["error"])
    assert r2.get("ok") and Path(cam2.clip).is_file()
    assert not sup.shutdown.is_set()


def test_stopping_a_channel_ends_its_pre_encode_at_once(tmp_path, monkeypatch):
    sup = _copy_supervisor(tmp_path, monkeypatch, {"cam1": ("ok", 30.0)})
    (cam1,) = sup.channels
    t, r = _in_thread(sup._prepare_clips, [cam1])
    time.sleep(1.0)
    t0 = time.monotonic()
    sup.stop_channel("cam1")
    t.join(10)
    assert not t.is_alive() and time.monotonic() - t0 < 6
    assert r.get("ok") and not Path(cam1.clip).is_file()            # given up, not an error
    assert not list((tmp_path / "work" / "fake_cameras" / "cache").glob("*.part.mkv"))


def test_a_stop_then_start_during_the_start_up_encode_does_not_fail_the_start(tmp_path, monkeypatch):
    """The start cleared the stop mark before the start-up encode looked at it, so the killed
    encode counted as a failure and the whole instance went down."""
    sup = _copy_supervisor(tmp_path, monkeypatch, {"cam1": ("ok", 3.0), "cam2": ("ok", 0.5)})
    spawned = []
    monkeypatch.setattr(sup, "_spawn", lambda ch: spawned.append(ch.cam_id))
    startup, r = _in_thread(sup._prepare_clips, sup.channels)
    time.sleep(0.8)
    sup.stop_channel("cam1")
    restart, r2 = _in_thread(sup.start_channel, "cam1")
    startup.join(30)
    restart.join(30)
    assert r.get("ok") and r2.get("ok")
    assert spawned == ["cam1"] and Path(sup.channels[0].clip).is_file()


def test_a_start_queued_behind_a_switch_gives_way_to_a_later_stop(tmp_path, monkeypatch):
    """switch, start, stop: the last request wins, also when the start was still waiting."""
    sup = _copy_supervisor(tmp_path, monkeypatch, {"cam1": ("ok", 5.0)})
    spawned = []
    monkeypatch.setattr(sup, "_spawn", lambda ch: spawned.append(ch.cam_id))
    switch, r1 = _in_thread(sup.start_channel, "cam1", "h265")
    time.sleep(0.5)
    queued, r2 = _in_thread(sup.start_channel, "cam1")
    time.sleep(0.5)
    sup.stop_channel("cam1")
    switch.join(30)
    queued.join(30)
    assert r1.get("ok") and r2.get("ok")
    assert spawned == [] and sup.channels[0].state == "stopped"


def test_a_switch_to_an_encoder_ffmpeg_lacks_is_refused(tmp_path):
    sup = fc.Supervisor(fc.Settings(channels=1, available_encoders=("libx264",), runtime_dir=str(tmp_path),
                                    status_file=str(tmp_path / "s.json")))
    with pytest.raises(fc.FakeCamError, match="no libx265 encoder"):
        sup.start_channel("cam1", "h265")
    assert sup.channels[0].spec.codec == "h264"


def test_ffmpeg_gone_since_the_start_is_a_clear_error(tmp_path):
    sup = fc.Supervisor(fc.Settings(channels=1, ffmpeg=str(tmp_path / "gone" / "ffmpeg.exe"),
                                    runtime_dir=str(tmp_path), status_file=str(tmp_path / "s.json")))
    sup.stop_channel("cam1")
    with pytest.raises(fc.FakeCamError, match="cannot start FFmpeg"):
        sup.start_channel("cam1")
    c = sup.channels[0]
    assert c.state == "stopped" and not c.wanted and "cannot start FFmpeg" in c.last_error


def test_an_unexpected_pre_encode_error_fails_that_request_only(tmp_path, monkeypatch):
    """E.g. FFmpeg gone since the start.  It used to shut the whole instance down."""
    sup = _copy_supervisor(tmp_path, monkeypatch, {"cam1": ("ok", 0.1)})

    def missing(*a, **k):
        raise FileNotFoundError(2, "No such file", "ffmpeg.exe")

    monkeypatch.setattr(sup.job, "popen", missing)
    with pytest.raises(fc.FakeCamError, match="cannot start FFmpeg"):
        sup._prepare_clips(sup.channels)
    assert not sup.shutdown.is_set()


def test_the_clip_encoded_is_the_one_its_cache_name_says(tmp_path, monkeypatch):
    """A codec switch while the start-up encode of the same channel is still queued used to
    encode the new codec into the file named for the old one."""
    sup = _copy_supervisor(tmp_path, monkeypatch, {"cam1": ("ok", 0.5)})
    seen = []
    real_cmd, real_key = fc.preencode_command, fc.clip_key
    key_done, spec_changed = threading.Event(), threading.Event()

    def key(spec, seconds):             # the clip's name is chosen here; hold on until the switch
        k = real_key(spec, seconds)
        key_done.set()
        spec_changed.wait(10)
        return k

    monkeypatch.setattr(fc, "clip_key", key)
    monkeypatch.setattr(fc, "preencode_command",
                        lambda ff, spec, out, s: seen.append(spec.codec) or real_cmd(ff, spec, out, s))
    (cam1,) = sup.channels
    t, r = _in_thread(sup._prepare_clips, [cam1])
    assert key_done.wait(10)
    cam1.spec.codec = "h265"            # a switch, after the clip's name was chosen
    spec_changed.set()
    t.join(10)
    assert r.get("ok") and seen == ["h264"]


# ---------------------------------------------------------------------------
# Status and control

def make_supervisor(tmp_path, **kw) -> fc.Supervisor:
    cfg = fc.Settings(runtime_dir=str(tmp_path / "run"), status_file=str(tmp_path / "status.json"), **kw)
    return fc.Supervisor(cfg)


def documented_fields(doc: Path, titles: tuple[str, str]) -> tuple[set[str], set[str]]:
    """Field names (first column) of the two status tables in a CAMERAS doc."""
    text = doc.read_text(encoding="utf-8")
    sections = []
    for title in titles:
        m = re.search(rf"^#+ {re.escape(title)}\s*$(.*?)(?=^#)", text, re.MULTILINE | re.DOTALL)
        assert m, f"{doc.name} has no section '{title}'"
        names = set()
        for row in re.findall(r"^\|([^|\r\n]*)\|", m.group(1), re.MULTILINE):
            names |= set(re.findall(r"`([a-z_]+)`", row))
        sections.append(names)
    return sections[0], sections[1]


def test_status_fields_match_the_documentation(tmp_path):
    sup = make_supervisor(tmp_path, brand="xmeye", channels=2, user="admin", password="pw")
    st = sup.status()
    top, chan = documented_fields(DOC, ("Status: top level", "Status: each channel"))
    assert set(st) == top
    assert set(st["channels"][0]) == chan
    zh = documented_fields(DOC.with_name("CAMERAS.zh-TW.md"), ("狀態：頂層欄位", "狀態：每一路的欄位"))
    assert zh == (top, chan)
    c = st["channels"][1]
    assert c["id"] == "cam2" and c["sending"] is False and c["readers"] == 0
    assert "pw" not in json.dumps(st)


def test_per_port_channels_get_their_own_port(tmp_path):
    sup = make_supervisor(tmp_path, brand="hanwha", channels=3, port=9100)
    assert sup.public_ports() == [9100, 9101, 9102]
    assert sup.status()["channels"][2]["url_sub"].endswith(":9102/profile2/media.smp")


def test_status_file_is_written_and_marked_stopped_at_the_end(tmp_path):
    sup = make_supervisor(tmp_path, channels=2)
    sup.write_status(final=True)                 # never started: leaves another instance's file alone
    assert not (tmp_path / "status.json").exists()
    sup.owns_status = True
    sup.write_status(final=True)
    st = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert st["running"] is False and all(c["state"] == "stopped" for c in st["channels"])


def test_a_second_instance_leaves_the_running_status_file_alone(tmp_path, control):
    _, port, _ = control
    sup = make_supervisor(tmp_path, channels=1, control_port=port)
    (tmp_path / "status.json").write_text('{"running": true}', encoding="utf-8")
    with pytest.raises(fc.FakeCamError, match="in use"):
        sup.start()
    sup.close()
    assert json.loads((tmp_path / "status.json").read_text(encoding="utf-8")) == {"running": True}


class StubSupervisor:
    def __init__(self):
        self.calls = []
        self.shutdown = threading.Event()

    def request_shutdown(self):
        self.shutdown.set()

    def api_get(self, path):
        self.calls.append(("api", path))
        return {"items": [{"name": "Streaming/Channels/302"}]}

    def status(self):
        return {"channels": [{"id": "cam3", "state": "sending", "codec": "h264"}]}

    def stop_channel(self, cam):
        if cam != "cam3":
            raise KeyError(cam)
        self.calls.append(("stop", cam))

    def start_channel(self, cam, codec=None):
        if codec == "boom":
            raise RuntimeError("unexpected")
        self.calls.append(("start", cam, codec))


@pytest.fixture
def control():
    stub = StubSupervisor()
    port = fc.free_port()
    srv = fc._make_control_server(stub, port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield stub, port, srv
    srv.shutdown()
    srv.server_close()


def test_control_server_listens_on_localhost_only(control):
    _, _, srv = control
    assert srv.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path", ["/channels/cam3/stop", "/channels/cam3/start", "/shutdown"])
def test_control_server_needs_its_header_for_changes(control, path):
    stub, port, _ = control
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 403 and stub.calls == [] and not stub.shutdown.is_set()
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=5) as r:
        assert json.load(r)["channels"][0]["id"] == "cam3"


def _http(port, path, method="GET", headers=None):
    """(status code, JSON body) without raising on 4xx."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=b"{}" if method == "POST" else None, headers=headers or {})
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    finally:
        conn.close()


@pytest.mark.parametrize("method,path", [("GET", "/status"), ("POST", "/shutdown"), ("POST", "/channels/cam3/stop")])
def test_control_server_refuses_other_host_names(control, method, path):
    """DNS rebinding: a page whose own name now points at 127.0.0.1 is same-origin to the
    browser, so it can send the control header; only the Host header gives it away."""
    stub, port, _ = control
    code, _ = _http(port, path, method, {"Host": f"attacker.example:{port}", fc.CONTROL_HEADER: "1"})
    assert code == 403 and stub.calls == [] and not stub.shutdown.is_set()
    assert _http(port, "/status", headers={"Host": f"localhost:{port}"})[0] == 200


def test_an_unexpected_error_is_answered_not_dropped(control):
    """It used to close the connection, and the CLI then said no instance was running."""
    _, port, _ = control
    code, body = _http(port, "/channels/cam3/start", "POST", {fc.CONTROL_HEADER: "1", "Content-Type": "application/json"})
    assert code == 200
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", "/channels/cam3/start", body=b'{"codec": "boom"}', headers={fc.CONTROL_HEADER: "1"})
        r = conn.getresponse()
        assert r.status == 500 and "unexpected" in json.loads(r.read())["error"]
    finally:
        conn.close()


def test_mediamtx_lists_need_the_control_header(control):
    stub, port, _ = control
    assert _http(port, "/mediamtx/paths")[0] == 403 and stub.calls == []
    code, body = _http(port, "/mediamtx/paths", headers={fc.CONTROL_HEADER: "1"})
    assert code == 200 and body["items"][0]["name"] == "Streaming/Channels/302"
    assert stub.calls == [("api", "/v3/paths/list?itemsPerPage=1000")]


def test_cli_stops_and_starts_a_channel_of_the_running_instance(control, capsys):
    stub, port, _ = control
    assert fc.main(["--stop", "cam3", "--control-port", str(port)]) == 0
    assert fc.main(["--start", "cam3", "--codec", "h265", "--control-port", str(port)]) == 0
    assert stub.calls == [("stop", "cam3"), ("start", "cam3", "h265")]
    assert fc.main(["--stop", "cam9", "--control-port", str(port)]) == 2
    assert "no channel cam9" in capsys.readouterr().err
    assert fc.main(["--shutdown", "--control-port", str(port)]) == 0 and stub.shutdown.is_set()


def test_cli_without_a_running_instance_fails_cleanly(capsys):
    assert fc.main(["--stop", "cam3", "--control-port", str(fc.free_port())]) == 2
    assert "no fake_cameras instance" in capsys.readouterr().err


def test_a_second_instance_cannot_take_the_control_port(control):
    _, port, _ = control
    with pytest.raises(fc.FakeCamError, match="in use"):
        fc._make_control_server(StubSupervisor(), port)


# ---------------------------------------------------------------------------
# Wiring that only the end-to-end tests (skipped on CI) used to cover

def _no_process(cmd, **kw):
    return types.SimpleNamespace(stdout=io.BytesIO(), stderr=io.BytesIO(), poll=lambda: None)


@pytest.mark.parametrize("mode", ["copy", "live"])
def test_copy_mode_streams_the_clip_and_live_mode_encodes(tmp_path, monkeypatch, mode):
    """Copy mode must stream the pre-encoded loop as is: encoding on the PC that measures the
    decode load (check_codecs --streams) would distort the measurement."""
    sup = make_supervisor(tmp_path, channels=1, mode=mode)
    ch = sup.channels[0]
    ch.clip = str(tmp_path / "clip.mkv")
    seen = []
    monkeypatch.setattr(sup.job, "popen", lambda cmd, **kw: seen.append(cmd) or _no_process(cmd))
    sup._spawn(ch)
    (cmd,) = seen
    if mode == "copy":
        assert cmd[cmd.index("-c") + 1] == "copy" and ch.clip in cmd and "-vf" not in cmd
    else:
        assert "-vf" in cmd and ch.clip not in cmd and "copy" not in cmd


def test_names_are_burned_in_after_cam_n(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setattr(fc, "find_tool", lambda name, flag=None: Path(name))
    monkeypatch.setattr(fc, "ffmpeg_encoders", lambda path: {"libx264", "libx265"})
    cfg = fc.settings_from_args(fc.build_parser().parse_args(
        ["--channels", "3", "--names", "Gate, ,Dock", "--run-dir", str(tmp_path / "run"),
         "--status-file", str(tmp_path / "s.json")]))
    sup = fc.Supervisor(cfg)
    assert [c.spec.name for c in sup.channels] == ["cam1 Gate", "cam2", "cam3 Dock"]
    vf = fc.live_command("ffmpeg", sup.channels[0].spec, ["rtsp://x/a"])
    assert "cam1 Gate" in vf[vf.index("-vf") + 1]


def test_the_proxy_listens_where_told_and_the_login_file_goes_at_the_end(tmp_path, monkeypatch):
    """A brand served through the proxy, with --listen 127.0.0.1: the proxy binds that address
    too.  The mediamtx config holds --password in plain text: it is deleted when the instance
    closes (check_codecs' own instances remove their whole folder)."""
    seen = {}

    class Proxy:
        def __init__(self, router, listen_host, ports, upstream):
            seen["host"], seen["ports"] = listen_host, ports

        def start(self):
            return self

        def stop(self):
            seen["stopped"] = True

    monkeypatch.setattr(fc, "RtspProxy", Proxy)
    monkeypatch.setattr(fc, "mediamtx_version", lambda path: "test")
    port = fc.free_port()
    sup = make_supervisor(tmp_path, brand="dahua", channels=2, listen="127.0.0.1", port=port,
                          control_port=fc.free_port(), user="admin", password="Zq7-secret")
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    monkeypatch.setattr(sup.job, "popen", lambda cmd, **kw: subprocess.Popen(sleeper))   # stands in for mediamtx
    monkeypatch.setattr(sup, "_wait_mediamtx", lambda *a, **k: None)
    conf = tmp_path / "run" / "mediamtx.yml"
    try:
        sup.start()
        assert "Zq7-secret" in conf.read_text(encoding="utf-8")
        assert seen["host"] == "127.0.0.1" and seen["ports"] == [port]
    finally:
        sup.close()
    assert seen.get("stopped") and not conf.exists()


def test_free_port_skips_the_ports_to_avoid(monkeypatch):
    handed = iter([5001, 5002, 5003])

    class Sock:
        def __init__(self, *a):
            self.port = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def bind(self, addr):
            self.port = next(handed)

        def getsockname(self):
            return ("127.0.0.1", self.port)

    monkeypatch.setattr(fc.socket, "socket", Sock)
    assert fc.free_port(avoid={5001, 5002}) == 5003


def test_internal_ports_avoid_a_per_port_brands_own_ports(tmp_path, monkeypatch):
    """Windows hands out free ports in sequence: mediamtx's API or internal RTSP port used to land
    on --port + 1, VIVOTEK's channel 2, and the proxy then could not bind it (a test that failed
    4 times in 5 on one day)."""
    calls = []

    def free(host="127.0.0.1", avoid=frozenset()):
        calls.append(set(avoid))
        return 41000 + len(calls)

    class Proxy:
        def __init__(self, router, listen_host, ports, upstream):
            pass

        def start(self):
            return self

        def stop(self):
            pass

    port = fc.free_port()
    sup = make_supervisor(tmp_path, brand="vivotek", channels=2, listen="127.0.0.1", port=port,
                          control_port=fc.free_port(avoid={port, port + 1}))
    monkeypatch.setattr(fc, "free_port", free)
    monkeypatch.setattr(fc, "RtspProxy", Proxy)
    monkeypatch.setattr(fc, "mediamtx_version", lambda path: "test")
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    monkeypatch.setattr(sup.job, "popen", lambda cmd, **kw: subprocess.Popen(sleeper))
    monkeypatch.setattr(sup, "_wait_mediamtx", lambda *a, **k: None)
    try:
        sup.start()
    finally:
        sup.close()
    assert len(calls) == 2 and all({port, port + 1} <= avoid for avoid in calls), calls   # API, internal RTSP
    assert calls[1] >= {sup.api_port}


@pytest.mark.parametrize("argv", [["--stop", "cam1", "--start", "cam2"], ["--status", "--shutdown"],
                                  ["--start", "cam1", "--status"]])
def test_one_control_command_at_a_time(argv, capsys):
    """'--stop cam1 --start cam2' used to stop cam1 only, '--status --shutdown' only printed."""
    with pytest.raises(SystemExit) as e:
        fc.build_parser().parse_args(argv)
    assert e.value.code == 2 and "not allowed with argument" in capsys.readouterr().err


def test_start_takes_one_codec(capsys):
    """'--start cam2 --codec h264,h265' used to switch to h264 without a word.  Refused before
    any request: no instance runs on this port."""
    assert fc.main(["--start", "cam2", "--codec", "h264,h265", "--control-port", str(fc.free_port())]) == 2
    assert "--start switches to one codec, not h264,h265" in capsys.readouterr().err
    assert fc.main(["--start", "cam2", "--codec", "h265,h265", "--control-port", str(fc.free_port())]) == 2
    assert "one codec" not in capsys.readouterr().err        # one codec, twice: on to the (absent) instance


def test_a_second_instance_that_fails_leaves_the_first_ones_config(tmp_path, monkeypatch, control):
    """Started again on the same control port, the second instance fails and closes: it must not
    delete the running instance's mediamtx.yml in the shared run-<control port> folder."""
    _, port, _ = control                                    # the first instance holds the port
    monkeypatch.setattr(fc, "mediamtx_version", lambda path: "test")
    conf = tmp_path / "run" / "mediamtx.yml"
    conf.parent.mkdir()
    conf.write_text("the first instance's", encoding="utf-8")
    sup = make_supervisor(tmp_path, control_port=port)
    try:
        with pytest.raises(fc.FakeCamError, match="in use"):
            sup.start()
    finally:
        sup.close()
    assert conf.read_text(encoding="utf-8") == "the first instance's"


def test_a_mediamtx_that_cannot_run_is_a_clear_error(tmp_path):
    """--mediamtx naming a text file used to end in an OSError traceback (WinError 193)."""
    bogus = tmp_path / "mediamtx.txt"
    bogus.write_text("not a program")
    sup = make_supervisor(tmp_path, mediamtx=str(bogus), listen="127.0.0.1", port=fc.free_port(),
                          control_port=fc.free_port())
    try:
        with pytest.raises(fc.FakeCamError, match="cannot run"):
            sup.start()
    finally:
        sup.close()
    assert not (tmp_path / "run" / "mediamtx.yml").exists()            # its own config: gone


def test_a_program_without_the_execute_bit_is_no_windows_hiccup(monkeypatch):
    """Off Windows, a PermissionError used to be retried for 6 s and then reported as 'Windows
    refused to start'.  It is a file that cannot run: say so at once."""
    def refused(cmd, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(fc, "WINDOWS", False)
    monkeypatch.setattr(fc.subprocess, "Popen", refused)
    monkeypatch.setattr(fc.time, "sleep", lambda s: pytest.fail("retried"))
    with pytest.raises(fc.FakeCamError, match=r"cannot run mediamtx\.txt: .*Permission denied"):
        fc._ChildJob().popen(["mediamtx.txt", "x.yml"])


def test_the_startup_hint_names_another_control_port(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fc.signal, "signal", lambda *a: None)        # leave pytest's handlers alone
    monkeypatch.setattr(fc.Supervisor, "start", lambda self: None)
    monkeypatch.setattr(fc.Supervisor, "tick", lambda self: None)
    for port, hint in ((fc.DEFAULT_CONTROL_PORT, "python scripts/fake_cameras.py --stop cam1"),
                       (9981, "python scripts/fake_cameras.py --control-port 9981 --stop cam1")):
        cfg = fc.Settings(channels=1, control_port=port, listen="127.0.0.1", runtime_dir=str(tmp_path / "run"),
                          status_file=str(tmp_path / "s.json"))
        assert fc.run(cfg, duration=0.1) == 0
        out = capsys.readouterr().out
        assert hint in out and ("--control-port" in out) is (port != fc.DEFAULT_CONTROL_PORT), out


class _Proc:
    """A channel's FFmpeg as the supervisor sees it: running until exited() is called."""

    def __init__(self):
        self.returncode, self.killed, self.pid = None, False, 4242
        self.stdout, self.stderr = io.BytesIO(), io.BytesIO()

    def poll(self):
        return self.returncode

    def exited(self, code=1):
        self.returncode = code

    def terminate(self):
        self.killed = True
        self.returncode = -15

    kill = terminate

    def wait(self, timeout=None):
        return self.returncode


def test_a_stop_kills_the_ffmpeg_and_keeps_the_channel_down(tmp_path, monkeypatch):
    """Covered only end to end (no mediamtx on CI) until now: a stop must end the FFmpeg and
    leave the channel unwanted, or the next tick would start it again."""
    sup = make_supervisor(tmp_path, channels=2)
    ch = sup.channels[0]
    proc = ch.proc = _Proc()
    ch.wanted, ch.readers, ch.bitrate_kbps = True, 2, 800.0
    monkeypatch.setattr(sup, "_spawn", lambda c: c.cam_id != "cam1" or pytest.fail("cam1 was started again"))
    sup.stop_channel("cam1")
    assert proc.killed and ch.proc is None and not ch.wanted
    assert (ch.state, ch.readers, ch.bitrate_kbps) == ("stopped", 0, 0.0)
    sup.tick()


def test_a_dead_ffmpeg_is_restarted_with_back_off_and_its_frames_are_kept(tmp_path, monkeypatch):
    sup = make_supervisor(tmp_path, channels=1)
    ch = sup.channels[0]
    spawned = []                             # the real _spawn runs; only the process is a stand-in
    monkeypatch.setattr(sup.job, "popen", lambda cmd, **kw: spawned.append(cmd) or _Proc())
    monkeypatch.setattr(sup, "_poll_mediamtx", lambda: None)
    ch.wanted, ch.proc, ch.frames, ch.started_at = True, _Proc(), 120, time.time()
    ch.tail.append("Connection refused")
    ch.proc.exited(1)
    sup.tick()
    assert (ch.state, ch.restarts, ch.proc) == ("restarting", 1, None)
    assert ch.last_error == "FFmpeg exited with code 1: Connection refused" and ch.backoff > 0
    sup.tick()
    assert spawned == []                                 # not before the back-off
    ch.next_start = 0
    sup.tick()
    assert len(spawned) == 1 and ch.state == "starting" and ch.proc is not None
    ch.frames = 30
    assert ch.status("127.0.0.1", "")["frames_total"] == 150 and ch.status("127.0.0.1", "")["frames_sent"] == 30


def test_the_webcam_is_channel_13_of_the_demo(tmp_path):
    """configs/demo.yaml (the captain, 12/2): Warehouse_009's 12 videos, then the webcam."""
    files = tuple(f"Camera_{n:04d}.mp4" for n in range(12))
    sup = make_supervisor(tmp_path, channels=13, inputs=files + ("dshow:video=X",), codecs=("h264",),
                          names=tuple(f"W09-{n:02d}" for n in range(1, 13)) + ("Hardhat",))
    cam13 = sup.channels[12]
    assert (cam13.cam_id, cam13.spec.source, cam13.spec.codec, cam13.spec.name) == \
        ("cam13", "dshow:video=X", "h264", "cam13 Hardhat")
    assert cam13.server_paths["sub"].endswith("Streaming/Channels/1302")     # Hikvision channel 13, sub-stream
    assert [c.spec.source for c in sup.channels[:12]] == list(files)
    assert sup.channels[9].server_paths["sub"].endswith("Streaming/Channels/1002")


def _device_channel(tmp_path, monkeypatch):
    sup = make_supervisor(tmp_path, channels=1, inputs=("dshow:video=X",))
    spawned = []
    monkeypatch.setattr(sup.job, "popen", lambda cmd, **kw: spawned.append(cmd) or _Proc())
    monkeypatch.setattr(sup, "_poll_mediamtx", lambda: None)
    clock = [1000.0]
    monkeypatch.setattr(fc.time, "monotonic", lambda: clock[0])
    ch = sup.channels[0]
    ch.wanted, ch.next_start = True, 0.0
    sup.tick()                                   # spawns the FFmpeg
    assert len(spawned) == 1 and "dshow" in spawned[0] and "-stream_loop" not in spawned[0]
    return sup, ch, spawned, clock


def test_an_unplugged_webcam_that_ends_ffmpeg_is_reopened_by_name(tmp_path, monkeypatch):
    sup, ch, spawned, clock = _device_channel(tmp_path, monkeypatch)
    ch.started_at = time.time() - 60
    ch.proc.exited(0)                            # FFmpeg ends when the device is gone
    sup.tick()
    assert ch.state == "restarting" and ch.proc is None and ch.restarts == 1
    clock[0] += ch.backoff
    sup.tick()
    assert len(spawned) == 2 and spawned[1][spawned[1].index("-i") + 1] == "video=X"   # by name, not number


def test_a_webcam_ffmpeg_that_stops_sending_is_ended_and_restarted(tmp_path, monkeypatch):
    """When the device is pulled, FFmpeg may wait for frames instead of ending: the frame count
    (-progress, every second) stands still, and the channel must not stay dead."""
    sup, ch, spawned, clock = _device_channel(tmp_path, monkeypatch)
    proc = ch.proc
    for frames in (15, 30, 45):                  # sending: the count moves every second
        ch.frames = frames
        clock[0] += 1
        sup.tick()
    assert not proc.killed
    clock[0] += fc.DEVICE_STALL_S - 1            # unplugged: no new frame
    sup.tick()
    assert not proc.killed
    clock[0] += 1
    sup.tick()
    assert proc.killed                           # ended; the next tick sees the exit and backs off
    sup.tick()
    assert ch.state == "restarting" and "no new frame from the device" in ch.last_error
    clock[0] += ch.backoff
    sup.tick()
    assert len(spawned) == 2


def test_a_webcam_that_never_sends_a_frame_is_retried(tmp_path, monkeypatch):
    sup, ch, spawned, clock = _device_channel(tmp_path, monkeypatch)
    clock[0] += fc.DEVICE_STALL_S + 1            # opening a webcam takes a while: not yet
    sup.tick()
    assert not ch.proc.killed
    clock[0] += fc.DEVICE_FIRST_FRAME_S
    sup.tick()
    assert ch.proc.killed


def test_a_video_channel_with_a_still_frame_count_is_left_alone(tmp_path, monkeypatch):
    """Only device channels are watched: the eight demo videos keep their behaviour."""
    sup = make_supervisor(tmp_path, channels=1, inputs=("cam01.mp4",))
    monkeypatch.setattr(sup, "_poll_mediamtx", lambda: None)
    ch = sup.channels[0]
    ch.wanted, ch.proc = True, _Proc()
    monkeypatch.setattr(fc.time, "monotonic", lambda: 10_000.0)
    sup.tick()
    assert not ch.proc.killed


def test_readers_and_bitrate_come_from_the_mediamtx_api(tmp_path, monkeypatch):
    sup = make_supervisor(tmp_path, channels=1)
    ch = sup.channels[0]
    ch.wanted, ch.proc = True, _Proc()
    main, sub = ch.server_paths["main"], ch.server_paths["sub"]      # readers of both streams count
    answers = iter([{"items": [{"name": main, "ready": True, "readers": [{}]},
                               {"name": sub, "ready": True, "readers": [{}, {}], "inboundBytes": 1000}]},
                    {"items": [{"name": main, "ready": True, "readers": []},
                               {"name": sub, "ready": True, "readers": [{}], "inboundBytes": 126000}]}])
    clock = iter([100.0, 101.0])
    monkeypatch.setattr(sup, "api_get", lambda path: next(answers))
    monkeypatch.setattr(fc.time, "monotonic", lambda: next(clock))
    sup._poll_mediamtx()
    assert (ch.readers, ch.state, ch.ready) == (3, "sending", True)
    sup._poll_mediamtx()
    assert ch.readers == 1 and ch.bitrate_kbps == pytest.approx(1000.0)      # 125000 bytes in 1 s


def test_ffmpeg_errors_lose_the_publisher_login(tmp_path):
    """FFmpeg prints its output URL with the per-run publisher password when it cannot open it;
    the tail of its errors goes into last_error, which /status shows to any web page."""
    ch = make_supervisor(tmp_path, channels=1).channels[0]
    ch.log_path = tmp_path / "cam1.log"
    line = b"Error opening output file rtsp://fakecam-publisher:5ecret0123@127.0.0.1:8554/cam1_sub.\n"
    fc.Supervisor._read_stderr(ch, types.SimpleNamespace(stderr=io.BytesIO(line)))
    assert ch.tail[-1] == "Error opening output file rtsp://***@127.0.0.1:8554/cam1_sub."
    assert "5ecret0123" not in ch.log_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("reply", [
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 13\r\n\r\n<html></html>",   # not JSON
    b"GET /status HTTP/1.1\r\n\r\n",                     # not HTTP (a connection that reached itself)
])
def test_an_answer_that_is_not_fake_cameras_is_a_clear_error(reply, capsys):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    port = srv.getsockname()[1]

    def answer():
        for _ in range(2):
            conn, _ = srv.accept()
            conn.recv(4096)
            conn.sendall(reply)
            conn.close()

    t = threading.Thread(target=answer, daemon=True)
    t.start()
    try:
        with pytest.raises(fc.FakeCamError, match="is not fake_cameras"):
            fc.control_request(port, "GET", "/status", timeout=5)
        assert fc.main(["--status", "--control-port", str(port)]) == 2
        assert "is not fake_cameras" in capsys.readouterr().err
    finally:
        t.join(5)
        srv.close()


def test_an_ffmpeg_that_cannot_run_is_a_clear_error(tmp_path, capsys):
    """--ffmpeg naming a text file used to end in an OSError traceback (WinError 193)."""
    bogus = tmp_path / "ffmpeg.txt"
    bogus.write_text("not a program")
    with pytest.raises(fc.FakeCamError, match="cannot run"):
        fc.ffmpeg_encoders(bogus)
    assert fc.main(["--ffmpeg", str(bogus), "--mediamtx", str(bogus), "--run-dir", str(tmp_path / "run")]) == 2
    err = capsys.readouterr().err
    assert "fake_cameras: cannot run" in err and "Traceback" not in err


# ---------------------------------------------------------------------------
# End to end with mediamtx and FFmpeg (skipped when they are missing)

def _tool(name):
    try:
        return str(fc.find_tool(name))
    except fc.FakeCamError:
        return None


FFMPEG, MEDIAMTX = _tool("ffmpeg"), _tool("mediamtx")
needs_binaries = pytest.mark.skipif(not (FFMPEG and MEDIAMTX), reason="ffmpeg and mediamtx are needed")


class Running:
    def __init__(self, tmp_path, *args):
        self.control = fc.free_port()
        self.port = fc.free_port()
        self.status_file = tmp_path / "status.json"
        cmd = [sys.executable, str(ROOT / "scripts" / "fake_cameras.py"), "--ffmpeg", FFMPEG, "--mediamtx", MEDIAMTX,
               "--port", str(self.port), "--control-port", str(self.control), "--tcp-only", "--size", "320x180",
               "--listen", "127.0.0.1",          # nothing open to the network, no firewall prompt
               "--status-file", str(tmp_path / "status.json"), "--run-dir", str(tmp_path / "run"),
               "--duration", "120", *args]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def status(self):
        return fc.control_request(self.control, "GET", "/status", timeout=3)

    def wait(self, pred, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            assert self.proc.poll() is None, self.proc.stdout.read()
            if not self.status_file.exists():    # not before the instance holds its control port
                time.sleep(0.2)
                continue
            try:
                st = self.status()
                if pred(st):
                    return st
            except fc.FakeCamError:
                pass
            time.sleep(0.3)
        raise AssertionError("timed out")

    def close(self):
        if self.proc.poll() is None:
            try:
                fc.control_request(self.control, "POST", "/shutdown", timeout=5)
                self.proc.wait(20)
            except (fc.FakeCamError, subprocess.TimeoutExpired):
                self.proc.kill()


def read_frame(url, seconds=10):
    import cv2
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
    try:
        end = time.monotonic() + seconds
        while cap.isOpened() and time.monotonic() < end:
            ok, frame = cap.read()
            if ok:
                return frame
        return None
    finally:
        cap.release()


@needs_binaries
def test_dahua_through_the_proxy_with_login_stop_and_start(tmp_path):
    run = Running(tmp_path, "--brand", "dahua", "--channels", "2", "--codec", "h264,h265",
                  "--user", "admin", "--password", "pa&ss")
    try:
        run.wait(lambda st: all(c["sending"] for c in st["channels"]))
        url = f"rtsp://admin:pa%26ss@127.0.0.1:{run.port}/cam/realmonitor?channel=2&subtype=1"
        frame = read_frame(url)
        assert frame is not None and frame.shape[:2] == (180, 320)
        assert read_frame(url.replace("pa%26ss", "wrong"), 3) is None
        fc.control_request(run.control, "POST", "/channels/cam2/stop")
        st = run.wait(lambda st: st["channels"][1]["state"] == "stopped")
        assert st["channels"][0]["sending"] and read_frame(url, 3) is None
        fc.control_request(run.control, "POST", "/channels/cam2/start")
        run.wait(lambda st: st["channels"][1]["sending"])
        assert read_frame(url) is not None
    finally:
        run.close()


@needs_binaries
def test_copy_mode_and_reader_count(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    run = Running(tmp_path, "--brand", "hikvision", "--channels", "1", "--codec", "h265", "--mode", "copy",
                  "--loop-seconds", "3")
    try:
        run.wait(lambda st: st["channels"][0]["sending"], timeout=120)
        import cv2
        cap = cv2.VideoCapture(f"rtsp://127.0.0.1:{run.port}/Streaming/Channels/102", cv2.CAP_FFMPEG)
        try:
            assert cap.read()[0]
            st = run.wait(lambda st: st["channels"][0]["readers"] == 1, timeout=10)
            assert st["channels"][0]["frames_sent"] > 0 and st["mode"] == "copy"
        finally:
            cap.release()
        time.sleep(5)       # past the end of the 3 s loop: the stream keeps going
        assert run.status()["channels"][0]["sending"]
    finally:
        run.close()


def _status_file(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):       # being replaced right now
        return None


@needs_binaries
def test_status_file_bitrate_and_restart_after_ffmpeg_dies(tmp_path):
    """What C16 reads: the status file keeps being rewritten, the bit rate is measured, and a
    channel whose FFmpeg dies is restarted with its frame total carried over."""
    run = Running(tmp_path, "--brand", "hikvision", "--channels", "1", "--codec", "h264")
    try:
        st = run.wait(lambda st: st["channels"][0]["sending"] and st["channels"][0]["bitrate_kbps"] > 0)
        f = tmp_path / "status.json"
        first = (_status_file(f) or {}).get("updated_unix", 0)
        run.wait(lambda st: ((_status_file(f) or {}).get("updated_unix") or 0) > first, timeout=10)
        before = st["channels"][0]
        os.kill(before["pid"], signal.SIGTERM)          # Windows: TerminateProcess
        st = run.wait(lambda st: st["channels"][0]["restarts"] == 1 and st["channels"][0]["sending"], timeout=60)
        after = st["channels"][0]
        assert after["last_error"] and after["pid"] != before["pid"]
        # FFmpeg reports its frame count once a second: wait for the new run's first report.
        # frames_total - frames_sent is what earlier runs sent: at least what the killed one had.
        c = run.wait(lambda st: st["channels"][0]["frames_sent"] > 0, timeout=10)["channels"][0]
        assert c["frames_total"] - c["frames_sent"] >= before["frames_total"]
    finally:
        run.close()


@needs_binaries
def test_shutdown_during_the_pre_encode_stops_at_once_and_cleanly(tmp_path, monkeypatch):
    """A stop request used to let every queued encode run to the end, then exit with an error."""
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))      # an empty cache: it must encode
    # 10-minute loops: the encodes take far longer than the test may, so an encoder that is not
    # stopped, or one that starts after the stop, makes the wait time out
    run = Running(tmp_path, "--brand", "hikvision", "--channels", "6", "--codec", "h265", "--mode", "copy",
                  "--loop-seconds", "600")
    try:
        run.wait(lambda st: True, timeout=60)                        # the control API answers
        time.sleep(1.0)                                              # the encoders are running
        t0 = time.monotonic()
        fc.control_request(run.control, "POST", "/shutdown", timeout=5)
        code = run.proc.wait(20)
        assert code == 0 and time.monotonic() - t0 < 10
        assert "stopped before the cameras started" in run.proc.stdout.read()
        assert not list((tmp_path / "work" / "fake_cameras" / "cache").glob("*.part.mkv"))
    finally:
        run.close()


@needs_binaries
def test_a_stop_during_a_copy_mode_codec_switch_acts_at_once_and_wins(tmp_path, monkeypatch):
    """A switch pre-encodes outside the main lock.  A stop that arrives meanwhile answers at
    once, ends the encode, and is not undone when the switch returns."""
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    run = Running(tmp_path, "--brand", "hikvision", "--channels", "1", "--codec", "h264", "--mode", "copy",
                  "--loop-seconds", "600")        # an encode far longer than this test
    try:
        run.wait(lambda st: st["channels"][0]["sending"], timeout=600)
        result = {}

        def switch():
            result["answer"] = fc.control_request(run.control, "POST", "/channels/cam1/start",
                                                  {"codec": "h265"}, timeout=300)

        t = threading.Thread(target=switch)
        t.start()
        time.sleep(1.0)
        assert t.is_alive()                                          # the switch is encoding
        t0 = time.monotonic()
        assert run.status()["channels"][0]["state"] == "starting"    # the status answers during it
        stopped = fc.control_request(run.control, "POST", "/channels/cam1/stop", timeout=30)["channel"]
        assert stopped["state"] == "stopped" and time.monotonic() - t0 < 5
        t.join(30)
        assert not t.is_alive() and result["answer"]["channel"]["state"] == "stopped"
        time.sleep(2)
        c = run.status()["channels"][0]
        assert c["state"] == "stopped" and c["pid"] is None and c["codec"] == "h265"
    finally:
        run.close()


@needs_binaries
def test_xmeye_login_in_the_path_through_the_proxy(tmp_path):
    """XMEye readers put the user and password in the path; the proxy checks them and logs in to
    mediamtx for the reader.  The status never shows the password."""
    run = Running(tmp_path, "--brand", "xmeye", "--channels", "1", "--user", "admin", "--password", "pa&ss")
    try:
        st = run.wait(lambda st: st["channels"][0]["sending"])
        assert "pa&ss" not in json.dumps(st) and "password=***" in st["channels"][0]["url_sub"]
        url = f"rtsp://127.0.0.1:{run.port}/user=admin&password=pa%26ss&channel=1&stream=1.sdp"
        frame = read_frame(url)
        assert frame is not None and frame.shape[:2] == (180, 320)
        assert read_frame(url.replace("pa%26ss", "wrong"), 3) is None
    finally:
        run.close()


@needs_binaries
def test_vivotek_channel_two_on_the_next_port(tmp_path):
    run = Running(tmp_path, "--brand", "vivotek", "--channels", "2", "--codec", "h265")
    try:
        st = run.wait(lambda st: all(c["sending"] for c in st["channels"]))
        assert st["rtsp_ports"] == [run.port, run.port + 1]
        assert read_frame(f"rtsp://127.0.0.1:{run.port + 1}/live2.sdp") is not None
        assert read_frame(f"rtsp://127.0.0.1:{run.port}/live.sdp") is not None
    finally:
        run.close()


# ---------------------------------------------------------------------------
# The demo's camsim settings (configs/demo.yaml, the captain, 12/2)

def _camsim_args(text: str) -> list[str]:
    return re.search(r'set "CAMSIM_ARGS=([^"]+)"', text).group(1).split()


def _flag(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def test_the_camsim_example_and_the_checklist_give_laptop_1_the_demos_13_cameras():
    """Channels 1-12 are the 12 videos of Warehouse_009 in name order (W09-01 ... W09-12), channel 13 the webcam (Hardhat):
    the names and order of configs/demo.yaml."""
    example = _camsim_args((ROOT / "tools" / "camsim" / "camsim.env.cmd.example").read_text(encoding="utf-8"))
    a = fc.build_parser().parse_args(example)
    assert a.channels == 13 and a.codec == ("h264",)
    assert a.names.split(",") == [f"W09-{n:02d}" for n in range(1, 13)] + ["Hardhat"]
    assert a.input[-1] == "webcam" and len(a.input) == 2
    for doc in ("DEMO_CHECKLIST.md", "DEMO_CHECKLIST.zh-TW.md"):
        listed = _camsim_args((ROOT / "docs" / doc).read_text(encoding="utf-8"))
        for key in ("--channels", "--codec", "--names"):
            assert _flag(listed, key) == _flag(example, key), (doc, key)
        assert listed[-2:] == ["--input", "webcam"], doc


def test_a_webcam_channel_can_have_its_own_size(tmp_path):
    """--webcam-size: the door check (12/19 demo) gets 1280 x 720 from the webcam, the videos stay at --size."""
    files = []
    for n in range(2):
        f = tmp_path / f"Camera_{n:04d}.mp4"
        f.write_bytes(b"")
        files.append(str(f))
    common = dict(channels=3, inputs=tuple(files + ["dshow:video=X"]), runtime_dir=str(tmp_path / "run"),
                  status_file=str(tmp_path / "s.json"))
    sizes = [(c.spec.width, c.spec.height) for c in fc.Supervisor(fc.Settings(webcam_size=(1280, 720), **common)).channels]
    assert sizes == [(640, 360), (640, 360), (1280, 720)]
    sizes = [(c.spec.width, c.spec.height) for c in fc.Supervisor(fc.Settings(**common)).channels]
    assert sizes == [(640, 360)] * 3

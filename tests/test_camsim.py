"""C16 (#46): the streaming screen of demo laptop 1 (tools/camsim/camsim.py).

The pushing itself is B2's scripts/fake_cameras.py and is not tested here.  These run the screen's own logic against a
stand-in for fake_cameras' control API: the numbers it shows, the buttons, laptop 2 going away and coming back, and
that closing the window ends everything.  What they cannot show (8 real streams, mediamtx, FFmpeg, Task Manager
afterwards) is in the PR report.
"""
from __future__ import annotations

import importlib.util
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CAMSIM_DIR = ROOT / "tools" / "camsim"
spec = importlib.util.spec_from_file_location("camsim", CAMSIM_DIR / "camsim.py")
camsim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(camsim)


def channel(i: int, sending=True, readers=0, kbps=900.0, codec="h264", state=None) -> dict:
    return {"id": f"cam{i}", "channel": i, "name": f"Cam {i}", "codec": codec, "state": state or ("sending" if sending else "stopped"),
            "sending": sending, "readers": readers, "frames_total": 100 * i, "frames_sent": 100 * i, "fps": 15.0,
            "bitrate_kbps": kbps, "url_main": f"rtsp://192.0.2.1:8554/Streaming/Channels/{i}01",
            "url_sub": f"rtsp://192.0.2.1:8554/Streaming/Channels/{i}02", "last_error": None}


def status(chans) -> dict:
    return {"schema": 1, "running": True, "host": "192.0.2.1", "lan_hosts": ["192.0.2.1"], "channels": chans}


def session(host: str, cam: int = 1, state: str = "read") -> dict:
    return {"state": state, "remoteAddr": f"{host}:50001", "path": f"Streaming/Channels/{cam}02"}


class FakeControl:
    def __init__(self):
        self.chans = [channel(i) for i in range(1, 9)]
        self.sessions_: list[dict] = []
        self.calls: list[tuple] = []
        self.down = False

    def status(self):
        if self.down:
            raise OSError("down")
        return status(self.chans)

    def sessions(self):
        return list(self.sessions_)

    def channel(self, cam, action):
        if not re.fullmatch(r"[\w-]{1,16}", cam):
            raise ValueError("bad")
        self.calls.append((cam, action))
        for c in self.chans:
            if c["id"] == cam:
                c["sending"] = action == "start"
                c["state"] = "sending" if action == "start" else "stopped"
        return {"ok": True}

    def shutdown(self):
        self.calls.append(("shutdown",))


class NoThumbs:
    available = False
    jpeg: dict = {}

    def follow(self, *a):
        pass

    def stop(self):
        self.calls = getattr(self, "calls", 0) + 1


# ---- the numbers on the screen ----

def test_summary_counts_live_streams_bandwidth_and_receivers():
    chans = [channel(i) for i in range(1, 9)]
    chans[2] = channel(3, sending=False)                              # unplugged
    s = camsim.summarize(status(chans), [session("198.51.100.2", 1), session("198.51.100.2", 2), session("198.51.100.9", 2)])
    assert s["streams_total"] == 8 and s["streams_live"] == 7
    assert s["bitrate_kbps"] == 7 * 900.0                              # an unplugged stream sends nothing
    assert s["receiver_hosts"] == ["198.51.100.2", "198.51.100.9"] and s["receivers_connected"] is True
    by_id = {c["id"]: c for c in s["cams"]}
    assert by_id["cam1"]["receivers"] == 1 and by_id["cam2"]["receivers"] == 2 and by_id["cam4"]["receivers"] == 0
    off = by_id["cam3"]
    assert off["live"] is False and off["bitrate_kbps"] == 0.0 and off["receivers"] == 0


def test_the_screens_own_thumbnail_readers_are_never_counted_as_receivers():
    """The thumbnails are read from this PC: through loopback, and even through this PC's own LAN address (what the
    status prints for other PCs) they must not count.  This was a real mistake: the screen said "laptop 2 connected"
    with no laptop 2."""
    own = [session("127.0.0.1", 1), session("::1", 2), session("192.0.2.1", 3)]
    s = camsim.summarize(status([channel(1), channel(2), channel(3)]), own)
    assert s["receivers_connected"] is False and s["receiver_hosts"] == [] and [c["receivers"] for c in s["cams"]] == [0, 0, 0]
    one_real = camsim.summarize(status([channel(1), channel(2)]), own + [session("192.0.2.2", 2)])
    assert one_real["receiver_hosts"] == ["192.0.2.2"] and [c["receivers"] for c in one_real["cams"]] == [0, 1]


def test_thumbnails_are_read_over_loopback():
    assert camsim.loopback_url("rtsp://192.0.2.1:8554/Streaming/Channels/102") == "rtsp://127.0.0.1:8554/Streaming/Channels/102"
    assert camsim.loopback_url("rtsp://192.0.2.1:8554/a/b?x=1", "u", "p@ss") == "rtsp://u:p%40ss@127.0.0.1:8554/a/b?x=1"
    assert camsim.loopback_url(None) is None


def test_remote_hosts_ignores_this_pc_and_non_readers():
    sessions = [{"state": "read", "remoteAddr": "192.0.2.2:1"}, {"state": "publish", "remoteAddr": "198.51.100.9:1"},
                {"state": "read", "remoteAddr": "127.0.0.1:2"}, {"state": "read", "remoteAddr": "[::1]:3"},
                {"state": "read", "remoteAddr": "192.0.2.2:4"}, {"state": "read"}]
    assert camsim.remote_hosts(sessions) == {"192.0.2.2"}
    assert camsim.remote_hosts(sessions, {"192.0.2.2"}) == set()


def test_only_stream_side_numbers_are_shown_nothing_about_the_chip():
    s = camsim.summarize(status([channel(1)]), [])
    page = (CAMSIM_DIR / "index.html").read_text(encoding="utf-8")
    text = json.dumps(s) + page
    for word in ("hailo", "ugen", "latency", "watt", "power", "temperature", "map50", "chip"):
        assert word not in text.lower(), word
    assert set(s["cams"][0]) == {"id", "name", "codec", "live", "state", "frames", "bitrate_kbps", "receivers", "error"}


# ---- laptop 2 going away and coming back ----

def test_laptop_2_waiting_connected_lost_and_connected_again():
    ctl = FakeControl()
    app = camsim.Camsim(ctl, NoThumbs())
    assert app.poll()["laptop2"] == "waiting"
    ctl.sessions_ = [session("198.51.100.2")]
    assert app.poll()["laptop2"] == "connected"
    ctl.sessions_ = []                                                   # the cable between the two is pulled
    lost = app.poll()
    assert lost["laptop2"] == "lost" and lost["laptop2_lost_s"] is not None
    ctl.sessions_ = [session("198.51.100.2")]                                # and plugged back in
    again = app.poll()
    assert again["laptop2"] == "connected" and again["laptop2_lost_s"] is None


def test_a_streaming_program_that_does_not_answer_shows_an_error_not_a_crash():
    ctl = FakeControl()
    app = camsim.Camsim(ctl, NoThumbs())
    app.poll()
    ctl.down = True
    s = app.poll()
    assert s["error"] == "OSError" and s["running"] is False and len(s["cams"]) == 8      # the last tiles stay


# ---- closing the window ends everything ----

def test_a_closed_window_shuts_the_cameras_down_and_ends_the_loop():
    ctl = FakeControl()
    quit_called = threading.Event()
    app = camsim.Camsim(ctl, NoThumbs(), silence_s=0.4, on_quit=quit_called.set)
    assert app.window_closed() is False                                 # not before the window has ever reported
    app.heartbeat()
    t = threading.Thread(target=app.run_loop, daemon=True)
    t.start()
    assert quit_called.wait(6.0), "the loop did not end after the window went silent"
    assert ("shutdown",) in ctl.calls
    t.join(2)


def test_stop_all_ends_the_loop_at_once():
    ctl = FakeControl()
    done = threading.Event()
    app = camsim.Camsim(ctl, NoThumbs(), on_quit=done.set)
    t = threading.Thread(target=app.run_loop, daemon=True)
    t.start()
    app.request_quit()
    assert done.wait(5.0) and ("shutdown",) in ctl.calls


# ---- the page and its buttons over real HTTP ----

@pytest.fixture()
def served():
    ctl = FakeControl()
    app = camsim.Camsim(ctl, NoThumbs())
    app.poll()
    srv = camsim.make_server(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield app, ctl, base
    srv.shutdown()
    srv.server_close()


def call(url, method="GET", headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_the_page_and_the_status_are_served_and_the_status_counts_as_a_heartbeat(served):
    app, ctl, base = served
    code, body = call(base + "/")
    assert code == 200 and b"X-Camsim" in body and b"/api/camsim/status" in body
    assert app.ever_seen is False
    code, body = call(base + "/api/camsim/status")
    s = json.loads(body)
    assert code == 200 and s["streams_total"] == 8 and app.ever_seen is True
    assert call(base + "/thumb/cam1.jpg")[0] == 404                       # no OpenCV here: no picture, not an error page
    assert call(base + "/thumb/..%2f..%2fetc.jpg")[0] == 404 and call(base + "/nope")[0] == 404


def test_unplug_and_reconnect_buttons_reach_the_cameras_and_need_the_header(served):
    app, ctl, base = served
    assert call(base + "/api/camsim/cam3/stop", "POST")[0] == 403         # a web page on another site cannot send the header
    assert ctl.calls == []
    assert call(base + "/api/camsim/cam3/stop", "POST", {"X-Camsim": "1"})[0] == 200
    assert ctl.calls == [("cam3", "stop")]
    s = json.loads(call(base + "/api/camsim/status")[1])
    assert next(c for c in s["cams"] if c["id"] == "cam3")["live"] is False and s["streams_live"] == 7
    assert call(base + "/api/camsim/cam3/start", "POST", {"X-Camsim": "1"})[0] == 200
    assert json.loads(call(base + "/api/camsim/status")[1])["streams_live"] == 8
    assert call(base + "/api/camsim/cam3/explode", "POST", {"X-Camsim": "1"})[0] == 404
    assert call(base + "/api/camsim/cam%203/stop", "POST", {"X-Camsim": "1"})[0] == 404


def test_quit_endpoint_and_other_host_names_are_refused(served):
    app, ctl, base = served
    assert call(base + "/api/camsim/quit", "POST")[0] == 403 and not app.quit.is_set()
    assert call(base + "/api/camsim/quit", "POST", {"X-Camsim": "1"})[0] == 200 and app.quit.is_set()
    code, _ = call(base + "/api/camsim/status", headers={"Host": "evil.example:80"})     # DNS rebinding
    assert code == 421


# ---- launching ----

def test_fake_cameras_is_started_with_the_settings_and_the_control_port(monkeypatch):
    seen = {}
    monkeypatch.setattr(camsim.subprocess, "Popen", lambda cmd, **kw: seen.update(cmd=cmd, kw=kw) or object())
    args = camsim.argparse.Namespace(channels=8, brand="hikvision", control_port=9981, mode="live", codec="h264,h265",
                                     names="Gate,Dock", input=["a.mp4", "b.mp4"], user="", password="")
    camsim.start_fake_cameras(args, ["--fps", "10"])
    cmd = seen["cmd"]
    assert cmd[0] == camsim.sys.executable and cmd[1].endswith("fake_cameras.py")
    for pair in (("--channels", "8"), ("--control-port", "9981"), ("--codec", "h264,h265"), ("--names", "Gate,Dock"), ("--fps", "10")):
        assert cmd[cmd.index(pair[0]) + 1] == pair[1]
    assert cmd.count("--input") == 2 and "shell" not in seen["kw"] and "--user" not in cmd


def test_control_client_refuses_odd_channel_names_and_sends_the_header(monkeypatch):
    c = camsim.Control(9980)
    with pytest.raises(ValueError):
        c.channel("cam1/../../shutdown", "stop")
    with pytest.raises(ValueError):
        c.channel("cam1", "format")
    sent = {}

    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_open(req, timeout):
        sent["headers"] = dict(req.header_items())
        sent["url"] = req.full_url
        return R()

    monkeypatch.setattr(camsim.urllib.request, "urlopen", fake_open)
    c.channel("cam2", "stop")
    assert sent["url"].endswith("/channels/cam2/stop") and sent["headers"].get("X-fake-cameras") == "1"
    assert sent["url"].startswith("http://127.0.0.1:")


def test_the_shortcut_runs_the_windowless_python_and_is_ascii():
    text = (CAMSIM_DIR / "start_camsim.cmd").read_text(encoding="ascii")
    assert "pythonw.exe" in text and "tools\\camsim\\camsim.py" in text


# ---- closing the window, for real browsers (review of C16: a covered window slows the page's timers) ----

def test_the_page_tells_the_program_when_it_closes_and_a_covered_window_is_not_a_closed_one():
    ctl = FakeControl()
    app = camsim.Camsim(ctl, NoThumbs(), silence_s=30.0, closing_grace_s=0.3)
    app.heartbeat()
    time.sleep(0.5)
    assert app.window_closed() is False                    # a minimized window reports rarely: silence for a while is fine
    app.closing()                                          # pagehide
    assert app.window_closed() is False                    # not yet: a reload reports in within the grace time
    app.heartbeat()                                        # the reloaded page
    time.sleep(0.5)
    assert app.window_closed() is False and app.closing_at is None
    app.closing()
    time.sleep(0.5)
    assert app.window_closed() is True                     # nothing came after the beacon: the window is gone


def test_a_window_that_never_came_up_ends_the_program_after_the_first_contact_deadline():
    app = camsim.Camsim(FakeControl(), NoThumbs(), first_contact_s=0.2)
    assert app.window_closed() is False
    time.sleep(0.4)
    assert app.window_closed() is True
    assert camsim.Camsim(FakeControl(), NoThumbs()).window_closed() is False          # --no-window: no deadline


def test_the_beacon_needs_this_runs_token(served):
    app, ctl, base = served
    app.closing_grace_s = 0.0
    app.heartbeat()
    assert call(base + "/api/camsim/closing?t=wrong", "POST")[0] == 204 and app.closing_at is None      # another page cannot close it
    assert call(base + f"/api/camsim/closing?t={app.token}", "POST")[0] == 204 and app.closing_at is not None
    page = call(base + "/")[1].decode("utf-8")
    assert app.token in page and "__TOKEN__" not in page and "pagehide" in page


def test_the_shutdown_of_the_cameras_comes_before_waiting_for_the_thumbnail_readers():
    order = []

    class Slow(NoThumbs):
        def stop(self):
            order.append("thumbs")

    ctl = FakeControl()
    ctl.shutdown = lambda: order.append("cameras")
    app = camsim.Camsim(ctl, Slow())
    app.request_quit()
    app.run_loop()
    assert order == ["cameras", "thumbs"]


def test_a_failed_session_list_keeps_the_last_one_so_laptop_2_does_not_look_gone():
    ctl = FakeControl()
    app = camsim.Camsim(ctl, NoThumbs())
    ctl.sessions_ = [session("198.51.100.2")]
    assert app.poll()["laptop2"] == "connected"
    ctl.sessions = lambda: (_ for _ in ()).throw(OSError("mediamtx hiccup"))
    assert app.poll()["laptop2"] == "connected"


def test_the_shortcut_does_not_leave_a_console_window_open():
    text = (CAMSIM_DIR / "start_camsim.cmd").read_text(encoding="ascii")
    assert 'start "" "%CAMSIM_PYTHON%"' in text and text.rstrip().endswith("exit /b 0")


# ---- a second camsim must not take the page, and must not stop the first one's cameras ----

def test_the_page_port_cannot_be_bound_twice():
    # Windows lets a second socket bind a listening port when SO_REUSEADDR is set; PageServer does not set it there
    first = camsim.make_server(None, 0)
    try:
        port = first.server_address[1]
        with pytest.raises(OSError):
            camsim.make_server(None, port)
    finally:
        first.server_close()


def test_a_second_camsim_leaves_at_once_and_never_starts_or_stops_any_cameras(monkeypatch, capsys):
    first = camsim.make_server(None, 0)
    try:
        def boom(*a, **k):
            raise AssertionError("the cameras must not be touched")

        monkeypatch.setattr(camsim, "start_fake_cameras", boom)
        monkeypatch.setattr(camsim.Control, "shutdown", boom)
        opened = []
        monkeypatch.setattr(camsim, "open_window", lambda url: opened.append(url))
        assert camsim.main(["--port", str(first.server_address[1])]) == 0
        assert opened == [f"http://127.0.0.1:{first.server_address[1]}/"]      # the running camsim's window is opened again
        assert "already" in capsys.readouterr().out
    finally:
        first.server_close()


def test_no_ip_address_but_loopback_and_the_documentation_ranges_is_in_the_laptop_files():
    import ipaddress
    root = Path(__file__).resolve().parent.parent
    nets = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "0.0.0.0/32")]
    files = [root / "docs" / "DEMO_LAPTOPS.md", root / "tests" / "test_camsim.py", *sorted(p for p in (root / "tools" / "camsim").glob("*") if p.is_file())]
    for f in files:
        for m in re.finditer(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])", f.read_text(encoding="utf-8", errors="replace")):
            try:
                ip = ipaddress.ip_address(m.group(1))
            except ValueError:
                continue
            assert any(ip in n for n in nets), f"{f.name}: {ip}"


def test_a_page_that_stops_reporting_does_not_end_the_cameras():
    # 12/2: a hidden page is slowed, then frozen by the browser; its silence must not stop the 13 streams
    ctl = FakeControl()
    app = camsim.Camsim(ctl, NoThumbs())
    assert camsim.SILENCE_S is None
    app.heartbeat()
    app.last_seen -= 3 * 3600                              # three hours without a report
    assert app.window_closed() is False
    app.closing()                                          # but a window that really closes still ends everything
    app.closing_at -= 60
    assert app.window_closed() is True

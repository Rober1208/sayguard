"""Demo laptop 1: the streaming screen (C16, #46).

Starts B2's scripts/fake_cameras.py (mediamtx plus one FFmpeg per camera: the pushing is not written again here)
and shows, in one window, what is going out: a tile for every camera with its picture, a red LIVE dot, the codec, the
frames sent, the bit rate and how many receivers read it, once a second; a summary on top (how many streams, the total
bandwidth, whether laptop 2 is connected); and for each tile an Unplug and a Reconnect button, which stop and start that
camera so SayGuard on laptop 2 shows the offline alert and then picks the camera up again.

    python tools/camsim/camsim.py                 (or double-click tools\\camsim\\start_camsim.cmd)
    python tools/camsim/camsim.py --channels 8 --names "Gate,Dock,Office,Yard,Shop,Lobby,Gym,Roof" --input clip1.mp4

Closing the window ends everything: when the page unloads it sends a beacon and, if it has not reported in again within
6 s, the fake cameras are shut down and this program exits.  A window that is only hidden or silent does not end it (a hidden page is frozen by the browser, so
silence cannot tell it from a closed one).  A window that never came up (90 s) ends it; the Stop all button does it at once,
and `python scripts/fake_cameras.py --shutdown` collects what an Edge killed from outside leaves behind.
Only stream-side numbers are shown (bit rate, frames, receivers). Nothing about the chip: measured chip numbers stay
out of anything shown to others (AGENTS.md section 8, item 9).

The page is served on 127.0.0.1 only.  The thumbnails are read with OpenCV from each camera's RTSP sub-stream
(pip install opencv-python-headless); without it the tiles show no picture but everything else works.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FAKE_CAMERAS = ROOT / "scripts" / "fake_cameras.py"
PAGE_PORT = 9990
CONTROL_PORT = 9980
SILENCE_S = None                # no report from the page for this long: the window is gone.  OFF: a browser slows the timers of a
                                # window that is minimized, covered or on a switched-off screen, then freezes the page for good, so
                                # silence cannot tell "closed" from "hidden" (13 streams stopped after about 17 minutes, 12/2).
                                # A closed window is told by pagehide (below), and "Stop all" and --shutdown still end it.
CLOSING_GRACE_S = 6.0           # the page said it is closing (pagehide) and has not reported in again since: closed
FIRST_CONTACT_S = 90.0          # a window was opened and has not reported in once: it never came up
CONTROL_HEADER = "X-Fake-Cameras"
LOOPBACK = ("127.0.0.1", "::1", "localhost")


# ----------------------------------------------------------------------------------------- talking to fake_cameras
class Control:
    """B2's control API (docs/CAMERAS.md section 7), on 127.0.0.1."""

    def __init__(self, port: int = CONTROL_PORT, timeout: float = 5.0):
        self.base = f"http://127.0.0.1:{port}"
        self.timeout = timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict | list:
        data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={CONTROL_HEADER: "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")

    def status(self) -> dict:
        return self._call("GET", "/status")

    def sessions(self) -> list[dict]:
        out = self._call("GET", "/mediamtx/rtspsessions")
        items = out.get("items") if isinstance(out, dict) else out
        return [s for s in items or [] if isinstance(s, dict)]

    def channel(self, cam: str, action: str) -> dict:
        if not re.fullmatch(r"[\w-]{1,16}", cam) or action not in ("start", "stop"):
            raise ValueError("bad channel or action")
        return self._call("POST", f"/channels/{cam}/{action}")

    def shutdown(self) -> None:
        try:
            self._call("POST", "/shutdown")
        except (OSError, ValueError):
            pass


def _host_of(addr: str) -> str:
    return addr.rsplit(":", 1)[0].strip("[]") if addr else ""


def remote_hosts(sessions: list[dict], own: set[str] | frozenset = frozenset()) -> set[str]:
    """The hosts other than this PC that read a stream (mediamtx's RTSP sessions).  `own` holds this PC's own addresses
    (fake_cameras' lan_hosts): this program's thumbnails are read from this PC, so they must never count."""
    hosts = set()
    for s in sessions:
        if s.get("state") not in (None, "read"):
            continue
        host = _host_of(str(s.get("remoteAddr") or ""))
        if host and host not in LOOPBACK and not host.startswith("127.") and host not in own:
            hosts.add(host)
    return hosts


def _path_of(url: str | None) -> str:
    """The RTSP path of a stream URL, as mediamtx names it in a session: no scheme, host or leading slash."""
    return urllib.parse.urlsplit(url).path.lstrip("/") if url else ""


def summarize(status: dict, sessions: list[dict]) -> dict:
    """What the page shows.  Stream-side numbers only.  A receiver is a reader that is not on this PC: this program's own
    thumbnail readers are on this PC and never count."""
    own = set(status.get("lan_hosts") or []) | {str(status.get("host") or "")}
    remote = [s for s in sessions if s.get("state") in (None, "read")
              and _host_of(str(s.get("remoteAddr") or "")) in remote_hosts([s], own)]
    cams = []
    for c in status.get("channels", []):
        sending = bool(c.get("sending"))
        paths = {_path_of(c.get("url_main")), _path_of(c.get("url_sub"))} - {""}
        who = {_host_of(str(s.get("remoteAddr") or "")) for s in remote if str(s.get("path") or "").lstrip("/") in paths}
        cams.append({
            "id": c.get("id"), "name": c.get("name"), "codec": str(c.get("codec") or "").upper(),
            "live": sending, "state": c.get("state"),
            "frames": c.get("frames_total", 0), "bitrate_kbps": c.get("bitrate_kbps", 0.0) if sending else 0.0,
            "receivers": len(who) if sending else 0,
            "error": c.get("last_error"),
        })
    live = [c for c in cams if c["live"]]
    hosts = remote_hosts(sessions, own)
    return {
        "running": bool(status.get("running", True)),
        "time": time.time(),
        "streams_total": len(cams), "streams_live": len(live),
        "bitrate_kbps": round(sum(c["bitrate_kbps"] for c in live), 1),
        "receiver_hosts": sorted(hosts),
        "receivers_connected": bool(hosts),
        "cams": cams,
    }


# ----------------------------------------------------------------------------------------------- thumbnails
class Thumbs:
    """One thread per camera reading its sub-stream with OpenCV, keeping the newest frame as a small JPEG."""

    def __init__(self, width: int = 320):
        self.width = width
        self.jpeg: dict[str, bytes] = {}
        self.connected: dict[str, bool] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._stop = threading.Event()
        try:
            import cv2                    # noqa: F401
            self.available = True
        except ImportError:
            self.available = False

    def follow(self, cam_id: str, url: str | None, sending: bool) -> None:
        """Called once a second with each camera's URL: start a reader when it is sending, let it end when it is not."""
        if not self.available or not url or not sending:
            return
        t = self._threads.get(cam_id)
        if t is None or not t.is_alive():
            t = threading.Thread(target=self._read, args=(cam_id, url), name=f"thumb-{cam_id}", daemon=True)
            self._threads[cam_id] = t
            t.start()

    def _read(self, cam_id: str, url: str) -> None:
        import cv2
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        try:
            last = 0.0
            misses = 0
            while not self._stop.is_set() and misses < 5:
                ok, frame = cap.read()
                if not ok:
                    misses += 1
                    self.connected[cam_id] = False
                    time.sleep(0.5)
                    continue
                misses = 0
                self.connected[cam_id] = True
                now = time.monotonic()
                if now - last < 1.0:
                    continue
                last = now
                h, w = frame.shape[:2]
                small = cv2.resize(frame, (self.width, max(1, int(h * self.width / w))))
                ok2, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 70])
                if ok2:
                    self.jpeg[cam_id] = buf.tobytes()
        finally:
            self.connected[cam_id] = False
            self.jpeg.pop(cam_id, None)
            cap.release()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads.values():
            t.join(timeout=3)


def loopback_url(url: str | None, user: str = "", password: str = "") -> str | None:
    """The stream URL for reading from this PC: the status prints the address other PCs use, and reading through it would
    show up as a receiver (and go through the network adapter for nothing)."""
    if not url:
        return None
    p = urllib.parse.urlsplit(url)
    auth = f"{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(password, safe='')}@" if user and password else ""
    return urllib.parse.urlunsplit((p.scheme, f"{auth}127.0.0.1" + (f":{p.port}" if p.port else ""), p.path, p.query, ""))


# ---------------------------------------------------------------------------------------------- the program
class Camsim:
    def __init__(self, control: Control, thumbs: Thumbs | None = None, silence_s: float | None = SILENCE_S,
                 on_quit=None, thumb_user: str = "", thumb_password: str = "", first_contact_s: float | None = None,
                 closing_grace_s: float = CLOSING_GRACE_S):
        self.control = control
        self.thumbs = thumbs or Thumbs()
        self.silence_s = silence_s
        self.on_quit = on_quit
        self.thumb_auth = (thumb_user, thumb_password)
        self.token = secrets.token_urlsafe(12)               # the page's beacon carries it (a beacon cannot set a header)
        self.started = time.monotonic()
        self.first_contact_s = first_contact_s
        self.closing_grace_s = closing_grace_s
        self.closing_at: float | None = None
        self._sessions: list[dict] = []                      # the last answer of mediamtx, kept over a failed call
        self.last_seen = time.monotonic()
        self.ever_seen = False
        self.quit = threading.Event()
        self._latest: dict = {"running": False, "cams": [], "streams_total": 0, "streams_live": 0, "bitrate_kbps": 0.0,
                              "receiver_hosts": [], "receivers_connected": False, "error": "starting"}
        self._lock = threading.Lock()
        self.rx = {"ever": False, "lost_at": None}            # laptop 2: was it ever there, and since when is it gone

    # -- polling the fake cameras once a second
    def poll(self) -> dict:
        try:
            st = self.control.status()
            try:
                self._sessions = self.control.sessions()
            except (OSError, ValueError):
                pass                                          # a hiccup of mediamtx must not read as "laptop 2 left"
            sessions = self._sessions
            for c in st.get("channels", []):
                self.thumbs.follow(c.get("id"), loopback_url(c.get("url_sub"), *self.thumb_auth), bool(c.get("sending")))
            s = summarize(st, sessions)
            s["error"] = None
        except (OSError, ValueError) as e:
            s = dict(self._latest)
            s["running"] = False
            s["error"] = f"{type(e).__name__}"
        now = time.time()
        if s.get("receivers_connected"):
            self.rx.update(ever=True, lost_at=None)
        elif self.rx["ever"] and self.rx["lost_at"] is None:
            self.rx["lost_at"] = now
        s["laptop2"] = ("connected" if s.get("receivers_connected")
                        else "lost" if self.rx["ever"] else "waiting")
        s["laptop2_lost_s"] = round(now - self.rx["lost_at"], 0) if self.rx["lost_at"] else None
        with self._lock:
            self._latest = s
        return s

    def latest(self) -> dict:
        with self._lock:
            return dict(self._latest)

    def heartbeat(self) -> None:
        self.last_seen = time.monotonic()
        self.ever_seen = True
        self.closing_at = None

    def closing(self) -> None:
        """The page is going away (pagehide).  A reload reports in again within the grace time and cancels this."""
        self.closing_at = time.monotonic()

    def window_closed(self) -> bool:
        now = time.monotonic()
        if self.closing_at is not None and now - self.closing_at > self.closing_grace_s:
            return True
        if self.ever_seen:
            return self.silence_s is not None and now - self.last_seen > self.silence_s
        return self.first_contact_s is not None and now - self.started > self.first_contact_s

    def request_quit(self) -> None:
        self.quit.set()

    def run_loop(self) -> None:
        while not self.quit.is_set():
            self.poll()
            if self.window_closed():
                break
            self.quit.wait(1.0)
        self.control.shutdown()                                # first: the cameras must stop however long the readers take
        self.thumbs.stop()
        if self.on_quit:
            self.on_quit()


# ---------------------------------------------------------------------------------------------- the web page
class Handler(BaseHTTPRequestHandler):
    app: Camsim

    def log_message(self, *a):
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host in LOOPBACK:
            return True
        self.send_response(421)
        self.end_headers()
        return False

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        if not self._host_ok():
            return
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            page = (HERE / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", self.app.token)
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/camsim/status":
            self.app.heartbeat()
            self._json(200, self.app.latest())
        elif (m := re.fullmatch(r"/thumb/([\w-]{1,16})\.jpg", path)):
            data = self.app.thumbs.jpeg.get(m.group(1))
            if data:
                self._send(200, data, "image/jpeg")
            else:
                self._send(404, b"", "text/plain")
        else:
            self._send(404, b"", "text/plain")

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length:
            self.rfile.read(min(length, 4096))
        if not self._host_ok():
            return
        m_close = re.fullmatch(r"/api/camsim/closing\?t=([\w-]{1,40})", self.path)
        if m_close:                                            # the page's beacon: no custom header possible, so the token
            if secrets.compare_digest(m_close.group(1), self.app.token):
                self.app.closing()
            self._send(204, b"", "text/plain")
            return
        if self.headers.get("X-Camsim") != "1":              # a page on another site cannot send this header
            self._json(403, {"error": "missing header X-Camsim: 1"})
            return
        path = self.path.split("?")[0]
        m = re.fullmatch(r"/api/camsim/([\w-]{1,16})/(stop|start)", path)
        if m:
            try:
                self.app.control.channel(m.group(1), m.group(2))
            except urllib.error.HTTPError as e:
                self._json(e.code if e.code in (400, 404) else 502, {"error": f"fake_cameras answered {e.code}"})
                return
            except (OSError, ValueError):
                self._json(502, {"error": "fake_cameras does not answer"})
                return
            self.app.poll()
            self._json(200, {"ok": True})
        elif path == "/api/camsim/quit":
            self.app.request_quit()
            self._json(200, {"ok": True})
        else:
            self._json(404, {"error": "unknown path"})


class PageServer(ThreadingHTTPServer):
    # Windows lets a second socket bind a port that is already listening when SO_REUSEADDR is set, and then the connections all go to
    # the first one: a second camsim would think it has the page and never be asked for it (the same rule as scripts/fake_cameras.py).
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def make_server(app: Camsim | None, port: int = PAGE_PORT) -> PageServer:
    """Bind the page's port.  Raises OSError when something else already has it.  The app can be attached later
    (srv.RequestHandlerClass.app = ...): the port is held from here on, before the cameras are started."""
    handler = type("H", (Handler,), {"app": app})
    return PageServer(("127.0.0.1", port), handler)


# ------------------------------------------------------------------------------------------------ launching
def open_window(url: str) -> None:
    """An app-style window (no tabs) in Edge or Chrome when there is one, else the default browser."""
    import shutil
    import webbrowser
    for name in ("msedge", "chrome"):
        exe = shutil.which(name)
        if not exe and os.name == "nt":
            for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
                for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
                    p = Path(base or "") / rel
                    if name in rel.lower() and p.is_file():
                        exe = str(p)
        if exe:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1280,820"])
            return
    webbrowser.open(url)


def start_fake_cameras(args: argparse.Namespace, extra: list[str]) -> subprocess.Popen:
    cmd = [sys.executable, str(FAKE_CAMERAS), "--channels", str(args.channels), "--brand", args.brand,
           "--control-port", str(args.control_port), "--mode", args.mode]
    if args.codec:
        cmd += ["--codec", args.codec]
    if args.names:
        cmd += ["--names", args.names]
    for src in args.input:
        cmd += ["--input", src]
    if args.user:
        cmd += ["--user", args.user, "--password", args.password]
    cmd += extra
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    return subprocess.Popen(cmd, cwd=str(ROOT), creationflags=flags)


def wait_for_status(control: Control, proc: subprocess.Popen, timeout: float = 60.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        try:
            control.status()
            return True
        except (OSError, ValueError):
            time.sleep(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Demo laptop 1: stream the fake cameras and show what is going out.")
    p.add_argument("--channels", type=int, default=8)
    p.add_argument("--brand", default="hikvision")
    p.add_argument("--codec", default="h264", help="h264, h265 or a comma list (fake_cameras --codec)")
    p.add_argument("--names", default="", help="comma-separated camera names")
    p.add_argument("--input", action="append", default=[], help="a video file or folder for the pictures (repeatable)")
    p.add_argument("--mode", choices=("live", "copy"), default="live", help="live: the clock is burned into the picture")
    p.add_argument("--user", default="")
    p.add_argument("--password", default="")
    p.add_argument("--control-port", type=int, default=CONTROL_PORT)
    p.add_argument("--port", type=int, default=PAGE_PORT, help="the page's port on 127.0.0.1")
    p.add_argument("--no-window", action="store_true", help="do not open a window (open the address yourself)")
    args, extra = p.parse_known_args(argv)

    # The page's port first: if it is taken, another camsim is already running (a covered window, a second click on the shortcut).
    # Open its page and leave; never touch the cameras (a /shutdown here would stop the running one's streams).
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = make_server(None, args.port)
    except OSError:
        print(f"camsim: {url} is already in use: camsim is running already. Opening its window.")
        if not args.no_window:
            open_window(url)
        return 0
    proc = start_fake_cameras(args, extra)
    control = Control(args.control_port)
    if not wait_for_status(control, proc):
        print("camsim: fake_cameras did not start (see its messages above).", file=sys.stderr)
        if proc.poll() is None:
            control.shutdown()
        server.server_close()
        return 1
    app = Camsim(control, thumb_user=args.user, thumb_password=args.password,
                 first_contact_s=None if args.no_window else FIRST_CONTACT_S)
    server.RequestHandlerClass.app = app
    threading.Thread(target=server.serve_forever, daemon=True, name="camsim-http").start()
    print(f"camsim: {url}  (close the window, or press Ctrl+C, to stop everything)")
    if not args.no_window:
        open_window(url)
    try:
        app.run_loop()
    except KeyboardInterrupt:
        control.shutdown()
        app.thumbs.stop()
    finally:
        server.shutdown()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True) if os.name == "nt" else proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())

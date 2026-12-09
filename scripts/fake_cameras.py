"""Fake IP cameras and NVR for SayGuard: RTSP streams with brand-style URLs.

mediamtx serves RTSP; one FFmpeg process per channel publishes into it.  The
paths copy the brand templates of SayGuard's camera dialog, so the dialog can
connect with its presets.  Used on the development PC, on the test bench and on
demo laptop 1 (it streams to laptop 2).  Neither mediamtx nor FFmpeg ships in the
SayGuard installer.  Usage and the status fields: docs/CAMERA_SIMULATOR.md.

    python scripts/fake_cameras.py --brand hikvision --channels 4 --codec h265
    python scripts/fake_cameras.py --channels 8 --user admin --password demo-pass
    python scripts/fake_cameras.py --stop cam3          # against the running instance
    python scripts/fake_cameras.py --start cam3 [--codec h264]
    python scripts/fake_cameras.py --status
    python scripts/fake_cameras.py --shutdown

A webcam can be one of the channels (Windows, DirectShow; #138): set CAMSIM_WEBCAM to
its name as `ffmpeg -hide_banner -list_devices true -f dshow -i dummy` prints it, then
give `--input webcam` after the video files.  It is streamed live, never looped; when it
is unplugged its channel restarts with back-off until it is back.

    python scripts/fake_cameras.py --channels 13 --input <folder of 12 videos> --input webcam

Two encode modes:
- live (default): each channel encodes in real time and burns in the camera
  name, the wall clock and the frame number (FFmpeg drawtext);
- copy: each channel's clip is encoded once into a cache, then streamed in a loop
  with -c copy.  Almost no CPU on the sending PC, so decode-load measurements on
  the same PC are not distorted; the overlay has no live clock.

Brands whose URLs mediamtx cannot serve as path names (a query string, '=' or
'&', or one fixed path per device) go through a small RTSP proxy in this process
that rewrites the request URL; see docs/CAMERA_SIMULATOR.md for which brands and why.
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import glob
import hashlib
import http.client
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sayguard.config import work_dir  # noqa: E402

STATUS_SCHEMA = 1
DEFAULT_PORT = 8554            # RTSP, reachable from the LAN
DEFAULT_CONTROL_PORT = 9980    # control and status, 127.0.0.1 only
DEFAULT_RTP_PORT = 8000        # RTP/RTCP over UDP (native brands), RTCP = RTP + 1
CONTROL_HEADER = "X-Fake-Cameras"   # POSTs must carry it: a web page cannot send it cross-origin
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".ts", ".m4v")
CODECS = ("h264", "h265")
DEFAULT_ENCODER = {"h264": "libx264", "h265": "libx265"}
TOOL_ENV = {"ffmpeg": "SAYGUARD_FFMPEG", "mediamtx": "SAYGUARD_MEDIAMTX"}
TOOL_SUBDIR = {"ffmpeg": ("ffmpeg", "bin"), "mediamtx": ("mediamtx",)}
FONT_CANDIDATES = (
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
)
MAX_BACKOFF_S = 10.0
# a capture device as an input (#138): "dshow:video=NAME", a Windows webcam through DirectShow
DEVICE_PREFIX = "dshow:"
WEBCAM_ENV = "CAMSIM_WEBCAM"              # --input webcam: the webcam's DirectShow name
WEBCAM_OPTS_ENV = "CAMSIM_WEBCAM_OPTS"    # extra FFmpeg input options for it, e.g. -video_size 1280x720
DEVICE_STALL_S = 10.0     # a device channel whose frame count stands still this long is restarted ...
DEVICE_FIRST_FRAME_S = 20.0   # ... or that has no first frame this long after its FFmpeg started
# characters mediamtx accepts in a user name or password (it refuses to start otherwise).  This
# is the pattern inside mediamtx v1.21.3; its own error message lists ',' and leaves out '{ }'.
CREDENTIAL_RE = re.compile(r"^[A-Za-z0-9!$()*+.;<=>\[\]^_\-{}@#&]+$")
CREDENTIAL_CHARS = "! $ ( ) * + . ; < = > [ ] ^ _ - { } @ # &"
# --auth: who checks a reader's login.  basic: mediamtx (HTTP Basic).  digest, digest-sha256: the proxy in this
# script (RFC 7616 Digest with MD5 or SHA-256), as Hikvision and Dahua cameras do by default; mediamtx then sees
# only the proxy, which logs in to it with a per-run secret, so the user name and password may hold any character
CHECKED_BY_PROXY = {"digest": "MD5", "digest-sha256": "SHA-256"}
AUTH_MODES = ("basic", *CHECKED_BY_PROXY)
CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f]")
MAX_PROXY_CONNECTIONS = 512    # RTSP clients at once through the proxy (64 channels x main + sub, x4)
MAX_PENDING_PER_HOST = 16      # connections from one address that have not sent a request yet
REQUEST_TIMEOUT_S = 10.0       # a proxy client's request must be whole this long after it starts
PROXY_SEND_TIMEOUT_S = 30.0    # a reader that takes nothing for this long is dropped
MAX_RTSP_BODY = 64 * 1024      # a reader's request bodies are small (SDP, parameters)
MAX_LOOP_SECONDS = 3600.0      # copy mode encodes the whole loop of every channel before streaming
WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


class FakeCamError(RuntimeError):
    """A problem the user can fix (missing tool, port in use, bad option)."""


def ensure_dir(path: Path) -> Path:
    """mkdir -p, with an error that says what to do: the usual cause is the default work
    directory D:/ugen-work on a PC that has no D: drive."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        try:
            in_work = Path(path).resolve().is_relative_to(work_dir().resolve())
        except OSError:
            in_work = False
        if in_work:
            hint = (f"The work directory is SAYGUARD_WORK, now {work_dir()}; set it to a folder on a drive this PC "
                    "has: setx SAYGUARD_WORK C:/sayguard-work, then open a new terminal (setx does not change "
                    "terminals that are already open)")
        else:       # a folder the user named (--out, --run-dir)
            hint = "Check the path you gave."
        raise FakeCamError(f"cannot create the folder {path} ({e}). {hint}") from None
    return path


# ---------------------------------------------------------------------------
# Tools

def find_tool(name: str, flag: str | None = None) -> Path:
    """FFmpeg or mediamtx: --flag, then the environment variable, then PATH, then
    SAYGUARD_WORK/tools/.  A flag or variable that names a missing file is an error,
    not a reason to fall back silently to another copy."""
    exe = name + (".exe" if os.name == "nt" else "")
    env_name = TOOL_ENV[name]
    for origin, value in ((f"--{name}", flag), (env_name, os.environ.get(env_name))):
        if value:
            p = Path(value)
            if p.is_file():
                return p
            raise FakeCamError(f"{origin} points to {value}, which is not a file")
    on_path = shutil.which(name)
    if on_path:
        return Path(on_path)
    p = work_dir().joinpath("tools", *TOOL_SUBDIR[name], exe)
    if p.is_file():
        return p
    raise FakeCamError(
        f"{name} not found: pass --{name}, set {env_name}, put it on PATH, or unpack it to {p}. "
        "Downloads: docs/CAMERA_SIMULATOR.md")


def _has_console() -> bool:
    """Windows: this process is attached to a console, visible or not, which its console
    children then share (they open no window of their own)."""
    import ctypes
    try:
        procs = (ctypes.c_uint32 * 1)()
        return ctypes.WinDLL("kernel32").GetConsoleProcessList(procs, 1) > 0
    except OSError:
        return False


def no_window(**kw) -> dict:
    """subprocess keyword arguments for a child that must open no console window.  A process
    without a console (pythonw.exe, e.g. from a desktop shortcut) would give every mediamtx and
    FFmpeg a black window of its own: such children get CREATE_NO_WINDOW.  With a console the
    children share it and open no window; the flag would there give each a hidden console (and a
    conhost.exe) of its own, so that what a child prints to the console is lost and closing the
    terminal no longer reaches it.  So it is left off then."""
    if WINDOWS and not _has_console():
        kw["creationflags"] = kw.get("creationflags", 0) | CREATE_NO_WINDOW
    return kw


def ffmpeg_encoders(ffmpeg: Path) -> set[str]:
    try:
        r = subprocess.run([str(ffmpeg), "-hide_banner", "-encoders"],
                           **no_window(capture_output=True, text=True, timeout=30))
    except (OSError, subprocess.TimeoutExpired) as e:    # e.g. --ffmpeg names a text file: a traceback before
        raise FakeCamError(f"cannot run {ffmpeg}: {e}") from None
    names = set()
    for line in r.stdout.splitlines():
        m = re.match(r"\s*V[\w.]{5}\s+(\S+)", line)
        if m:
            names.add(m.group(1))
    return names


def mediamtx_version(mediamtx: Path) -> str:
    try:
        r = subprocess.run([str(mediamtx), "--help"], **no_window(capture_output=True, text=True, timeout=30))
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    m = re.search(r"MediaMTX\s+(v[\w.\-]+)", r.stdout + r.stderr)
    return m.group(1) if m else "unknown"


# ---------------------------------------------------------------------------
# Brands.  The templates follow SayGuard's camera dialog (sayguard/cctv.py); "generic" is the
# bench's own scheme, which the dialog reaches as a custom URL.

@dataclass(frozen=True)
class Brand:
    key: str
    label: str
    main: str                 # path (and query) a client asks for; {ch}, {user}, {password}
    sub: str
    per_port: bool = False    # the path names no channel: channel N listens on port + N - 1

    @property
    def native(self) -> bool:
        """mediamtx can serve the brand paths as they are: a valid path name, one per channel."""
        return not self.per_port and not re.search(r"[?=&]", self.main + self.sub)

    def client_path(self, ch: int, stream: str, user: str = "", password: str = "") -> str:
        tmpl = self.main if stream == "main" else self.sub
        q = urllib.parse.quote
        return tmpl.format(ch=ch, user=q(user), password=q(password))

    def server_path(self, ch: int, stream: str) -> str:
        """The mediamtx path name the channel is published under."""
        if self.native:
            return self.client_path(ch, stream).lstrip("/")
        return f"ch{ch}/{stream}"


BRANDS: dict[str, Brand] = {b.key: b for b in (
    Brand("hikvision", "Hikvision", "/Streaming/Channels/{ch}01", "/Streaming/Channels/{ch}02"),
    Brand("dahua", "Dahua", "/cam/realmonitor?channel={ch}&subtype=0", "/cam/realmonitor?channel={ch}&subtype=1"),
    Brand("uniview", "Uniview", "/unicast/c{ch}/s0/live", "/unicast/c{ch}/s1/live"),
    Brand("hanwha", "Hanwha", "/profile1/media.smp", "/profile2/media.smp", per_port=True),
    Brand("vivotek", "VIVOTEK", "/live.sdp", "/live2.sdp", per_port=True),
    Brand("xmeye", "XMEye", "/user={user}&password={password}&channel={ch}&stream=0.sdp",
          "/user={user}&password={password}&channel={ch}&stream=1.sdp"),
    Brand("generic", "Generic", "/ch{ch}/main", "/ch{ch}/sub"),
)}


def redact_url(url: str) -> str:
    url = re.sub(r"(://)[^/@]*@", r"\1***@", url)
    return re.sub(r"(password=)[^&/]*", r"\1***", url)


# ---------------------------------------------------------------------------
# RTSP proxy for brands mediamtx cannot serve directly, and for the Digest login (--auth digest)

_AUTH_PARAM = re.compile(r'([\w-]+)[ \t]*=[ \t]*("((?:[^"\\]|\\.)*)"|[^,\s]*)')


@dataclass(frozen=True)
class DigestLogin:
    """The reader login the proxy checks itself (--auth digest / digest-sha256): RFC 7616 Digest without qop, one nonce
    per RTSP connection (like live555, which many cameras run: an answer must come on the connection its challenge
    came on).  An answer with qop=auth is checked too."""
    user: str
    password: str
    realm: str
    algorithm: str = "MD5"          # or "SHA-256"

    def challenge(self, nonce: str) -> str:
        algorithm = "" if self.algorithm == "MD5" else f", algorithm={self.algorithm}"
        return f'Digest realm="{self.realm}", nonce="{nonce}"{algorithm}'

    def _h(self, text: str) -> str:
        return hashlib.new("md5" if self.algorithm == "MD5" else "sha256", text.encode("utf-8")).hexdigest()

    def accepts(self, method: str, header: str, nonce: str) -> bool:
        """Whether an Authorization header value answers this connection's challenge with the right login."""
        scheme, _, rest = header.strip().partition(" ")
        if scheme.lower() != "digest":
            return False
        p = {m.group(1).lower(): (re.sub(r"\\(.)", r"\1", m.group(3)) if m.group(3) is not None else m.group(2))
             for m in _AUTH_PARAM.finditer(rest)}
        if p.get("username") != self.user or p.get("realm") != self.realm or p.get("nonce") != nonce:
            return False
        if p.get("algorithm", "MD5").upper() != self.algorithm:
            return False
        ha1 = self._h(f"{self.user}:{self.realm}:{self.password}")
        ha2 = self._h(f"{method}:{p.get('uri', '')}")
        qop = p.get("qop")
        if qop is None:
            expected = self._h(f"{ha1}:{nonce}:{ha2}")
        elif qop == "auth":
            expected = self._h(f"{ha1}:{nonce}:{p.get('nc', '')}:{p.get('cnonce', '')}:auth:{ha2}")
        else:
            return False
        return secrets.compare_digest(expected, p.get("response", ""))


class Router:
    """Maps the URL a client asks for to the mediamtx path the channel is published under.

    mediamtx drops the query string before matching a path (all Dahua channels would
    be one path) and refuses '=' and '&' in path names (XMEye).  Hanwha and VIVOTEK
    paths name no channel, so each channel gets its own port, as separate cameras would.
    login (--auth digest): the proxy checks each connection's login itself and then logs in to
    mediamtx as `reader`."""

    def __init__(self, brand: Brand, base_port: int, user: str = "", password: str = "", *,
                 login: DigestLogin | None = None, reader: tuple[str, str] | None = None):
        self.brand = brand
        self.base_port = base_port
        self.user, self.password = user, password
        self.login, self.reader = login, reader

    def map_path(self, listen_port: int, path: str) -> tuple[str | None, bool | None]:
        """(mediamtx path + any suffix such as /trackID=0, or None to leave the request alone;
        whether XMEye credentials in the path matched, None if the path carries none)."""
        b = self.brand.key
        if b == "dahua":
            m = re.match(r"^/cam/realmonitor\?([^/]*)(/.*)?$", path)
            if not m:
                return None, None
            qs = urllib.parse.parse_qs(m.group(1))
            try:
                ch = int(qs.get("channel", ["1"])[0])
                subtype = int(qs.get("subtype", ["0"])[0])
            except ValueError:
                return None, None
            return f"/ch{ch}/{'sub' if subtype else 'main'}{m.group(2) or ''}", None
        if b == "xmeye":
            m = re.match(r"^/user=([^&]*)&password=([^&]*)&channel=(\d+)&stream=(\d+)\.sdp(/.*)?$", path)
            if not m:
                return None, None
            user, password = urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2))
            ok = (not self.user) or (user == self.user and password == self.password)
            return f"/ch{int(m.group(3))}/{'sub' if m.group(4) != '0' else 'main'}{m.group(5) or ''}", ok
        if self.brand.per_port:
            ch = listen_port - self.base_port + 1
            for stream, tmpl in (("main", self.brand.main), ("sub", self.brand.sub)):
                if path == tmpl or path.startswith(tmpl + "/"):
                    return f"/ch{ch}/{stream}{path[len(tmpl):]}", None
        return None, None

    def rewrite_uri(self, listen_port: int, uri: str) -> tuple[str, bool | None]:
        m = re.match(r"^(rtsps?://[^/?]*)(.*)$", uri, re.IGNORECASE)
        if not m:
            return uri, None          # "*" (OPTIONS *) and anything else unusual
        path = m.group(2) or "/"
        if not path.startswith("/"):
            path = "/" + path
        new, creds = self.map_path(listen_port, path)
        return (m.group(1) + new if new else uri), creds


def _rewrite_request_head(head: bytes, router: Router, listen_port: int, state: dict) -> bytes:
    """Rewrite the request line of one RTSP request head (ending in CRLF CRLF).

    XMEye clients put the credentials in the path, not in an Authorization header, so when
    they match, every request of the connection gets the reader's Basic credentials.
    With a Digest login (router.login), an OPTIONS and every request after the connection
    logged in (state["logged_in"], set by _check_login) go to mediamtx as router.reader,
    the client's own Authorization dropped."""
    lines = head.split(b"\r\n")
    parts = lines[0].split(b" ")
    if len(parts) == 3 and parts[2].upper().startswith(b"RTSP/"):
        uri, creds = router.rewrite_uri(listen_port, parts[1].decode("latin-1"))
        parts[1] = uri.encode("latin-1")
        lines[0] = b" ".join(parts)
        if creds and router.user:
            token = base64.b64encode(f"{router.user}:{router.password}".encode()).decode()
            state["auth"] = f"Authorization: Basic {token}".encode()
    if router.login is not None:
        state.pop("auth", None)
        if router.reader and (state.get("logged_in") or parts[0].upper() == b"OPTIONS"):
            lines = [lines[0]] + [ln for ln in lines[1:] if not ln.lower().startswith(b"authorization:")]
            token = base64.b64encode(":".join(router.reader).encode()).decode()
            state["auth"] = f"Authorization: Basic {token}".encode()
    if state.get("auth") and not any(ln.lower().startswith(b"authorization:") for ln in lines[1:]):
        lines.insert(1, state["auth"])
    return b"\r\n".join(lines)


def _check_login(head: bytes, login: DigestLogin, state: dict) -> bytes | None:
    """None to pass the request on, or the 401 to answer it with (--auth digest).  OPTIONS needs
    no login; any other request needs an Authorization header that answers this connection's
    nonce, until one does: then the connection is logged in (state["logged_in"])."""
    if state.get("logged_in"):
        return None
    lines = head.decode("utf-8", "replace").split("\r\n")     # a user name may be UTF-8, as clients hash it
    method = lines[0].split(" ", 1)[0].upper()
    if method == "OPTIONS":
        return None
    nonce = state.setdefault("nonce", secrets.token_hex(16))
    headers = [ln.partition(":") for ln in lines[1:]]
    if any(k.strip().lower() == "authorization" and login.accepts(method, v, nonce) for k, _, v in headers):
        state["logged_in"] = True
        return None
    cseq = next((v.strip() for k, _, v in headers if k.strip().lower() == "cseq"), "0")
    return (f"RTSP/1.0 401 Unauthorized\r\nCSeq: {cseq}\r\nWWW-Authenticate: {login.challenge(nonce)}\r\n"
            "\r\n").encode("utf-8")


class RtspProxy:
    """TCP proxy in front of mediamtx that rewrites the URL of each client request.

    Only the client->server direction is parsed (RTSP requests and interleaved '$' frames);
    the media direction is copied as is.  mediamtx then sees every reader as 127.0.0.1,
    so it serves these brands over TCP only (RTP over the RTSP connection).  With a Digest
    login (router.login), the proxy answers a request without a valid login itself (401)."""

    def __init__(self, router: Router, listen_host: str, ports: list[int], upstream: tuple[str, int]):
        self.router = router
        self.listen_host = listen_host
        self.ports = ports
        self.upstream = upstream
        self._socks: list[socket.socket] = []
        self._conns: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_PROXY_CONNECTIONS)   # threads and buffers per client
        self._pending: dict[str, int] = {}          # per address: connections with no request yet

    def start(self) -> "RtspProxy":
        for port in self.ports:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if os.name != "nt":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((self.listen_host, port))
            except OSError as e:
                s.close()
                self.stop()
                raise FakeCamError(f"RTSP port {port} is in use ({e}); pick another with --port") from None
            s.listen(64)
            self._socks.append(s)
            threading.Thread(target=self._accept, args=(s, port), name=f"proxy-{port}", daemon=True).start()
        return self

    def stop(self) -> None:
        self._closed.set()
        for s in self._socks:
            try:
                s.close()
            except OSError:
                pass
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            _close(c)

    def _accept(self, srv: socket.socket, port: int) -> None:
        while not self._closed.is_set():
            try:
                client, addr = srv.accept()
            except OSError:
                return
            ip = addr[0]
            # Clients that have not sent a request yet are limited per address: one host opening
            # connections and saying nothing must not use up the slots.  Readers that did send a
            # request count only against the total, so one PC may read every stream.
            with self._lock:
                full = self._pending.get(ip, 0) >= MAX_PENDING_PER_HOST
                if not full:
                    self._pending[ip] = self._pending.get(ip, 0) + 1
            if full or not self._slots.acquire(blocking=False):      # too many clients: turn this one away
                if not full:
                    self._unpend(ip)
                _close(client)
                continue
            threading.Thread(target=self._serve_slot, args=(client, port, ip), daemon=True).start()

    def _unpend(self, ip: str) -> None:
        with self._lock:
            n = self._pending.get(ip, 1) - 1
            if n:
                self._pending[ip] = n
            else:
                self._pending.pop(ip, None)

    def _serve_slot(self, client: socket.socket, port: int, ip: str) -> None:
        pending = {"counted": True}         # in _pending until the first request

        def first_request() -> None:
            pending["counted"] = False
            self._unpend(ip)

        try:
            self._serve(client, port, first_request)
        finally:
            self._slots.release()
            if pending["counted"]:
                self._unpend(ip)

    def _serve(self, client: socket.socket, port: int, on_first_request=lambda: None) -> None:
        try:
            up = socket.create_connection(self.upstream, timeout=5)
        except OSError:
            _close(client)
            return
        up.settimeout(None)
        for s in (client, up):
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        _set_send_timeout(client, PROXY_SEND_TIMEOUT_S)
        with self._lock:
            self._conns.update((client, up))
        send_lock = threading.Lock()        # the pump and this thread's own 401s both write to the client
        threading.Thread(target=_pump, args=(up, client, send_lock), daemon=True).start()
        state: dict = {}
        buf = b""
        # A request must arrive whole within REQUEST_TIMEOUT_S of its start, the first one within
        # that time of connecting: a client that says nothing, or trickles a byte now and then,
        # would otherwise hold its slot for ever.  Between requests there is no limit: a playing
        # reader may send nothing for a long time.
        deadline: float | None = time.monotonic() + REQUEST_TIMEOUT_S
        established = False
        try:
            while True:
                if deadline is None:
                    client.settimeout(None)
                else:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise ConnectionError("RTSP request not complete in time")
                    client.settimeout(left)
                data = client.recv(65536)
                if not data:
                    break
                buf += data
                while buf:
                    if buf[:1] == b"$":                        # interleaved RTP/RTCP frame
                        if len(buf) < 4:
                            break
                        end = 4 + int.from_bytes(buf[2:4], "big")
                        if len(buf) < end:
                            break
                        up.sendall(buf[:end])
                        buf = buf[end:]
                        continue
                    hend = buf.find(b"\r\n\r\n")
                    if hend < 0:
                        if len(buf) > 65536:
                            raise ConnectionError("RTSP request head too long")
                        break
                    m = re.search(rb"\r\ncontent-length:\s*(\d+)", buf[:hend], re.IGNORECASE)
                    clen = int(m.group(1)) if m else 0
                    if clen > MAX_RTSP_BODY:
                        raise ConnectionError("RTSP request body too long")
                    end = hend + 4 + clen
                    if len(buf) < end:
                        break
                    head, body, buf = buf[:hend + 4], buf[hend + 4:end], buf[end:]
                    refusal = _check_login(head, self.router.login, state) if self.router.login else None
                    if refusal is not None:
                        with send_lock:
                            client.sendall(refusal)
                    else:
                        up.sendall(_rewrite_request_head(head, self.router, port, state) + body)
                    if not established:
                        established = True
                        on_first_request()
                    deadline = None
                if established:      # an unfinished request in the buffer has its own deadline
                    partial = bool(buf) and buf[:1] != b"$"
                    if partial and deadline is None:
                        deadline = time.monotonic() + REQUEST_TIMEOUT_S
                    elif not partial:
                        deadline = None
        except (OSError, ConnectionError):
            pass
        finally:
            _close(client)
            _close(up)
            with self._lock:
                self._conns.difference_update((client, up))


def _set_send_timeout(sock: socket.socket, seconds: float) -> None:
    """A reader that stops reading would block the media pump in sendall for ever, holding its
    place.  At OS level, so it also holds while the socket has no Python timeout."""
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, int(seconds * 1000))
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", int(seconds), 0))
    except (OSError, AttributeError, struct.error):
        pass


def _pump(src: socket.socket, dst: socket.socket, lock: threading.Lock | None = None) -> None:
    try:
        while True:
            data = src.recv(262144)
            if not data:
                break
            if lock is None:
                dst.sendall(data)
            else:
                with lock:
                    dst.sendall(data)
    except OSError:
        pass
    finally:
        _close(src)
        _close(dst)


def _close(s: socket.socket) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        s.close()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# mediamtx configuration

def mediamtx_config(*, rtsp_address: str, api_port: int, tcp_only: bool, rtp_port: int,
                    publisher: tuple[str, str], reader: tuple[str, str] | None, api_login: tuple[str, str],
                    publisher_ips: tuple[str, ...] = ("127.0.0.1", "::1"), rtp_host: str = "") -> dict:
    """Only RTSP is on (RTMP, HLS, WebRTC, SRT, MoQ off); the API listens on 127.0.0.1 only.
    The local FFmpeg publishers and this script's API calls log in with per-run secrets: the
    API can add paths that run commands, so no web page in a browser on this PC may reach it.
    Readers need the configured user and password, or nothing when reader is None.  The UDP
    RTP/RTCP ports listen on rtp_host (every interface when empty), like RTSP with --listen."""
    pub_user, pub_pass = publisher
    users = [
        {"user": pub_user, "pass": pub_pass, "ips": list(publisher_ips), "permissions": [{"action": "publish"}]},
        {"user": api_login[0], "pass": api_login[1], "ips": ["127.0.0.1", "::1"], "permissions": [{"action": "api"}]},
    ]
    if reader:
        users.append({"user": reader[0], "pass": reader[1], "ips": [], "permissions": [{"action": "read"}]})
    else:
        users.append({"user": "any", "pass": "", "ips": [], "permissions": [{"action": "read"}]})
    return {
        "logLevel": "info",
        "logDestinations": ["stdout"],
        "rtsp": True,
        "rtspAddress": rtsp_address,
        "rtspTransports": ["tcp"] if tcp_only else ["udp", "tcp"],
        "rtpAddress": f"{rtp_host}:{rtp_port}",
        "rtcpAddress": f"{rtp_host}:{rtp_port + 1}",
        "rtspAuthMethods": ["basic"],
        "rtmp": False, "hls": False, "webrtc": False, "srt": False, "moq": False,
        "playback": False, "metrics": False, "pprof": False,
        "api": True,
        "apiAddress": f"127.0.0.1:{api_port}",
        "authMethod": "internal",
        "authInternalUsers": users,
        "paths": {"all_others": {}},
    }


def free_port(host: str = "127.0.0.1", avoid: frozenset[int] | set[int] = frozenset()) -> int:
    """A port nothing listens on now.  avoid: ports this instance binds itself later.  Windows
    hands out free ports in sequence, so the next one was often a per-port brand's channel 2
    (--port + 1), which the proxy then could not bind."""
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, 0))
            port = s.getsockname()[1]
        if port not in avoid:
            return port
    raise FakeCamError(f"no free port outside {sorted(avoid)}")


def check_port_free(port: int, host: str = "") -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError as e:
            raise FakeCamError(f"port {port} is in use ({e}); pick another one") from None


def lan_addresses() -> list[str]:
    """IPv4 addresses laptop 2 can use to reach this PC (best effort)."""
    found = []
    try:   # no packet is sent: connecting a UDP socket only picks the outgoing interface
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out = []
    for a in found:
        if a not in out and not a.startswith(("127.", "169.254.", "0.")):
            out.append(a)
    return out


# ---------------------------------------------------------------------------
# FFmpeg commands

def esc_option(value: str) -> str:
    """Escape a filter option value (first level of FFmpeg filtergraph escaping)."""
    return re.sub(r"([\\':])", r"\\\1", value)


def esc_graph(value: str) -> str:
    """Escape one filter's argument string for the filtergraph (second level)."""
    return re.sub(r"([\\'\[\],;])", r"\\\1", value)


def esc_text(text: str) -> str:
    """Literal text for drawtext: backslash and % would start an escape or an expansion."""
    return re.sub(r"([\\%])", r"\\\1", text)


def drawtext(text: str, *, x: str, y: str, size: int, font: str | None) -> str:
    opts = []
    if font:
        opts.append("fontfile=" + esc_option(font))
    opts += ["text=" + esc_option(text), f"fontsize={size}", "fontcolor=white",
             "box=1", "boxcolor=black@0.6", f"boxborderw={max(2, size // 6)}", "x=" + x, "y=" + y]
    return "drawtext=" + esc_graph(":".join(opts))


@dataclass
class StreamSpec:
    """What one channel sends."""
    cam_id: str
    channel: int
    name: str                 # burned-in label
    codec: str                # h264 | h265
    encoder: str              # libx264, libx265, or an override
    source: str               # "testsrc" or a video file
    width: int = 640
    height: int = 360
    fps: int = 15
    bitrate_k: int = 0        # 0: from codec and size
    font: str | None = None
    font_scale: float = 1.0

    @property
    def gop(self) -> int:
        return self.fps * 2

    @property
    def kbps(self) -> int:
        if self.bitrate_k:
            return self.bitrate_k
        base = 512 if self.codec == "h264" else 384           # a typical 640x360 sub-stream
        return max(64, int(base * self.width * self.height * self.fps / (640 * 360 * 15)))

    @property
    def font_size(self) -> int:
        return max(12, int(self.height / 10 * self.font_scale))


def is_device(source: str) -> bool:
    return source.startswith(DEVICE_PREFIX)


def input_args(spec: StreamSpec, realtime: bool, seconds: float | None = None) -> list[str]:
    if is_device(spec.source):
        # a live webcam: its own clock (no -re), nothing to loop or seek; a large real-time buffer so a
        # slow encode drops nothing at once.  FFmpeg ends, or stops sending, when it is unplugged (tick).
        extra = shlex.split(os.environ.get(WEBCAM_OPTS_ENV, ""))
        return ["-f", "dshow", "-rtbufsize", "100M", *extra, "-i", spec.source[len(DEVICE_PREFIX):]]
    # Live, a test pattern is read in real time (-re). A file is paced by the realtime filter instead, on the steady
    # timestamps of fps (video_filters): with -stream_loop, -re let about 2 s of frames out at once at every wrap and
    # then sent nothing for about 2 s (12/5: FFmpeg 9.0 in #163, and 8.1.3, which camsim runs on demo laptop 1).
    # The 12 Warehouse_009 cameras, 300 s clips started together, froze together every 5 minutes.
    args = ["-re"] if realtime and spec.source == "testsrc" else []
    if spec.source == "testsrc":
        args += ["-f", "lavfi", "-i", f"testsrc2=size={spec.width}x{spec.height}:rate={spec.fps}"]
    else:
        args += ["-stream_loop", "-1", "-i", spec.source]
    if seconds is not None:      # 0 is a length too (settings refuse it), not "no limit"
        # plain decimals: FFmpeg's duration syntax has no exponent ("{:g}" gives 2e+06)
        args += ["-t", f"{seconds:.6f}".rstrip("0").rstrip(".")]
    return args


def video_filters(spec: StreamSpec, live_clock: bool) -> str:
    w, h, fs = spec.width, spec.height, spec.font_size
    pad = max(4, fs // 3)
    if spec.source == "testsrc":
        chain = [f"hue=h={(spec.channel - 1) * 47 % 360}"]     # tell the channels apart at a glance
    else:
        chain = [f"fps={spec.fps}"]
        if live_clock and not is_device(spec.source):   # a looped file, live: paced here, not by -re (input_args),
            chain.append("realtime")                     # and before the clock is drawn; a webcam has its own clock
        chain += [f"scale={w}:{h}:force_original_aspect_ratio=decrease", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    chain.append(drawtext(esc_text(spec.name), x=str(pad), y=str(pad), size=fs, font=spec.font))
    if live_clock:   # time at which the frame was encoded: laptop 2 shows the same clock
        clock = "%{localtime:%Y-%m-%d %H\\:%M\\:%S.%1N}"
    else:
        clock = esc_text("pre-encoded loop")
    chain.append(drawtext(clock, x=str(pad), y=f"h-lh-{pad}", size=fs, font=spec.font))
    chain.append(drawtext("#%{frame_num}", x=f"w-tw-{pad}", y=f"h-lh-{pad}", size=fs, font=spec.font))
    chain.append("format=yuv420p")
    return ",".join(chain)


def encoder_args(spec: StreamSpec, realtime: bool) -> list[str]:
    g, k = str(spec.gop), spec.kbps
    rate = ["-b:v", f"{k}k", "-maxrate", f"{k}k", "-bufsize", f"{2 * k}k"]
    if spec.encoder == "libx264":
        args = ["-c:v", "libx264", "-preset", "veryfast" if realtime else "medium", "-tune", "zerolatency",
                "-profile:v", "main", "-g", g, "-keyint_min", g, "-sc_threshold", "0"]
    elif spec.encoder == "libx265":
        args = ["-c:v", "libx265", "-preset", "superfast" if realtime else "medium", "-tune", "zerolatency",
                "-g", g, "-keyint_min", g, "-x265-params", "log-level=error:scenecut=0:open-gop=0"]
    else:   # an override such as hevc_nvenc: generic options only
        args = ["-c:v", spec.encoder, "-g", g, "-bf", "0"]
    return args + rate + ["-pix_fmt", "yuv420p", "-an"]


def output_args(urls: list[str]) -> list[str]:
    """One encode, one or two RTSP sessions (main and sub carry the same picture).
    pkt_size: mediamtx re-packetises RTP packets above its 1440-byte limit; FFmpeg defaults to 1472."""
    if len(urls) == 1:
        return ["-f", "rtsp", "-rtsp_transport", "tcp", "-pkt_size", "1400", urls[0]]
    return ["-f", "tee", "|".join(f"[f=rtsp:rtsp_transport=tcp:pkt_size=1400]{u}" for u in urls)]


PROGRESS = ["-progress", "pipe:1", "-stats_period", "1", "-nostats"]


def live_command(ffmpeg: str, spec: StreamSpec, urls: list[str]) -> list[str]:
    return ([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning"] + PROGRESS
            + input_args(spec, realtime=True)
            + ["-map", "0:v:0", "-vf", video_filters(spec, live_clock=True)]
            + encoder_args(spec, realtime=True) + ["-flags:v", "+global_header"] + output_args(urls))


def preencode_command(ffmpeg: str, spec: StreamSpec, out: str, seconds: float) -> list[str]:
    return ([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
            + input_args(spec, realtime=False, seconds=seconds)
            + ["-map", "0:v:0", "-vf", video_filters(spec, live_clock=False)]
            + encoder_args(spec, realtime=False) + ["-f", "matroska", out])


def copy_command(ffmpeg: str, clip: str, urls: list[str]) -> list[str]:
    return ([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning"] + PROGRESS
            + ["-re", "-stream_loop", "-1", "-i", clip, "-map", "0:v:0", "-c", "copy"] + output_args(urls))


def clip_key(spec: StreamSpec, seconds: float) -> str:
    src = spec.source
    if src != "testsrc":
        st = os.stat(src)
        src = f"{os.path.abspath(src)}|{st.st_size}|{int(st.st_mtime)}"
    fields = [1, src, spec.codec, spec.encoder, spec.width, spec.height, spec.fps, spec.kbps,
              spec.name, spec.font, spec.font_scale, spec.channel, seconds]
    return hashlib.sha1(json.dumps(fields).encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Inputs

def default_inputs() -> list[str]:
    """Recordings in the work directory (docs/VIDEO_SOURCES.md), else the synthetic source."""
    w = work_dir()
    for pattern in ("videos/streams/cam*.mp4", "videos/site/*/Camera_*.mp4"):
        found = sorted(glob.glob(str(w / pattern)))
        if found:
            return found
    return ["testsrc"]


def expand_inputs(items: list[str] | None) -> list[str]:
    if not items:
        return default_inputs()
    out: list[str] = []
    for item in items:
        if item == "testsrc" or is_device(item):
            out.append(item)
        elif item == "webcam":
            name = os.environ.get(WEBCAM_ENV, "").strip()
            if not name:
                raise FakeCamError(f"--input webcam: set {WEBCAM_ENV} to the webcam's name, as "
                                   "'ffmpeg -hide_banner -list_devices true -f dshow -i dummy' prints it")
            out.append(f"{DEVICE_PREFIX}video={name}")
        elif os.path.isdir(item):
            files = sorted(str(p) for p in Path(item).iterdir() if p.suffix.lower() in VIDEO_EXTS)
            if not files:
                raise FakeCamError(f"--input {item}: no video files in the folder")
            out += files
        elif os.path.isfile(item):
            out.append(item)
        else:
            files = sorted(glob.glob(item))
            if not files:
                raise FakeCamError(f"--input {item}: no such file, folder or pattern")
            out += files
    return out


def check_device_inputs(inputs: list[str], channels: int, mode: str) -> None:
    """Inputs are cycled over the channels (channel n gets input n-1 modulo their count).  A capture
    device must get exactly one channel: a device past the last channel would be left out while a video
    plays in its place, and a device met twice would be opened by two FFmpegs.  Copy mode pre-encodes a
    loop of each input, which a live camera does not have."""
    devices = [i for i, src in enumerate(inputs) if is_device(src)]
    if not devices:
        return
    if mode == "copy":
        raise FakeCamError("--mode copy pre-encodes a loop of each input; a webcam needs --mode live")
    for i in devices:
        if i >= channels:
            raise FakeCamError(f"--input {inputs[i]} is input {i + 1}, but only {channels} channels run: "
                               f"the videos before it are {i}; give --channels {i + 1}, or fewer videos "
                               "(the demo's folder holds exactly 12)")
        if i + len(inputs) < channels:
            raise FakeCamError(f"--channels {channels} with {len(inputs)} inputs: channels {i + 1} and "
                               f"{i + 1 + len(inputs)} would both open {inputs[i]}; give --channels "
                               f"{len(inputs)} or more videos")


# ---------------------------------------------------------------------------
# Child processes

PROCESS_POWER_THROTTLING = 4                 # PROCESS_INFORMATION_CLASS ProcessPowerThrottling
POWER_THROTTLING_EXECUTION_SPEED = 0x1       # PROCESS_POWER_THROTTLING_EXECUTION_SPEED


def no_power_throttling(p: subprocess.Popen) -> bool:
    """Windows: ask the system never to slow this child down to save power (EcoQoS).

    Windows 11 runs what it takes for background work on the efficiency cores at a low clock.
    Every mediamtx and FFmpeg started from the desktop shortcut (pythonw.exe, no console, no window
    of its own) can be taken for that.  On demo laptop 1 (12/2, #157: 13 channels, a CPU with 4
    efficiency cores) the 13 FFmpeg then shared about 4 cores at 0.45-0.7x real time, with the CPU
    otherwise about 80% idle.  The streams froze for seconds at a time, and on laptop 2 the tiles went
    dark and the camera-offline alarm rang.  This call on the running processes brought every channel
    back to real time within a minute.  Opting out is the documented way: SetProcessInformation,
    ProcessPowerThrottling, ControlMask EXECUTION_SPEED with StateMask 0.  Elsewhere, on a Windows
    without the call, or when it is refused: nothing changes, and False."""
    if not WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class State(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetProcessInformation.restype = wintypes.BOOL
        state = State(1, POWER_THROTTLING_EXECUTION_SPEED, 0)
        return bool(k32.SetProcessInformation(int(p._handle), PROCESS_POWER_THROTTLING,
                                              ctypes.byref(state), ctypes.sizeof(state)))
    except (OSError, AttributeError, TypeError, ValueError):
        return False


class _ChildJob:
    """Windows: put every child in a job that is killed when this process exits, even if it
    is killed itself.  POSIX: children get their own session, the supervisor stops them."""

    throttle_warned = False     # said once per process that no_power_throttling was refused

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

            class Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class Extended(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

            job = k32.CreateJobObjectW(None, None)
            info = Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                self.handle, self._k32 = job, k32
        except (OSError, AttributeError):
            self.handle = None

    def popen(self, cmd: list[str], **kw) -> subprocess.Popen:
        if WINDOWS:   # own process group: a Ctrl+C in the console reaches only the supervisor
            kw["creationflags"] = kw.get("creationflags", 0) | CREATE_NEW_PROCESS_GROUP
            kw = no_window(**kw)
        else:
            kw["start_new_session"] = True
        for attempt in range(4):
            try:
                p = subprocess.Popen(cmd, **kw)
                break
            except PermissionError as e:
                if not WINDOWS:     # e.g. a file without the execute bit: waiting cannot help
                    raise FakeCamError(f"cannot run {cmd[0]}: {e}") from None
                # Seen now and then on Windows: CreateProcess is refused for a while, then the
                # same call succeeds.  The cause was not found.
                if attempt == 3:
                    raise FakeCamError(f"Windows refused to start {cmd[0]} (access denied); try again in a minute") from None
                time.sleep(2.0)
        if self.handle:
            try:
                self._k32.AssignProcessToJobObject(self.handle, int(p._handle))
            except (OSError, AttributeError):
                pass
        if WINDOWS and not no_power_throttling(p) and not _ChildJob.throttle_warned:
            _ChildJob.throttle_warned = True     # once: every child would say the same
            print("fake_cameras: Windows refused to exempt mediamtx/FFmpeg from power throttling; started "
                  "without a console they may run below real time (#157)", file=sys.stderr, flush=True)
        return p


def _kill(p: subprocess.Popen | None, timeout: float = 5.0) -> None:
    if p is None or p.poll() is not None:
        return
    p.terminate()
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait(timeout)


# ---------------------------------------------------------------------------
# Channels and the supervisor

class Channel:
    def __init__(self, spec: StreamSpec, client_paths: dict[str, str], server_paths: dict[str, str], port: int):
        self.spec = spec
        self.client_paths = client_paths      # stream -> path a camera client asks for
        self.server_paths = server_paths      # stream -> mediamtx path name
        self.port = port
        self.wanted = True
        self.proc: subprocess.Popen | None = None
        self.state = "starting"
        self.frames = 0                       # frames sent by the current FFmpeg process
        self.frames_done = 0                  # frames sent by earlier processes of this channel
        self.fps = 0.0
        self.restarts = 0
        self.last_error: str | None = None
        self.started_at: float | None = None
        self.next_start = 0.0
        self.backoff = 1.0
        self.readers = 0
        self.ready = False
        self.bitrate_kbps = 0.0
        self._bytes: tuple[float, int] | None = None
        self.clip: str | None = None          # copy mode: the pre-encoded loop
        self.op_lock = threading.Lock()       # one start request at a time for this channel
        self.stops = 0                        # count of stop requests: work begun before a stop gives up
        self.encoder: subprocess.Popen | None = None   # copy mode: this channel's pre-encoder now
        self.tail: deque[str] = deque(maxlen=20)
        self.log_path: Path | None = None
        self.seen_frames = 0                  # device watchdog: the frame count last seen ...
        self.seen_at = 0.0                    # ... and since when (time.monotonic) it stands there

    @property
    def cam_id(self) -> str:
        return self.spec.cam_id

    def status(self, host: str, user: str) -> dict:
        urls = {s: redact_url(f"rtsp://{host}:{self.port}{p}") for s, p in self.client_paths.items()}
        return {
            "id": self.cam_id,
            "channel": self.spec.channel,
            "name": self.spec.name,
            "codec": self.spec.codec,
            "size": f"{self.spec.width}x{self.spec.height}",
            "fps_target": self.spec.fps,
            "state": self.state,
            "sending": self.state == "sending",
            "readers": self.readers,
            "frames_sent": self.frames,
            "frames_total": self.frames_done + self.frames,
            "fps": round(self.fps, 2),
            "bitrate_kbps": round(self.bitrate_kbps, 1),
            "port": self.port,
            "url_main": urls.get("main"),
            "url_sub": urls.get("sub"),
            "user": user or None,
            "restarts": self.restarts,
            "since": _iso(self.started_at) if self.started_at else None,
            "last_error": self.last_error,
            "pid": self.proc.pid if self.proc and self.proc.poll() is None else None,
        }


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))


@dataclass
class Settings:
    brand: str = "hikvision"
    channels: int = 4
    codecs: tuple[str, ...] = ("h264",)
    user: str = ""
    password: str = ""
    auth: str = "basic"             # AUTH_MODES
    port: int = DEFAULT_PORT
    listen: str = ""
    rtp_port: int = DEFAULT_RTP_PORT
    tcp_only: bool = False
    control_port: int = DEFAULT_CONTROL_PORT
    inputs: tuple[str, ...] = ("testsrc",)
    names: tuple[str, ...] = ()
    width: int = 640
    height: int = 360
    webcam_size: tuple[int, int] | None = None   # a webcam channel's frame size (None: width x height)
    fps: int = 15
    bitrate_k: int = 0
    mode: str = "live"
    loop_seconds: float = 20.0
    main: bool = True
    font: str | None = None
    font_scale: float = 1.0
    encoders: tuple[tuple[str, str], ...] = (("h264", "libx264"), ("h265", "libx265"))
    ffmpeg: str = "ffmpeg"
    mediamtx: str = "mediamtx"
    runtime_dir: str = ""
    status_file: str = ""
    available_encoders: tuple[str, ...] = ()   # what the FFmpeg offers (empty: unknown, not checked)


class Supervisor:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.brand = BRANDS[cfg.brand]
        self.lock = threading.RLock()
        self.shutdown = threading.Event()
        self.job = _ChildJob()
        self.mtx: subprocess.Popen | None = None
        self.mtx_version = "unknown"
        self.api_port = 0
        self.proxy: RtspProxy | None = None
        self.http: ThreadingHTTPServer | None = None
        self.publisher = ("fakecam-publisher", secrets.token_hex(12))
        self.api_login = ("fakecam-api", secrets.token_hex(12))
        # --auth digest: the proxy checks the readers' login and logs in to mediamtx as this per-run reader
        self.proxy_reader = ("fakecam-reader", secrets.token_hex(12)) if cfg.auth in CHECKED_BY_PROXY else None
        # every request goes through the proxy: the brand's URLs need rewriting, or the proxy checks the login
        self.proxied = not self.brand.native or self.proxy_reader is not None
        self.internal_port = cfg.port
        self.publish_host = "127.0.0.1"
        self.started = time.time()
        self.hosts = [cfg.listen] if cfg.listen not in ("", "0.0.0.0") else lan_addresses()
        self.runtime = Path(cfg.runtime_dir)
        self.channels = [self._make_channel(n) for n in range(1, cfg.channels + 1)]
        self._last_poll = 0.0
        self._encoders: set[subprocess.Popen] = set()    # copy mode: pre-encoders running now
        self.owns_status = False    # set once this instance holds the control port
        self.conf_path: Path | None = None   # the mediamtx config this instance wrote (it holds --password)

    # -- setup ------------------------------------------------------------
    def _make_channel(self, n: int) -> Channel:
        cfg = self.cfg
        codec = cfg.codecs[(n - 1) % len(cfg.codecs)]
        name = f"cam{n}"
        if cfg.names and n <= len(cfg.names) and cfg.names[n - 1]:
            name += " " + cfg.names[n - 1]
        source = cfg.inputs[(n - 1) % len(cfg.inputs)]
        # a webcam may get its own size: the door check (12/19 demo) needs faces large enough to recognise
        width, height = cfg.webcam_size if cfg.webcam_size and is_device(source) else (cfg.width, cfg.height)
        spec = StreamSpec(cam_id=f"cam{n}", channel=n, name=name, codec=codec, encoder=dict(cfg.encoders)[codec],
                          source=source, width=width, height=height,
                          fps=cfg.fps, bitrate_k=cfg.bitrate_k, font=cfg.font, font_scale=cfg.font_scale)
        streams = ("main", "sub") if cfg.main else ("sub",)
        port = cfg.port + (n - 1 if self.brand.per_port else 0)
        return Channel(spec,
                       {s: self.brand.client_path(n, s, cfg.user, cfg.password) for s in streams},
                       {s: self.brand.server_path(n, s) for s in streams}, port)

    def publish_urls(self, ch: Channel) -> list[str]:
        user, pw = self.publisher
        return [f"rtsp://{user}:{pw}@{self.publish_host}:{self.internal_port}/{ch.server_paths[s]}"
                for s in ch.server_paths]

    def public_ports(self) -> list[int]:
        return sorted({c.port for c in self.channels})

    def start(self) -> None:
        cfg = self.cfg
        ensure_dir(self.runtime)
        self.mtx_version = mediamtx_version(Path(cfg.mediamtx))
        # control port first: a second instance fails here, before touching the RTSP ports
        self.http = _make_control_server(self, cfg.control_port)
        self.owns_status = True
        threading.Thread(target=self.http.serve_forever, name="control", daemon=True).start()
        public = set(self.public_ports())
        for p in sorted(public):
            check_port_free(p, cfg.listen)
        self.api_port = free_port(avoid=public)
        if not self.proxied:
            rtsp_address = f"{cfg.listen}:{cfg.port}"
            self.internal_port = cfg.port
            if cfg.listen not in ("", "0.0.0.0"):     # mediamtx listens on that address only
                self.publish_host = cfg.listen
        else:
            self.internal_port = free_port(avoid=public | {self.api_port})
            rtsp_address = f"127.0.0.1:{self.internal_port}"
        conf = mediamtx_config(rtsp_address=rtsp_address, api_port=self.api_port,
                               tcp_only=cfg.tcp_only or self.proxied, rtp_port=cfg.rtp_port,
                               publisher=self.publisher, api_login=self.api_login,
                               reader=self.proxy_reader or ((cfg.user, cfg.password) if cfg.user else None),
                               publisher_ips=("127.0.0.1", "::1") if self.publish_host == "127.0.0.1"
                               else (self.publish_host,),
                               rtp_host=cfg.listen if cfg.listen not in ("", "0.0.0.0") else "")
        conf_path = self.runtime / "mediamtx.yml"
        conf_path.write_text(json.dumps(conf, indent=1), encoding="utf-8")    # JSON is valid YAML
        self.conf_path = conf_path
        log = open(self.runtime / "mediamtx.log", "w", encoding="utf-8")
        try:
            self.mtx = self.job.popen([cfg.mediamtx, str(conf_path)], stdout=log, stderr=subprocess.STDOUT)
        except OSError as e:          # e.g. --mediamtx names a text file: a traceback before
            raise FakeCamError(f"cannot run {cfg.mediamtx}: {e}") from None
        finally:
            log.close()
        self._wait_mediamtx()
        if self.proxied:
            login = (DigestLogin(cfg.user, cfg.password, f"{self.brand.label} fake camera", CHECKED_BY_PROXY[cfg.auth])
                     if self.proxy_reader else None)
            router = Router(self.brand, cfg.port, cfg.user, cfg.password, login=login, reader=self.proxy_reader)
            self.proxy = RtspProxy(router, cfg.listen or "0.0.0.0", self.public_ports(),
                                   ("127.0.0.1", self.internal_port)).start()
        for ch in self.channels:
            ch.log_path = self.runtime / f"{ch.cam_id}.log"
        self.write_status()                         # every channel 'starting'; also during the pre-encode
        if cfg.mode == "copy":
            # returns early on a stop request; run() then ends
            self._prepare_clips(self.channels, on_wait=self._status_every_second)

    def _status_every_second(self) -> None:
        now = time.monotonic()
        if now - self._last_poll >= 1.0:
            self._last_poll = now
            self.write_status()

    def _wait_mediamtx(self, timeout: float = 15.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.mtx.poll() is not None:
                raise FakeCamError("mediamtx exited:\n" + self._mtx_log_tail())
            try:
                self.api_get("/v3/paths/list")
                return
            except (OSError, ValueError):
                time.sleep(0.2)
        raise FakeCamError("mediamtx did not answer on its API port:\n" + self._mtx_log_tail())

    def _mtx_log_tail(self, n: int = 15) -> str:
        try:
            lines = (self.runtime / "mediamtx.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return "(no log)"
        return "\n".join(lines[-n:])

    def api_get(self, path: str) -> dict:
        token = base64.b64encode(":".join(self.api_login).encode()).decode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.api_port}{path}",
                                     headers={"Authorization": f"Basic {token}"})
        with urllib.request.urlopen(req, timeout=2) as r:
            return json.load(r)

    def _prepare_clips(self, channels: list[Channel], on_wait=None) -> None:
        """Encode the loop clips that are not cached yet, four at a time.  A stop of the whole
        instance (shutdown, Ctrl+C) or of one channel (a stop request after this call began,
        counted in ch.stops) ends those encoders at once and returns; the caller checks.  A
        failed encode stops the other encodes of this call only, never those of another
        channel's codec switch.  on_wait runs about twice a second while it waits."""
        cache = ensure_dir(work_dir() / "fake_cameras" / "cache")
        self._remove_stale_parts(cache)
        abort = threading.Event()
        mine: set[subprocess.Popen] = set()
        todo = []
        for ch in channels:
            with self.lock:      # what the key says is what gets encoded, even if a switch follows
                spec, gen = dataclasses.replace(ch.spec), ch.stops
            try:
                clip = cache / f"{clip_key(spec, self.cfg.loop_seconds)}.mkv"
            except OSError as e:                     # e.g. the input file was deleted
                raise FakeCamError(f"{ch.cam_id}: input {spec.source}: {e}") from None
            ch.clip = str(clip)
            if not clip.is_file():
                todo.append((ch, spec, clip, gen))
        if not todo:
            return
        print(f"Pre-encoding {len(todo)} loop clip(s) of {self.cfg.loop_seconds:g} s into {cache} ...", flush=True)

        def stopped(ch: Channel, gen: int) -> bool:
            return self.shutdown.is_set() or abort.is_set() or ch.stops != gen

        def encode(item):
            ch, spec, clip, gen = item
            # per process: another instance may be encoding the same clip into the same cache
            part = clip.with_name(f"{clip.stem}.{os.getpid()}.{threading.get_ident()}.part.mkv")
            with self.lock:      # stop requests kill what is registered here: none may start after one
                if stopped(ch, gen) or clip.is_file():      # done meanwhile by another request
                    return
                try:     # through the job: killing this supervisor also stops the encoders
                    p = self.job.popen(preencode_command(self.cfg.ffmpeg, spec, str(part), self.cfg.loop_seconds),
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
                except OSError as e:
                    raise FakeCamError(f"{ch.cam_id}: cannot start FFmpeg ({e})") from None
                self._encoders.add(p)
                mine.add(p)
                ch.encoder = p
            try:
                _, err = p.communicate()
            finally:
                with self.lock:
                    self._encoders.discard(p)
                    if ch.encoder is p:
                        ch.encoder = None
            if stopped(ch, gen):             # stopped on request: not an error
                part.unlink(missing_ok=True)
                return
            if p.returncode != 0 or not part.is_file():
                part.unlink(missing_ok=True)
                tail = err.decode("utf-8", "replace").strip()[-800:]
                raise FakeCamError(f"{ch.cam_id}: pre-encoding failed: {tail}")
            try:
                os.replace(part, clip)
            except OSError as e:
                part.unlink(missing_ok=True)
                if not clip.is_file():          # someone else finishing the same clip is fine
                    raise FakeCamError(f"{ch.cam_id}: cannot store the clip {clip} ({e})") from None

        ex = ThreadPoolExecutor(max_workers=min(4, len(todo)))
        try:
            pending = {ex.submit(encode, item) for item in todo}
            while pending:
                # short waits: a blocking wait cannot be interrupted on Windows, and the encoders
                # run in their own process group, so Ctrl+C has to come through here
                done, pending = wait(pending, timeout=0.5)
                for f in done:
                    f.result()                  # an encode that failed fails the whole call
                if on_wait:
                    on_wait()
        except KeyboardInterrupt:               # Ctrl+C (main thread only): the whole instance stops
            abort.set()
            self.request_shutdown()
            raise
        except Exception as e:                  # an encode failed: stop this call's other encodes
            with self.lock:                     # an encoder is started under the lock only if not aborted
                abort.set()
                procs = list(mine)
            for p in procs:
                _kill(p)
            if isinstance(e, FakeCamError):
                raise
            names = ", ".join(ch.cam_id for ch, *_ in todo)
            raise FakeCamError(f"{names}: pre-encoding failed: {e!r}") from None
        finally:
            ex.shutdown(wait=True, cancel_futures=True)

    def _kill_encoders(self) -> None:
        with self.lock:
            encoders = list(self._encoders)
        for p in encoders:
            _kill(p)

    @staticmethod
    def _remove_stale_parts(cache: Path) -> None:
        """Part files of encodes that were killed (another run's, or one that crashed)."""
        for p in cache.glob("*.part.mkv"):
            try:
                if time.time() - p.stat().st_mtime > 3600:
                    p.unlink()
            except OSError:
                pass

    # -- channel processes -------------------------------------------------
    def _spawn(self, ch: Channel) -> None:
        urls = self.publish_urls(ch)
        if self.cfg.mode == "copy":
            cmd = copy_command(self.cfg.ffmpeg, ch.clip, urls)
        else:
            cmd = live_command(self.cfg.ffmpeg, ch.spec, urls)
        ch.frames_done += ch.frames
        ch.frames, ch.fps, ch.ready, ch._bytes, ch.bitrate_kbps = 0, 0.0, False, None, 0.0
        ch.proc = self.job.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        ch.started_at = time.time()
        ch.seen_frames, ch.seen_at = 0, time.monotonic()
        ch.state = "starting"
        proc = ch.proc
        threading.Thread(target=self._read_progress, args=(ch, proc), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(ch, proc), daemon=True).start()

    @staticmethod
    def _read_progress(ch: Channel, proc: subprocess.Popen) -> None:
        for raw in iter(proc.stdout.readline, b""):
            key, _, value = raw.decode("ascii", "replace").strip().partition("=")
            if ch.proc is not proc:
                break
            try:
                if key == "frame":
                    ch.frames = int(value)
                elif key == "fps":
                    ch.fps = float(value)
            except ValueError:
                pass

    @staticmethod
    def _read_stderr(ch: Channel, proc: subprocess.Popen) -> None:
        log = open(ch.log_path, "a", encoding="utf-8") if ch.log_path else None
        try:
            for raw in iter(proc.stderr.readline, b""):
                # FFmpeg prints its output URL, with the publisher login, when it cannot open it;
                # the tail goes into last_error, which /status shows to any web page
                line = redact_url(raw.decode("utf-8", "replace").rstrip())
                if line:
                    ch.tail.append(line)
                    if log:
                        log.write(f"{time.strftime('%H:%M:%S')} {line}\n")
                        log.flush()
        finally:
            if log:
                log.close()

    # A stop acts at once: it counts itself in ch.stops, ends the channel's FFmpeg and its
    # pre-encoder if one runs, and every start, codec switch or pre-encode that began before it
    # then gives up instead of starting the channel again: the last request wins.  Starts of one
    # channel run one after the other (ch.op_lock), so two switches do not interleave.  None of
    # this waits on another channel, the status or the main loop: those use self.lock, which is
    # held only for a moment, never during a pre-encode.

    def stop_channel(self, cam_id: str) -> Channel:
        with self.lock:
            ch = self._channel(cam_id)
            ch.stops += 1
            ch.wanted = False
            proc, ch.proc = ch.proc, None
            encoder = ch.encoder
            ch.state = "stopped"
            ch.ready, ch.readers, ch.fps, ch.bitrate_kbps = False, 0, 0.0, 0.0
        _kill(proc)
        _kill(encoder)
        return ch

    def start_channel(self, cam_id: str, codec: str | None = None) -> Channel:
        with self.lock:
            ch = self._channel(cam_id)
            gen = ch.stops                     # a stop after this request arrived wins over it
        if codec and codec not in CODECS:
            raise FakeCamError(f"unknown codec {codec}")
        encoder = dict(self.cfg.encoders)[codec] if codec else None
        if encoder and self.cfg.available_encoders and encoder not in self.cfg.available_encoders:
            raise FakeCamError(f"{self.cfg.ffmpeg} has no {encoder} encoder; name another with --encoder-{codec}")
        with ch.op_lock:
            with self.lock:
                if ch.stops != gen or self.shutdown.is_set():
                    return ch
                switch = bool(codec and codec != ch.spec.codec)
                proc, old = None, (ch.spec.codec, ch.spec.encoder, ch.clip)
                if switch:
                    proc, ch.proc = ch.proc, None
                    ch.wanted, ch.state, ch.ready = False, "starting", False   # the loop leaves it alone meanwhile
                    ch.spec.codec, ch.spec.encoder = codec, encoder
            _kill(proc)
            # copy mode: a new codec needs its loop clip, and so does a channel stopped before its
            # first clip was done
            if self.cfg.mode == "copy" and (switch or not (ch.clip and Path(ch.clip).is_file())):
                try:
                    self._prepare_clips([ch])
                except FakeCamError as e:
                    with self.lock:             # back to the codec it still has a clip for
                        ch.spec.codec, ch.spec.encoder, ch.clip = old
                        ch.wanted, ch.state, ch.last_error = False, "stopped", str(e)
                    raise
            with self.lock:
                if self.shutdown.is_set() or ch.stops != gen:      # stopped meanwhile: the stop wins
                    return ch
                if not ch.wanted or ch.proc is None:
                    ch.wanted = True
                    ch.backoff = 1.0
                    ch.next_start = 0.0
                    if ch.proc is None:
                        try:
                            self._spawn(ch)
                        except OSError as e:    # e.g. FFmpeg moved away since the start
                            ch.wanted, ch.state, ch.last_error = False, "stopped", f"cannot start FFmpeg: {e}"
                            raise FakeCamError(f"{cam_id}: cannot start FFmpeg ({e})") from None
            return ch

    def _channel(self, cam_id: str) -> Channel:
        for ch in self.channels:
            if ch.cam_id == cam_id:
                return ch
        raise KeyError(cam_id)

    # -- the loop ----------------------------------------------------------
    def tick(self) -> None:
        now = time.monotonic()
        with self.lock:
            if self.mtx is not None and self.mtx.poll() is not None:
                raise FakeCamError("mediamtx exited unexpectedly:\n" + self._mtx_log_tail())
            for ch in self.channels:
                if not ch.wanted:
                    continue
                if ch.proc is not None and ch.proc.poll() is not None:     # FFmpeg died: retry with back-off
                    tail = " | ".join(list(ch.tail)[-3:])
                    ch.last_error = f"FFmpeg exited with code {ch.proc.returncode}" + (f": {tail}" if tail else "")
                    ran = time.time() - (ch.started_at or time.time())
                    ch.backoff = 1.0 if ran > 30 else min(MAX_BACKOFF_S, ch.backoff * 2)
                    ch.proc, ch.state, ch.ready = None, "restarting", False
                    ch.next_start = now + ch.backoff
                    ch.restarts += 1
                    print(f"{ch.cam_id}: {ch.last_error}; restarting in {ch.backoff:g} s", file=sys.stderr, flush=True)
                elif ch.proc is not None and is_device(ch.spec.source):
                    self._watch_device(ch, now)
                elif ch.proc is None and now >= ch.next_start:
                    try:
                        self._spawn(ch)
                    except (OSError, FakeCamError) as e:
                        ch.last_error = f"cannot start FFmpeg: {e}"
                        ch.state, ch.restarts = "restarting", ch.restarts + 1
                        ch.backoff = min(MAX_BACKOFF_S, ch.backoff * 2)
                        ch.next_start = now + ch.backoff
        if now - self._last_poll >= 1.0:
            self._last_poll = now
            self._poll_mediamtx()
            self.write_status()

    @staticmethod
    def _watch_device(ch: Channel, now: float) -> None:
        """An unplugged webcam may leave its FFmpeg waiting for frames instead of ending it.  FFmpeg
        reports its frame count every second (-progress); when the count stands still for
        DEVICE_STALL_S (DEVICE_FIRST_FRAME_S before the first frame), end it: the next tick sees
        the exit and restarts the channel with back-off, as for any FFmpeg that ends."""
        if ch.frames != ch.seen_frames:
            ch.seen_frames, ch.seen_at = ch.frames, now
            return
        limit = DEVICE_STALL_S if ch.frames else DEVICE_FIRST_FRAME_S
        if now - ch.seen_at >= limit:
            ch.tail.append(f"no new frame from the device for {limit:g} s (unplugged or in use?)")
            try:
                ch.proc.kill()      # does not wait: the lock is held
            except OSError:
                pass                # ended meanwhile: the next tick restarts it all the same
            ch.seen_at = now

    def _poll_mediamtx(self) -> None:
        try:
            items = self.api_get("/v3/paths/list?itemsPerPage=1000").get("items", [])
        except (OSError, ValueError):
            return
        by_name = {i.get("name"): i for i in items}
        t = time.monotonic()
        with self.lock:
            for ch in self.channels:
                paths = [by_name.get(p) for p in ch.server_paths.values()]
                ch.readers = sum(len(p.get("readers") or []) for p in paths if p)
                running = ch.proc is not None and ch.proc.poll() is None
                ch.ready = running and all(p and p.get("ready") for p in paths)
                if ch.wanted and running:
                    ch.state = "sending" if ch.ready else "starting"
                sub = by_name.get(ch.server_paths["sub"])
                nbytes = int((sub or {}).get("inboundBytes", (sub or {}).get("bytesReceived", 0)) or 0)
                if ch.ready and ch._bytes and nbytes >= ch._bytes[1] and t > ch._bytes[0]:
                    ch.bitrate_kbps = (nbytes - ch._bytes[1]) * 8 / (t - ch._bytes[0]) / 1000
                elif not ch.ready:
                    ch.bitrate_kbps = 0.0
                ch._bytes = (t, nbytes) if ch.ready else None

    def status(self) -> dict:
        host = self.hosts[0] if self.hosts else "127.0.0.1"
        with self.lock:
            chans = [c.status(host, self.cfg.user) for c in self.channels]
        return {
            "schema": STATUS_SCHEMA,
            "running": not self.shutdown.is_set(),
            "updated": _iso(time.time()),
            "updated_unix": round(time.time(), 3),
            "started": _iso(self.started),
            "brand": self.brand.key,
            "mode": self.cfg.mode,
            "host": host,
            "listen": self.cfg.listen if self.cfg.listen not in ("", "0.0.0.0") else None,
            "lan_hosts": self.hosts,
            "rtsp_ports": self.public_ports(),
            "transports": ["tcp"] if (self.cfg.tcp_only or self.proxied) else ["udp", "tcp"],
            "auth": bool(self.cfg.user),
            "control_port": self.cfg.control_port,
            "mediamtx": {"version": self.mtx_version, "api_port": self.api_port,
                         "pid": self.mtx.pid if self.mtx else None},
            "channels": chans,
        }

    def write_status(self, final: bool = False) -> None:
        # an instance that failed to start must not overwrite the status of the one running
        if not self.cfg.status_file or not self.owns_status:
            return
        st = self.status()
        if final:
            st["running"] = False
            st["mediamtx"]["pid"] = None
            for c in st["channels"]:
                c.update(state="stopped", sending=False, readers=0, fps=0.0, bitrate_kbps=0.0, pid=None)
        path = Path(self.cfg.status_file)
        tmp = path.with_name(path.name + ".tmp")
        # a reader holding the file open (Windows) makes the replace fail: the next tick writes it,
        # but the final status has no next tick, so it is retried for up to two seconds
        for _ in range(20 if final else 1):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
                return
            except OSError:
                if final:
                    time.sleep(0.1)
        if final:            # gave up: readers judge by updated_unix (docs/CAMERA_SIMULATOR.md section 6)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def request_shutdown(self) -> None:
        """Stop soon: the main loop sees the event; a pre-encode in progress is cut short.
        Set under the lock: an encoder is started under it only while the event is clear."""
        with self.lock:
            self.shutdown.set()
        self._kill_encoders()

    def close(self) -> None:
        with self.lock:      # a start request checks the event under the lock before it spawns
            self.shutdown.set()
            procs = [c.proc for c in self.channels] + list(self._encoders)
            for c in self.channels:
                c.wanted, c.proc, c.state = False, None, "stopped"
        for p in procs:
            _kill(p)
        if self.proxy:
            self.proxy.stop()
        _kill(self.mtx)
        try:     # only its own: a second instance that failed (control port in use) wrote none
            if self.conf_path:
                self.conf_path.unlink()
        except OSError:
            pass
        self.write_status(final=True)
        if self.http:
            self.http.shutdown()
            self.http.server_close()


# ---------------------------------------------------------------------------
# Control and status over HTTP (127.0.0.1 only)

class _ControlHandler(BaseHTTPRequestHandler):
    server_version = "fake-cameras"
    sup: Supervisor   # set on the subclass made by _make_control_server

    def log_message(self, fmt, *args):   # quiet
        pass

    def _send(self, code: int, obj: dict, cors: bool = False) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cors:   # read-only status for a dashboard page; carries no password
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        """Only names of this PC: a page whose own name was re-pointed at 127.0.0.1 (DNS
        rebinding) is same-origin to the browser and could send the control header."""
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
            self._send(403, {"error": "this API answers only to 127.0.0.1"})
            return False
        return True

    def do_GET(self):
        if not self._host_ok():
            return
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/status", ""):
            self._send(200, self.sup.status(), cors=True)
        elif path in ("/mediamtx/paths", "/mediamtx/rtspsessions"):
            # what check_codecs needs from mediamtx (tracks, reader transports); the mediamtx API
            # itself has a per-run login.  A custom header: a web page cannot send it cross-origin.
            if self.headers.get(CONTROL_HEADER) != "1":
                self._send(403, {"error": f"missing header {CONTROL_HEADER}: 1"})
                return
            what = path.rsplit("/", 1)[1]
            try:
                self._send(200, self.sup.api_get(f"/v3/{what}/list?itemsPerPage=1000"))
            except (OSError, ValueError) as e:
                self._send(502, {"error": f"mediamtx API: {e}"})
        else:
            self._send(404, {"error": "unknown path"})

    def do_POST(self):
        try:   # read the body first: answering with it unread makes Windows reset the connection
            length = min(int(self.headers.get("Content-Length") or 0), 65536)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        if not self._host_ok():
            return
        if self.headers.get(CONTROL_HEADER) != "1":
            self._send(403, {"error": f"missing header {CONTROL_HEADER}: 1"})
            return
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._send(400, {"error": "body is not a JSON object"})
            return
        path = self.path.split("?")[0].rstrip("/")
        if path == "/shutdown":
            self.sup.request_shutdown()     # before answering: the caller may check right away
            self._send(200, {"ok": True})
            return
        m = re.match(r"^/channels/([\w-]+)/(start|stop)$", path)
        if not m:
            self._send(404, {"error": "unknown path"})
            return
        cam, action = m.groups()
        try:
            if action == "stop":
                self.sup.stop_channel(cam)
            else:
                self.sup.start_channel(cam, body.get("codec"))
        except KeyError:
            self._send(404, {"error": f"no channel {cam}"})
            return
        except FakeCamError as e:
            self._send(400, {"error": str(e)})
            return
        except Exception as e:        # noqa: BLE001 - answer rather than drop the connection
            self._send(500, {"error": f"{type(e).__name__}: {e}"})
            return
        st = self.sup.status()
        self._send(200, {"ok": True, "channel": next(c for c in st["channels"] if c["id"] == cam)})


class _ControlServer(ThreadingHTTPServer):
    daemon_threads = True
    # HTTPServer sets SO_REUSEADDR, which on Windows lets a second instance bind the same port
    allow_reuse_address = os.name != "nt"


def _make_control_server(sup, port: int) -> ThreadingHTTPServer:
    handler = type("Handler", (_ControlHandler,), {"sup": sup})
    try:
        srv = _ControlServer(("127.0.0.1", port), handler)
    except OSError as e:
        raise FakeCamError(f"control port {port} is in use ({e}). Is fake_cameras already running? "
                           "Use --status, --stop, --start or --shutdown, or pick another --control-port") from None
    return srv


def control_request(port: int, method: str, path: str, body: dict | None = None, timeout: float = 120) -> dict:
    data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={CONTROL_HEADER: "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error", str(e))
        except ValueError:
            msg = str(e)
        raise FakeCamError(msg) from None
    except (urllib.error.URLError, OSError) as e:
        raise FakeCamError(f"no fake_cameras instance answers on 127.0.0.1:{port} ({e})") from None
    except (http.client.HTTPException, ValueError) as e:   # not HTTP, or not JSON: a traceback before
        raise FakeCamError(f"what answers on 127.0.0.1:{port} is not fake_cameras ({e!r})") from None


# ---------------------------------------------------------------------------
# CLI

def parse_size(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)[xX](\d+)", text.strip())
    if not m:
        raise argparse.ArgumentTypeError("size must look like 640x360")
    w, h = int(m.group(1)), int(m.group(2))
    if w < 16 or h < 16 or w % 2 or h % 2:
        raise argparse.ArgumentTypeError("width and height must be even and at least 16")
    return w, h


def parse_codecs(text: str) -> tuple[str, ...]:
    codecs = tuple(c.strip().lower().replace("hevc", "h265").replace("avc", "h264") for c in text.split(",") if c.strip())
    bad = [c for c in codecs if c not in CODECS]
    if not codecs or bad:
        raise argparse.ArgumentTypeError("codec must be h264, h265 or a comma list of them")
    return codecs


def default_font() -> str | None:
    for f in FONT_CANDIDATES:
        if os.path.isfile(f):
            return f
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Fake IP cameras / NVR over RTSP (mediamtx + FFmpeg). See docs/CAMERA_SIMULATOR.md.")
    g = p.add_argument_group("control a running instance")
    one = g.add_mutually_exclusive_group()     # "--stop cam1 --start cam2" used to stop cam1 only
    one.add_argument("--stop", metavar="CAMS", help="stop channels: cam3, cam1,cam2 or all")
    one.add_argument("--start", metavar="CAMS", help="(re)start channels; with --codec, switch their codec")
    one.add_argument("--status", action="store_true", help="print the channel table (--json: raw JSON)")
    one.add_argument("--shutdown", action="store_true", help="stop the running instance")
    g.add_argument("--json", action="store_true", help="with --status: print the raw status JSON")
    r = p.add_argument_group("run")
    r.add_argument("--brand", choices=sorted(BRANDS), default="hikvision")
    r.add_argument("--channels", type=int, default=4, help="number of cameras / NVR channels (default 4)")
    r.add_argument("--codec", type=parse_codecs, default=None,
                   help="h264 (default), h265, or a comma list cycled over the channels, e.g. h264,h265")
    r.add_argument("--user", default="", help="readers must log in with this user (default: no login)")
    r.add_argument("--password", default="")
    r.add_argument("--auth", choices=AUTH_MODES, default="basic",
                   help="how readers log in: basic (default; mediamtx checks it), digest or digest-sha256 (the "
                        "proxy checks it, as Hikvision and Dahua cameras do by default; any character in the login)")
    r.add_argument("--port", type=int, default=DEFAULT_PORT, help="RTSP port (default 8554; per-port brands use port..port+N-1)")
    r.add_argument("--listen", default="", help="address to accept RTSP on (default: every interface)")
    r.add_argument("--rtp-port", type=int, default=DEFAULT_RTP_PORT, help="UDP RTP port, RTCP is the next one (default 8000)")
    r.add_argument("--tcp-only", action="store_true", help="serve RTSP over TCP only (no UDP ports)")
    r.add_argument("--control-port", type=int, default=DEFAULT_CONTROL_PORT, help="127.0.0.1 control/status port (default 9980)")
    r.add_argument("--input", action="append", metavar="SRC",
                   help="video file, folder, glob, 'testsrc', or 'webcam' (the DirectShow camera named by "
                        f"{WEBCAM_ENV}; also dshow:video=NAME); repeat for more "
                        "(default: recordings in the work dir, else testsrc)")
    r.add_argument("--names", default="", help="comma-separated labels shown after camN, e.g. Gate,Dock")
    r.add_argument("--size", type=parse_size, default=(640, 360), help="frame size (default 640x360, a typical sub-stream)")
    r.add_argument("--webcam-size", type=parse_size, default=None,
                   help="frame size of a webcam channel (default: --size); 1280x720 for the door check, with "
                        f"{WEBCAM_OPTS_ENV}=-video_size 1280x720 so the camera itself captures that much")
    r.add_argument("--fps", type=int, default=15, help="frames per second, 1..120 (default 15)")
    r.add_argument("--bitrate", type=int, default=0, help="kbit/s per stream (default: from codec and size)")
    r.add_argument("--mode", choices=("live", "copy"), default="live",
                   help="live: encode in real time with clock overlay; copy: pre-encode a loop once, stream with -c copy")
    r.add_argument("--loop-seconds", type=float, default=20.0, help="copy mode: length of the pre-encoded loop")
    r.add_argument("--no-main", dest="main", action="store_false", help="publish only the sub-stream path")
    r.add_argument("--font", default=None, help="TrueType font for the overlay (default: Arial on Windows)")
    r.add_argument("--font-scale", type=float, default=1.0, help="overlay text size; 1.0 = a tenth of the frame height")
    r.add_argument("--encoder-h264", default=None, help="FFmpeg encoder for H.264 (default libx264)")
    r.add_argument("--encoder-h265", default=None, help="FFmpeg encoder for H.265 (default libx265)")
    r.add_argument("--ffmpeg", default=None, help="path to ffmpeg (else SAYGUARD_FFMPEG, PATH, work dir tools/)")
    r.add_argument("--mediamtx", default=None, help="path to mediamtx (else SAYGUARD_MEDIAMTX, PATH, work dir tools/)")
    r.add_argument("--status-file", default=None,
                   help="status JSON file (default: <work dir>/fake_cameras/status.json, "
                        "or status-<control port>.json with another --control-port)")
    r.add_argument("--run-dir", default=None,
                   help="folder for the mediamtx config and the logs (default: <work dir>/fake_cameras/run-<control port>)")
    r.add_argument("--duration", type=float, default=0, help="stop after this many seconds (default: run until Ctrl+C)")
    return p


def check_port(flag: str, port: int) -> None:
    if not 1 <= port <= 65535:
        raise FakeCamError(f"{flag} must be 1..65535, not {port}")


def check_numbers(a: argparse.Namespace) -> None:
    """The numbers of a run, before anything starts: out of range they used to end in a
    traceback, or (--loop-seconds 0) in a pre-encode that never ended."""
    if a.channels < 1 or a.channels > 64:
        raise FakeCamError(f"--channels must be 1..64, not {a.channels}")
    check_port("--port", a.port)
    check_port("--control-port", a.control_port)
    if BRANDS[a.brand].per_port and a.port + a.channels - 1 > 65535:
        raise FakeCamError(f"--brand {a.brand} uses one port per channel: --port {a.port} with {a.channels} "
                           f"channels would need ports up to {a.port + a.channels - 1}; the last must be 65535 or less")
    if not 2 <= a.rtp_port <= 65534 or a.rtp_port % 2:
        raise FakeCamError(f"--rtp-port must be an even number 2..65534 (mediamtx wants it even; RTCP uses the "
                           f"next port), not {a.rtp_port}")
    if not 1 <= a.fps <= 120:
        raise FakeCamError(f"--fps must be 1..120, not {a.fps}")
    for flag, value in (("--loop-seconds", a.loop_seconds), ("--font-scale", a.font_scale)):
        if not (math.isfinite(value) and value > 0):
            raise FakeCamError(f"{flag} must be a number above 0, not {value:g}")
    if a.loop_seconds > MAX_LOOP_SECONDS:            # 1e9 was accepted: a pre-encode of 31 years
        raise FakeCamError(f"--loop-seconds must be {MAX_LOOP_SECONDS:g} or less, not {a.loop_seconds:g}")
    if a.mode == "copy" and a.loop_seconds * a.fps < 1:      # live mode has no loop
        raise FakeCamError(f"--loop-seconds {a.loop_seconds:g} is shorter than one frame at --fps {a.fps}")
    if a.bitrate < 0:
        raise FakeCamError(f"--bitrate must be 0 (from codec and size) or more, not {a.bitrate}")
    if not (math.isfinite(a.duration) and a.duration >= 0):
        raise FakeCamError(f"--duration must be 0 (until stopped) or more, not {a.duration:g}")


def settings_from_args(a: argparse.Namespace) -> Settings:
    check_numbers(a)
    if bool(a.user) != bool(a.password):
        raise FakeCamError("give both --user and --password, or neither")
    if a.auth in CHECKED_BY_PROXY:
        if not a.user:
            raise FakeCamError(f"--auth {a.auth} needs --user and --password")
        if a.brand == "xmeye":
            raise FakeCamError("--auth: XMEye carries the user name and password in the URL path, not in a login; "
                               "leave --auth at basic")
    for what, value in (("--user", a.user), ("--password", a.password)):
        if a.auth in CHECKED_BY_PROXY and CONTROL_RE.search(value):
            raise FakeCamError(f"{what}: no control characters (line breaks, tabs)")
        if a.auth == "basic" and value and not CREDENTIAL_RE.match(value):
            raise FakeCamError(f"{what}: mediamtx accepts only letters, digits and {CREDENTIAL_CHARS} "
                               "(--auth digest takes any character)")
    codecs = a.codec or ("h264",)
    inputs = tuple(expand_inputs(a.input))
    check_device_inputs(list(inputs), a.channels, a.mode)
    ffmpeg = find_tool("ffmpeg", a.ffmpeg)
    mediamtx = find_tool("mediamtx", a.mediamtx)
    encoders = {"h264": a.encoder_h264 or DEFAULT_ENCODER["h264"], "h265": a.encoder_h265 or DEFAULT_ENCODER["h265"]}
    available = ffmpeg_encoders(ffmpeg)
    for c in set(codecs):
        if encoders[c] not in available:
            raise FakeCamError(
                f"{ffmpeg} has no {encoders[c]} encoder. The bench needs an FFmpeg build with libx264/libx265 "
                f"(docs/CAMERA_SIMULATOR.md), or name another encoder with --encoder-{c}")
    font = a.font or default_font()
    if a.font and not os.path.isfile(a.font):
        raise FakeCamError(f"--font {a.font}: no such file")
    base = work_dir() / "fake_cameras"
    return Settings(
        brand=a.brand, channels=a.channels, codecs=codecs, user=a.user, password=a.password, auth=a.auth, port=a.port,
        listen=a.listen, rtp_port=a.rtp_port, tcp_only=a.tcp_only, control_port=a.control_port,
        inputs=inputs, names=tuple(n.strip() for n in a.names.split(",")) if a.names else (),
        width=a.size[0], height=a.size[1], webcam_size=a.webcam_size, fps=a.fps, bitrate_k=a.bitrate, mode=a.mode,
        loop_seconds=a.loop_seconds, main=a.main, font=font, font_scale=a.font_scale,
        encoders=tuple(encoders.items()), available_encoders=tuple(sorted(available)),
        ffmpeg=str(ffmpeg), mediamtx=str(mediamtx),
        runtime_dir=a.run_dir or str(base / f"run-{a.control_port}"),
        status_file=a.status_file or str(base / default_status_name(a.control_port)))


def default_status_name(control_port: int) -> str:
    """status.json for the usual instance; another control port means another instance, which
    must not write over the first one's status every second."""
    return "status.json" if control_port == DEFAULT_CONTROL_PORT else f"status-{control_port}.json"


def print_table(st: dict) -> None:
    print(f"{st['brand']}  mode={st['mode']}  host={st['host']}  ports={st['rtsp_ports']}  "
          f"auth={'on' if st['auth'] else 'off'}  running={st['running']}")
    print(f"{'id':6} {'state':10} {'codec':5} {'readers':>7} {'frames':>8} {'fps':>6} {'kbit/s':>8}  sub-stream URL")
    for c in st["channels"]:
        print(f"{c['id']:6} {c['state']:10} {c['codec']:5} {c['readers']:>7} {c['frames_sent']:>8} "
              f"{c['fps']:>6.1f} {c['bitrate_kbps']:>8.1f}  {c['url_sub']}")
        if c.get("last_error") and c["state"] != "sending":
            print(f"       last error: {c['last_error']}")


def _cams(text: str, port: int) -> list[str]:
    if text.strip().lower() == "all":
        return [c["id"] for c in control_request(port, "GET", "/status")["channels"]]
    return [c.strip() for c in text.split(",") if c.strip()]


def run_client(a: argparse.Namespace) -> int:
    port = a.control_port
    check_port("--control-port", port)
    if a.status:
        st = control_request(port, "GET", "/status", timeout=10)
        if a.json:
            print(json.dumps(st, indent=1, ensure_ascii=False))
        else:
            print_table(st)
        return 0
    if a.shutdown:
        control_request(port, "POST", "/shutdown", timeout=10)
        print("shutdown requested")
        return 0
    action = "stop" if a.stop else "start"
    if a.start and a.codec and len(set(a.codec)) > 1:      # used to take the first one silently
        raise FakeCamError(f"--start switches to one codec, not {','.join(a.codec)}: give --codec h264 or h265")
    body = {"codec": a.codec[0]} if (a.start and a.codec) else {}
    for cam in _cams(a.stop or a.start, port):
        # a copy-mode codec switch answers once its loop clip is encoded, which can take minutes
        ch = control_request(port, "POST", f"/channels/{cam}/{action}", body, timeout=900)["channel"]
        print(f"{cam}: {ch['state']} ({ch['codec']})")
    return 0


def client_command(control_port: int) -> str:
    """The command that reaches this instance: another control port has to be named."""
    extra = "" if control_port == DEFAULT_CONTROL_PORT else f" --control-port {control_port}"
    return "python scripts/fake_cameras.py" + extra


def run(cfg: Settings, duration: float = 0) -> int:
    sup = Supervisor(cfg)

    def on_signal(*_):
        sup.request_shutdown()

    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)
    try:
        sup.start()
        if sup.shutdown.is_set():            # asked to stop while it was starting (pre-encode)
            print("stopped before the cameras started", flush=True)
            return 0
        brand = sup.brand
        print(f"{brand.label}: {cfg.channels} channel(s), {','.join(cfg.codecs)}, {cfg.width}x{cfg.height}@{cfg.fps}, "
              f"mode {cfg.mode}, input {', '.join(sorted({Path(i).name for i in cfg.inputs}))}", flush=True)
        if sup.proxied:
            print("  (served through the proxy, RTSP over TCP only)")
        hosts = sup.hosts or ["127.0.0.1"]
        how = f" ({cfg.auth}, {CHECKED_BY_PROXY[cfg.auth]})" if cfg.auth in CHECKED_BY_PROXY else " (basic)"
        print(f"  this PC: {', '.join(hosts)}; readers log in as {cfg.user!r}{how}" if cfg.user else
              f"  this PC: {', '.join(hosts)}; no login")
        for ch in sup.channels:
            print(f"  {ch.cam_id}: " + "  ".join(f"{s} rtsp://{hosts[0]}:{ch.port}{redact_url(p)}"
                                                  for s, p in ch.client_paths.items()))
        print(f"  status: http://127.0.0.1:{cfg.control_port}/status and {cfg.status_file}")
        cli = client_command(cfg.control_port)
        print(f"  stop/start one: {cli} --stop cam1 / {cli} --start cam1;  Ctrl+C quits", flush=True)
        end = time.monotonic() + duration if duration else None
        while not sup.shutdown.wait(0.25):
            sup.tick()
            if end and time.monotonic() >= end:
                break
    except KeyboardInterrupt:
        pass
    finally:
        sup.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        if a.stop or a.start or a.status or a.shutdown:
            return run_client(a)
        return run(settings_from_args(a), a.duration)
    except FakeCamError as e:
        print(f"fake_cameras: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

"""B6 (#33): what the camera dialog's connection test tells the owner, and the picture it shows.

- check_access asks a real (in-process) RTSP or HTTP server on 127.0.0.1 over a real socket, so the request
  line, the Basic and Digest answers and the status codes are what a camera would see and send.
- probe_camera_connection: the three outcomes (unreachable, bad_credentials, no_video) come from that check
  before FFmpeg opens anything; the wait for a whole frame and the pixelation run on synthetic frames.
- The end-to-end tests read B2's fake cameras (mediamtx and FFmpeg, as in test_fake_cameras.py) and are
  skipped where those are not installed (CI): an H.265 stream joined between key frames must give a whole
  picture, not FFmpeg's grey fill, and an H.264 stream must not time out while it waits for a key frame.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from sayguard import cameras, cctv
from sayguard.cctv import (GREY_SHARE, build_rtsp_url, check_access, grey_share, mosaic,
                           probe_camera_connection)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fake_cameras as fc  # noqa: E402

USER, PASSWORD = "admin", "p@ss:w/rd#1"           # characters that change a URL when left raw
PW_ENC = "p%40ss%3Aw%2Frd%231"


# ---------------------------------------------------------------------------- a camera on 127.0.0.1
class Camera:
    """A threaded TCP server that answers each request head with answer(head, conn) -> (status, headers), conn
    being a dict kept per connection.  keep_alive: it serves the next request on the same connection (as RTSP
    servers do), else it closes after each answer.  Records every request head it got, and how many connections.
    framing: how the answer's body is delimited: "length" (Content-Length), "none" (no length: an HTTP body runs
    to the end of the connection, which closes after it) or "chunked" (Transfer-Encoding: chunked)."""

    def __init__(self, answer, http: bool = False, raw: bytes | None = None, silent: bool = False,
                 keep_alive: bool = False, body: bytes = b"", framing: str = "length"):
        self.heads: list[str] = []
        self.connections = 0
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                outer.connections += 1
                conn: dict = {}
                data = b""
                self.request.settimeout(5)
                while True:
                    try:
                        while b"\r\n\r\n" not in data:
                            chunk = self.request.recv(4096)
                            if not chunk:
                                return
                            data += chunk
                    except OSError:
                        return
                    head, _, data = data.partition(b"\r\n\r\n")
                    head = head.decode("latin-1")
                    outer.heads.append(head)
                    if silent:
                        time.sleep(2)
                        return
                    if raw is not None:
                        self.request.sendall(raw)
                        return
                    status, headers = answer(head, conn)
                    proto = "HTTP/1.1" if http else "RTSP/1.0"
                    text = {200: "OK", 401: "Unauthorized", 404: "Not Found", 500: "Internal Server Error"}[status]
                    lines = [f"{proto} {status} {text}", "CSeq: 1"] + headers
                    payload = body
                    if framing == "length":
                        lines.append(f"Content-Length: {len(body)}")
                    elif framing == "chunked":
                        lines.append("Transfer-Encoding: chunked")
                        payload = (f"{len(body):x}\r\n".encode() + body + b"\r\n" if body else b"") + b"0\r\n\r\n"
                    self.request.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + payload)
                    if not keep_alive or framing == "none":
                        return

        socketserver.ThreadingTCPServer.allow_reuse_address = False
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def camera():
    made = []

    def make(answer=None, **kw):
        cam = Camera(answer or (lambda head, conn: (200, [])), **kw)
        made.append(cam)
        return cam

    yield make
    for cam in made:
        cam.close()


def auth_of(head: str) -> str | None:
    m = re.search(r"^Authorization: (.*)$", head, re.M)
    return m.group(1) if m else None


def basic_camera(head: str, conn: dict):
    expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    if auth_of(head) == expected:
        return 200, []
    return 401, ['WWW-Authenticate: Basic realm="ipcam"']


def digest_camera(qop: bool, algorithm: str = "MD5", per_connection: bool = False, qop_offer: str = "auth",
                  realm: str = "IP Camera(C1234)"):
    """Checks the Digest answer the way a camera does: from the realm, the nonce and the password it knows.
    per_connection: a new nonce for every connection, valid only on it (live555, which many cameras run).
    realm: as the camera knows it; sent as a quoted string ('"' and '\\' escaped)."""

    def H(s):
        # over the bytes the camera sent: the head goes out Latin-1 encoded (Camera), so a realm string here stands
        # for its Latin-1 bytes; ASCII hashes the same either way
        return hashlib.new("md5" if algorithm == "MD5" else "sha256", s.encode("latin-1")).hexdigest()

    def answer(head: str, conn: dict):
        nonce = conn.setdefault("nonce", os.urandom(6).hex()) if per_connection else "4e4d3a6b7c"
        sent_realm = realm.replace("\\", "\\\\").replace('"', '\\"')
        challenge = f'Digest realm="{sent_realm}", nonce="{nonce}"' + (f', qop="{qop_offer}"' if qop else "") + \
            ("" if algorithm == "MD5" else f", algorithm={algorithm}")
        auth = auth_of(head) or ""
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', auth[len("Digest "):])) if auth.startswith("Digest ") else {}
        method, uri = head.split("\r\n")[0].split(" ")[:2]
        if p.get("uri") == uri and p.get("username") == USER and p.get("nonce") == nonce:
            ha1, ha2 = H(f"{USER}:{realm}:{PASSWORD}"), H(f"{method}:{uri}")
            want = (H(f"{ha1}:{nonce}:{p.get('nc')}:{p.get('cnonce')}:auth:{ha2}") if qop
                    else H(f"{ha1}:{nonce}:{ha2}"))
            if p.get("response") == want and (not qop or p.get("qop") == "auth"):
                return 200, []
        return 401, [f"WWW-Authenticate: {challenge}", 'WWW-Authenticate: Basic realm="never-used"']
    return answer


def url(cam, password=PW_ENC, path="/Streaming/Channels/102", scheme="rtsp"):
    creds = f"{USER}:{password}@" if password is not None else ""
    return f"{scheme}://{creds}127.0.0.1:{cam.port}{path}"


# ---------------------------------------------------------------------------- check_access
def test_basic_login_right_and_wrong(camera):
    cam = camera(basic_camera)
    assert check_access(url(cam)) == ("ok", 200)
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)
    assert check_access(url(cam, password=None)) == ("unauthorized", 401)     # none typed: still "refused"
    # the request line is the absolute URL without the user info: the password goes only in the header
    first = cam.heads[0].split("\r\n")[0]
    assert first == f"DESCRIBE rtsp://127.0.0.1:{cam.port}/Streaming/Channels/102 RTSP/1.0"
    assert all("p@ss" not in h.split("\r\n")[0] and PW_ENC not in h for h in cam.heads)
    assert auth_of(cam.heads[0]) is None                     # nothing sent before the camera asks for it


@pytest.mark.parametrize("qop", [False, True], ids=["rfc2069", "qop-auth"])
@pytest.mark.parametrize("algorithm", ["MD5", "SHA-256"])
def test_digest_login_right_and_wrong(camera, qop, algorithm):
    """Hikvision and Dahua cameras offer Digest; when both are offered, the password is never sent in Basic.
    An RTSP server keeps the connection open after its 401 (keep_alive), and the answer goes on it.  One that
    closes it gets the answer on a new connection, where a 401 may only mean the nonce belonged to the old one:
    that is left to FFmpeg ("unknown"), which then reports no picture rather than a wrong password."""
    cam = camera(digest_camera(qop, algorithm), keep_alive=True)
    assert check_access(url(cam)) == ("ok", 200)
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)
    assert not any((auth_of(h) or "").startswith("Basic") for h in cam.heads)
    closing = camera(digest_camera(qop, algorithm))
    assert check_access(url(closing)) == ("ok", 200)
    assert check_access(url(closing, password="wrong")) == ("unknown", 401)


@pytest.mark.parametrize("qop", [False, True], ids=["rfc2069", "qop-auth"])
def test_digest_nonce_of_one_connection_is_answered_on_it(camera, qop):
    """Round 1 of the review: live555 (many cameras and NVRs) keeps the Digest nonce per connection.  The answer
    went on a new connection, which knew no nonce, so the right password read as 'wrong'.  It goes on the same one
    now, as FFmpeg does."""
    cam = camera(digest_camera(qop, per_connection=True), keep_alive=True)
    assert check_access(url(cam)) == ("ok", 200)
    assert cam.connections == 1 and len(cam.heads) == 2
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)


def test_a_camera_that_closes_after_its_challenge_is_asked_again_on_a_new_connection(camera):
    """HTTP cameras and some RTSP servers close the connection after the 401: the answer then goes on a new one."""
    cam = camera(basic_camera, keep_alive=False, body=b"<html>401</html>")
    assert check_access(url(cam)) == ("ok", 200)
    assert cam.connections == 2


@pytest.mark.parametrize("challenge", ["auth-int", "md5-sess"])
def test_a_challenge_answered_only_in_part_is_not_called_a_wrong_password(camera, challenge):
    """Only qop auth-int offered, or Digest MD5-sess with Basic: SayGuard's answer may be refused although the
    password is right, so the camera's 401 is left to FFmpeg ("unknown") instead of saying 'wrong password'."""
    if challenge == "auth-int":
        answer = digest_camera(True, per_connection=True, qop_offer="auth-int")
    else:
        def answer(head, conn):
            return 401, ['WWW-Authenticate: Digest realm="r", nonce="n", algorithm=MD5-sess',
                         'WWW-Authenticate: Basic realm="r"']
    cam = camera(answer, keep_alive=True)
    assert check_access(url(cam)) == ("unknown", 401)
    # round 2 of the review: Digest offered (even one SayGuard cannot answer) means the password never goes out in
    # clear-text Basic, which FFmpeg would not send either
    assert not any((auth_of(h) or "").startswith("Basic") for h in cam.heads)


def test_only_a_sure_refusal_is_a_wrong_password(camera):
    """Round 3 of the review: three 401s to the right password that SayGuard called 'wrong', so the camera could
    never be added.  Now each goes to FFmpeg ("unknown"):
    - the second 401 says stale=true (RFC 7616: the password was right, the nonce had expired);
    - a camera that hands out a nonce per connection and closes it after the 401, so the answer goes on a new
      connection that never had that nonce."""
    def stale(head, conn):
        n = conn.setdefault("n", 0)
        conn["n"] = n + 1
        return 401, [f'WWW-Authenticate: Digest realm="r", nonce="{os.urandom(4).hex()}"' + (", stale=true" if n else "")]
    cam = camera(stale, keep_alive=True)
    assert check_access(url(cam)) == ("unknown", 401)
    cam = camera(digest_camera(False, per_connection=True), keep_alive=False)       # closes without a word
    assert check_access(url(cam)) == ("unknown", 401) and cam.connections >= 2


def test_a_camera_that_says_it_closes_after_its_challenge_tells_a_wrong_password(camera):
    """Review round 4: an RTSP camera that closes after its Digest 401 was 'unknown', so a wrong password read
    as 'no picture'.  One that says so (Connection: close) must take its nonce on a new connection, or no client
    could log in: a 401 to the answer there is a wrong password."""
    inner = digest_camera(False)                     # one nonce, good on any connection

    def answer(head, conn):
        status, headers = inner(head, conn)
        return status, headers + (["Connection: close"] if status == 401 else [])
    cam = camera(answer, keep_alive=False)
    assert check_access(url(cam)) == ("ok", 200)
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)


def test_a_401_with_a_large_body_keeps_its_connection(camera):
    """The check reads (and drops) a body up to BODY_MAX to keep the connection: a 20 KB error page after the 401
    does not move the answer to a new connection, where a per-connection nonce would not be known."""
    cam = camera(digest_camera(False, per_connection=True), keep_alive=True, body=b"x" * 20000)
    assert check_access(url(cam)) == ("ok", 200) and cam.connections == 1
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)


def test_a_web_server_on_the_rtsp_port_is_a_wrong_port(camera):
    """Review round 4: an RTSP URL whose port leads to a web server (it answers 'HTTP/1.1 400'): no camera
    there, so 'check the port' (no_answer) rather than 'the codec may not be supported'."""
    cam = camera(lambda head, conn: (500, []), http=True)
    assert check_access(url(cam)) == ("silent", None)


def test_several_challenges_on_one_header_line(camera):
    """RFC 7235 allows 'Digest realm=.., nonce=.., Basic realm=..' on one line: the Basic realm used to overwrite
    the Digest one, so the right password read as 'wrong'."""
    inner = digest_camera(False, per_connection=True)

    def answer(head, conn):
        status, headers = inner(head, conn)
        if status == 401:
            headers = [headers[0] + ', Basic realm="other"']           # both on one line
        return status, headers
    cam = camera(answer, keep_alive=True)
    assert check_access(url(cam)) == ("ok", 200)
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)
    assert cctv._challenges([("www-authenticate", 'Digest realm="a, b", nonce="n", qop="auth", Basic realm="c"')]) \
        == [("digest", {"realm": "a, b", "nonce": "n", "qop": "auth"}), ("basic", {"realm": "c"})]


def test_a_control_character_never_reaches_a_header(camera):
    """Round 3 of the review: a user name with CR LF went into the Digest username="..." as it was, and started a
    header of the caller's choosing on the tested host.  The API refuses it (test_camera_api); this layer does not
    put it into any header either."""
    cam = camera(digest_camera(False, per_connection=True), keep_alive=True)
    evil = f"rtsp://admin%0D%0AX-Injected:%201:{PW_ENC}@127.0.0.1:{cam.port}/live"
    assert check_access(evil) == ("unknown", 401)
    assert not any("X-Injected" in h for h in cam.heads)
    assert cctv._authorization("DESCRIBE", "rtsp://h/", "a\nb", "p", [("basic", {})]) == (None, False)


def test_a_fault_in_the_check_is_logged_without_the_password(monkeypatch, opened, caplog):
    secret_url = "rtsp://admin:Zq7secretpw@192.0.2.10/live"

    def broken(u):
        raise RuntimeError(f"check broke on {u}")
    monkeypatch.setattr(cctv, "check_access", broken)
    opened["cap"] = FakeCap([scene(1)])
    caplog.set_level("DEBUG")
    assert probe_camera_connection(secret_url, blur=False)["ok"]
    assert any("check broke" in r.getMessage() for r in caplog.records)
    assert not any("Zq7secretpw" in r.getMessage() for r in caplog.records)


def test_a_body_that_trickles_in_cannot_hold_the_check(monkeypatch):
    """Round 2 of the review: the body after the head was read with no deadline, one byte per socket timeout, so a
    slow or hostile answer could hold the probe lock (and every dialog's test) for hours."""
    monkeypatch.setattr(cctv, "ASK_TIMEOUT_S", 1.0)

    class Trickle(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                self.request.recv(4096)
                self.request.sendall(b"RTSP/1.0 404 Not Found\r\nCSeq: 1\r\nContent-Length: 8\r\n\r\n")
                for _ in range(8):
                    time.sleep(0.8)
                    self.request.sendall(b"x")
            except OSError:
                pass

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Trickle)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        t0 = time.perf_counter()
        assert check_access(f"rtsp://admin:pw@127.0.0.1:{srv.server_address[1]}/live") == ("not_found", 404)
        assert time.perf_counter() - t0 < 2.0
    finally:
        srv.shutdown()
        srv.server_close()


def _serve(handler_cls):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler_cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_a_head_that_trickles_in_cannot_hold_the_check(monkeypatch):
    """Lead's first review of PR #83, item 3: the head was read with a 0.05 s floor per read and no deadline, so a
    byte every 50 ms (never a blank line) held the probe lock until HEAD_MAX, minutes, three times over."""
    monkeypatch.setattr(cctv, "ASK_TIMEOUT_S", 1.0)

    class Trickle(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                self.request.recv(4096)
                for _ in range(1000):
                    self.request.sendall(b"R")
                    time.sleep(0.01)
            except OSError:
                pass

    srv = _serve(Trickle)
    try:
        t0 = time.perf_counter()
        assert check_access(f"rtsp://admin:pw@127.0.0.1:{srv.server_address[1]}/live") == ("unknown", None)
        assert time.perf_counter() - t0 < 2.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_whole_check_ends_within_its_budget(monkeypatch):
    """Lead's first review, item 3: up to three requests, each maybe on a new connection, could add up to over a
    minute before FFmpeg even started.  The check has one budget; what it has not decided by then FFmpeg decides."""
    monkeypatch.setattr(cctv, "ASK_TIMEOUT_S", 5.0)
    monkeypatch.setattr(cctv, "PRECHECK_BUDGET_S", 1.0)

    class Slow(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                while self.request.recv(4096):
                    time.sleep(0.6)
                    self.request.sendall(b'RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\nWWW-Authenticate: Basic realm="r"\r\n'
                                         b"Content-Length: 0\r\n\r\n")
            except OSError:
                pass

    srv = _serve(Slow)
    try:
        t0 = time.perf_counter()
        assert check_access(f"rtsp://admin:pw@127.0.0.1:{srv.server_address[1]}/live") == ("unknown", None)
        assert time.perf_counter() - t0 < 1.6
    finally:
        srv.shutdown()
        srv.server_close()


def test_each_address_of_a_name_is_tried_within_the_deadline(monkeypatch):
    """Review round 6, item 5: socket.create_connection gave every address of a name a whole connect timeout (a
    dual-stack name whose IPv6 does not answer: twice the timeout), past the check's deadline."""
    tried = []

    class Blackhole:            # an address that never answers: connect waits out its timeout
        def __init__(self, *a):
            self.t = None

        def settimeout(self, t):
            self.t = t

        def connect(self, addr):
            tried.append(self.t)
            time.sleep(self.t)
            raise socket.timeout("timed out")

        def close(self):
            pass

    addr = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 554))
    monkeypatch.setattr(cctv.socket, "getaddrinfo", lambda *a, **k: [addr] * 3)
    monkeypatch.setattr(cctv.socket, "socket", Blackhole)
    t0 = time.monotonic()
    with pytest.raises(cctv._Unreachable):
        cctv._tcp({"host": "cam.example", "port": 554}, 1.0, t0 + 1.5)
    assert time.monotonic() - t0 < 1.8
    assert len(tried) == 2 and tried[0] == 1.0 and tried[1] < 0.55        # the third address: no time left


@pytest.mark.parametrize("realm", ["Caméra", "大門".encode("utf-8").decode("latin-1")], ids=["latin-1", "utf-8"])
def test_a_realm_that_is_not_ascii_is_left_to_ffmpeg(camera, realm):
    """Lead's first review, item 4: the head is read as Latin-1 and the answer hashed and sent as UTF-8, so for a
    realm with a byte above 0x7F the right password read as a wrong one, and the dialog could not add the camera.
    The camera here hashes the realm's bytes as it sent them, and keeps the connection (as live555 does): the
    check of 36a5367 answers it and gets ("unauthorized", 401) for the right password (review round 6, item 4)."""
    cam = camera(digest_camera(qop=True, realm=realm), keep_alive=True)
    assert check_access(url(cam)) == ("unknown", 401)
    assert len(cam.heads) == 1 and auth_of(cam.heads[0]) is None        # no Digest answer was sent at all


def test_a_realm_with_an_escaped_quote_is_answered_unescaped(camera):
    """Lead's first review, item 4: realm="a\\"b" was kept with its backslash and escaped once more on the way
    back, so the hash used a\\"b, not the camera's a"b."""
    cam = camera(digest_camera(qop=True, realm='Gate "A" \\ North'), keep_alive=True)
    assert check_access(url(cam)) == ("ok", 200)
    assert check_access(url(cam, password="wrong")) == ("unauthorized", 401)
    assert 'realm="Gate \\"A\\" \\\\ North"' in auth_of(cam.heads[-1])
    assert cctv._challenges([("www-authenticate", 'Digest realm="a\\"b", nonce="n"')]) == \
        [("digest", {"realm": 'a"b', "nonce": "n"})]


@pytest.mark.parametrize("framing", ["none", "chunked"])
def test_http_digest_on_a_new_connection_tells_a_wrong_password(camera, framing):
    """Lead's first review, item 2: an HTTP 401 without Content-Length (or chunked) cannot be read to its end, so
    the answer goes on a new connection, as FFmpeg's HTTP client sends it too: a 401 there is a wrong password."""
    cam = camera(digest_camera(qop=True), http=True, keep_alive=True, framing=framing, body=b"<h1>401</h1>")
    assert check_access(url(cam, scheme="http", path="/video.mjpg")) == ("ok", 200)
    assert check_access(url(cam, scheme="http", password="wrong", path="/video.mjpg")) == ("unauthorized", 401)
    assert cam.connections == 4                 # each answer on a new connection


def test_an_answer_with_bare_line_feeds_is_read(camera):
    """Some cheap DVR firmware ends its RTSP lines with LF only (round 2 of the review)."""
    cam = camera(raw=b"RTSP/1.0 200 OK\nCSeq: 1\nContent-Length: 0\n\n")
    assert check_access(url(cam)) == ("ok", 200)
    cam = camera(raw=b"RTSP/1.0 401 Unauthorized\nCSeq: 1\nWWW-Authenticate: Basic realm=\"x\"\n\n")
    assert check_access(url(cam)) == ("unauthorized", 401)


def test_a_stream_the_camera_does_not_have_is_not_found(camera):
    cam = camera(lambda head, conn: (404, []))
    assert check_access(url(cam)) == ("not_found", 404)


def test_an_xmeye_password_in_the_path_is_checked_by_the_camera(camera):
    """XMEye takes the credentials in the path and asks for nothing else: a 401 there is a wrong password."""
    cam = camera(lambda head, conn: (200, []) if "password=right&" in head.split("\r\n")[0] else (401, []))
    xm = f"rtsp://127.0.0.1:{cam.port}/user=admin&password={{}}&channel=1&stream=1.sdp"
    assert check_access(xm.format("right")) == ("ok", 200)
    assert check_access(xm.format("wrong")) == ("unauthorized", 401)


def test_an_address_that_refuses_is_unreachable_without_waiting_for_ffmpeg():
    with socket.socket() as s:                     # a port that was free a moment ago: nobody listens there
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    t0 = time.perf_counter()
    assert check_access(f"rtsp://admin:pw@127.0.0.1:{port}/live")[0] == "unreachable"
    assert time.perf_counter() - t0 < cctv.CONNECT_TIMEOUT_S + 1.0


@pytest.mark.parametrize("address", ["192.168..10", "a" * 64 + ".example"], ids=["empty-label", "long-label"])
def test_a_mistyped_address_is_unreachable(address):
    """'192.168..10' or a label over 63 characters cannot be encoded as a name: a UnicodeError (ValueError), not
    OSError.  It used to escape as a 500 (round 1 of the review)."""
    t0 = time.perf_counter()
    assert check_access(f"rtsp://admin:pw@{address}:554/live")[0] == "unreachable"
    assert time.perf_counter() - t0 < cctv.CONNECT_TIMEOUT_S + 1.0


def test_an_answer_this_check_cannot_read_is_left_to_ffmpeg(camera):
    """Something answered, but not as this check reads RTSP/HTTP (another protocol on a wrong port, or a dialect):
    FFmpeg decides, and fails at once on another protocol.  Only silence is decided here (next test)."""
    cam = camera(raw=b"SSH-2.0-OpenSSH_9.0\r\n\r\n")
    assert check_access(url(cam)) == ("unknown", None)


def test_a_camera_that_never_answers_is_silent(camera, monkeypatch):
    monkeypatch.setattr(cctv, "ASK_TIMEOUT_S", 0.3)
    cam = camera(silent=True)
    t0 = time.perf_counter()
    assert check_access(url(cam)) == ("silent", None)
    assert time.perf_counter() - t0 < 2.0


def test_another_status_leaves_it_to_ffmpeg(camera):
    cam = camera(lambda head, conn: (500, []))
    assert check_access(url(cam)) == ("unknown", 500)


def test_http_streams_are_asked_with_get(camera):
    cam = camera(basic_camera, http=True)
    assert check_access(url(cam, scheme="http", path="/video.mjpg?x=1")) == ("ok", 200)
    assert check_access(url(cam, scheme="http", password="no", path="/video.mjpg")) == ("unauthorized", 401)
    first = cam.heads[0].split("\r\n")
    assert first[0] == "GET /video.mjpg?x=1 HTTP/1.1" and f"Host: 127.0.0.1:{cam.port}" in first


def test_what_is_not_a_network_url_is_not_asked():
    assert check_access("file:///C:/Windows/win.ini") == ("unknown", None)
    assert check_access("0") == ("unknown", None)


def test_port_zero_is_not_taken_for_the_default_port():
    """Review round 8, item 2: ':0' read as 'no port', so the check asked 554, where another camera may answer."""
    assert cctv._endpoint("rtsp://admin:pw@192.0.2.10:0/live") is None
    assert cctv._endpoint("rtsp://admin:pw@192.0.2.10/live")["port"] == 554
    assert check_access("rtsp://admin:pw@192.0.2.10:0/live") == ("unknown", None)


# ---------------------------------------------------------------------------- probe_camera_connection
def scene(seed: int = 1, w: int = 320, h: int = 180) -> np.ndarray:
    """A camera-like picture: texture everywhere, no flat grey."""
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 256, (h // 4, w // 4, 3), dtype=np.uint8)
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_LINEAR)


def greyed(img: np.ndarray, share: float) -> np.ndarray:
    """img with the top `share` of its rows replaced by FFmpeg's flat mid-grey fill."""
    out = img.copy()
    out[: int(round(img.shape[0] * share / 8)) * 8] = 128
    return out


class FakeCap:
    def __init__(self, frames, opened=True):
        self.frames, self.opened, self.reads, self.released = list(frames), opened, 0, False

    def isOpened(self):
        return self.opened

    def read(self):
        self.reads += 1
        if not self.frames:
            return False, None
        return True, self.frames.pop(0)

    def release(self):
        self.released = True


@pytest.fixture
def opened(monkeypatch):
    """What FFmpeg would open: set .cap to a FakeCap; records that the open happened at all."""
    state = {"cap": None, "opens": 0}

    def fake_open(url, timeout_s):
        state["opens"] += 1
        return state["cap"]

    monkeypatch.setattr(cctv, "_open", fake_open)
    return state


def thumb(res) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(base64.b64decode(res["snapshot_jpeg_b64"]), np.uint8), cv2.IMREAD_COLOR)


def same_picture(a: np.ndarray, b: np.ndarray) -> bool:
    """a is b after a JPEG round trip (about 9 levels on these textures); another scene differs by about 80."""
    return np.abs(a.astype(int) - b.astype(int)).mean() < 20


@pytest.mark.parametrize("access,code,hint", [
    ("unreachable", "unreachable", None),
    ("unauthorized", "bad_credentials", None),
    ("not_found", "no_video", "not_found"),
    ("silent", "no_video", "no_answer"),
])
def test_what_the_camera_answers_decides_before_ffmpeg_opens(monkeypatch, opened, access, code, hint):
    """What the check decides (most wrong addresses and passwords) never waits in FFmpeg's open, which OpenCV runs
    one at a time.  What it leaves to FFmpeg ("unknown": stale, a partial Digest, a camera that closed without saying
    so, 403/454/503) does: test_a_fault_in_the_check_leaves_the_camera_to_ffmpeg."""
    monkeypatch.setattr(cctv, "check_access", lambda u: (access, None))
    res = probe_camera_connection("rtsp://admin:Zq7secretpw@192.0.2.10/live")
    assert (res["ok"], res["code"], res["hint"]) == (False, code, hint)
    assert res["message"] == cctv.FAIL_TEXT[code] and opened["opens"] == 0


def test_ffmpeg_gets_the_dialogs_open_timeout(monkeypatch):
    """The H.264 half of the lead's B6 addition (#33): OpenCV is asked to wait cameras.PROBE_TIMEOUT_S (8 s) for the
    open and for each read, on the dialog's path (cameras._probe_redacted), not the old 3.5 s.  On this PC's fake
    cameras an H.264 open took 2.1-3.9 s, depending on where in the GOP the reader joined; the end-to-end test
    below cannot force a join that slow, so this is the test that fails if the timeout goes back."""
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    seen = []

    def capture(url, api=None, params=None):
        seen.append(dict(zip(params[::2], params[1::2])) if params else {})
        return FakeCap([scene(1)])
    monkeypatch.setattr(cctv.cv2, "VideoCapture", capture)
    assert cameras._probe_redacted("rtsp://192.0.2.10/live", blur=False)["ok"]
    want = int(cameras.PROBE_TIMEOUT_S * 1000)
    assert want >= 6000 and seen == [{cv2.CAP_PROP_OPEN_TIMEOUT_MSEC: want, cv2.CAP_PROP_READ_TIMEOUT_MSEC: want}]


def test_a_fault_in_the_check_leaves_the_camera_to_ffmpeg(monkeypatch, opened):
    """A bug in check_access must not turn a working camera into a 500 or a false 'unreachable'."""
    def broken(u):
        raise RuntimeError("check broke")
    monkeypatch.setattr(cctv, "check_access", broken)
    opened["cap"] = FakeCap([scene(1)])
    res = probe_camera_connection("rtsp://192.0.2.10/live", blur=False)
    assert res["ok"] and opened["opens"] == 1


def _scan_offline(monkeypatch, access):
    """An NVR scan without network: the TCP check and the login pass, each channel's check is `access`."""
    seen = []

    def probe(url, timeout_s=3.5, **kw):
        seen.append(timeout_s)
        return {"ok": True}
    monkeypatch.setattr(cctv, "probe_camera_connection", probe)
    monkeypatch.setattr(cctv, "_reachable", lambda ep, deadline=None: True)
    monkeypatch.setattr(cctv, "check_login", lambda url, deadline, in_path=False: ("accepted", 200))
    monkeypatch.setattr(cctv, "check_access", access)
    return seen


def test_an_nvr_scan_opens_each_channel_long_enough(monkeypatch):
    """A channel's picture is read only after its DESCRIBE was answered 200, with time for an H.264 key frame."""
    seen = _scan_offline(monkeypatch, lambda url, deadline=None: ("ok", 200))
    res = cctv.scan_nvr("hikvision", "192.0.2.10", 554, "admin", "pw", max_channels=8)
    assert seen == [cctv.NVR_OPEN_TIMEOUT_S] * 8 and cctv.NVR_OPEN_TIMEOUT_S >= 6.0
    assert all(c["online"] and c["code"] is None for c in res["channels"])


def test_an_nvr_scan_starts_nothing_after_its_time_budget(monkeypatch):
    """The scan holds the probe lock the dialog's test needs: after NVR_SCAN_BUDGET_S no channel is asked and no
    picture read.  A channel that answered 200 by then is listed without its picture; one never asked is not."""
    def slow(url, deadline=None):
        time.sleep(0.3)
        return "ok", 200
    seen = _scan_offline(monkeypatch, slow)
    monkeypatch.setattr(cctv, "NVR_PARALLEL", 2)
    monkeypatch.setattr(cctv, "NVR_SCAN_BUDGET_S", 1.0)
    chans = cctv.scan_nvr("hikvision", "192.0.2.10", 554, "admin", "pw", max_channels=16)["channels"]
    asked = [c for c in chans if c["online"]]
    assert seen == []                                   # the channels' checks used up the time
    assert all(c["code"] == "not_scanned" for c in chans)
    assert 4 <= len(asked) <= 11 and asked == chans[:len(asked)]      # channel 1 (the login) and the first pairs


@pytest.mark.parametrize("cap", [FakeCap([], opened=False), FakeCap([])], ids=["not-opened", "no-frame"])
def test_a_camera_that_answers_but_gives_no_picture_is_no_video(monkeypatch, opened, cap):
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    opened["cap"] = cap
    res = probe_camera_connection("rtsp://192.0.2.10/live")
    assert (res["ok"], res["code"]) == (False, "no_video") and cap.released


def test_a_whole_first_frame_is_used_at_once(monkeypatch, opened):
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    first = scene(1)
    opened["cap"] = cap = FakeCap([first, scene(2), scene(3)])
    res = probe_camera_connection("rtsp://192.0.2.10/live", blur=False)
    assert res["ok"] and res["complete"] and cap.reads == 1
    assert same_picture(thumb(res), first) and not same_picture(thumb(res), scene(2))


def test_grey_frames_are_skipped_until_the_key_frame(monkeypatch, opened):
    """Joined between key frames, FFmpeg's H.265 decoder fills what it never received with flat grey, which
    shrinks slowly as moving parts arrive and goes at once with the key frame.  Before B6 the first frame
    was the thumbnail: grey.  A frame that is only a little less grey (0.22 < GREY_SHARE) is not taken for
    the key frame; the one where the grey drops by half or more is."""
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    key = scene(7)
    frames = [greyed(scene(1), s) for s in (0.9, 0.8, 0.6, 0.4, 0.3, 0.22)] + [key, scene(8)]
    opened["cap"] = cap = FakeCap(frames)
    res = probe_camera_connection("rtsp://192.0.2.10/live", blur=False)
    assert res["ok"] and res["complete"] and cap.reads == 7
    got = thumb(res)
    assert grey_share(got) < 0.05
    assert same_picture(got, key) and not same_picture(got, scene(8))


def test_without_a_key_frame_in_time_the_least_grey_frame_is_shown_as_incomplete(monkeypatch, opened):
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    monkeypatch.setattr(cctv, "KEYFRAME_WAIT_S", 0.5)
    frames = [greyed(scene(1), s) for s in (0.9, 0.7, 0.5)]
    opened["cap"] = FakeCap(frames)          # then the stream ends
    res = probe_camera_connection("rtsp://192.0.2.10/live", blur=False)
    assert res["ok"] and res["complete"] is False
    assert abs(grey_share(thumb(res)) - 0.5) < 0.1


def test_the_grey_measure_tells_ffmpegs_fill_from_a_scene():
    """FFmpeg's fill is exactly RGB (130, 130, 130) (limited range) or 128 (full range), flat and neutral."""
    assert grey_share(scene(3)) < 0.01
    assert grey_share(greyed(scene(3), 0.8)) == pytest.approx(0.8, abs=0.05)
    for fill in (128, 130):
        assert grey_share(np.full((360, 640, 3), fill, np.uint8)) == 1.0
    assert grey_share(np.full((1080, 1920, 3), 130, np.uint8)) == 1.0       # a main stream, sampled
    rng = np.random.default_rng(0)
    noisy_wall = (np.full((360, 640, 3), 128) + rng.integers(0, 6, (360, 640, 3))).astype(np.uint8)
    tinted_wall = np.full((360, 640, 3), (126, 130, 133), np.uint8)          # a camera's colour cast
    darker_floor = np.full((360, 640, 3), 112, np.uint8)
    white_wall = np.full((360, 640, 3), 235, np.uint8)
    for surface in (noisy_wall, tinted_wall, darker_floor, white_wall):
        assert grey_share(surface) < GREY_SHARE


def laplace(img: np.ndarray) -> float:
    return float(cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


def test_the_thumbnail_is_pixelated_while_faces_are_blurred(monkeypatch, opened):
    """blur_faces is on by default: the dialog must not be the one place that shows a face (PR #5's review)."""
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    frame = scene(5, 640, 360)
    opened["cap"] = FakeCap([frame])
    sharp = probe_camera_connection("rtsp://192.0.2.10/live", blur=False)
    opened["cap"] = FakeCap([frame])
    blurred = probe_camera_connection("rtsp://192.0.2.10/live", blur=True)
    assert sharp["snapshot_blurred"] is False and blurred["snapshot_blurred"] is True
    assert laplace(thumb(blurred)) < 0.2 * laplace(thumb(sharp))
    # the pixelated thumbnail is the mosaic of the sharp one, block for block
    expected = mosaic(cv2.resize(frame, (480, 270), interpolation=cv2.INTER_AREA))
    assert np.abs(thumb(blurred).astype(int) - expected.astype(int)).mean() < 6     # flat blocks survive JPEG


def test_mosaic_blocks_are_flat_and_cover_the_picture():
    img = scene(9, 480, 270)
    out = mosaic(img, cols=40)
    assert out.shape == img.shape
    block = 480 // 40
    for y in range(0, 270 - block, block * 3):
        for x in range(0, 480 - block, block * 5):
            assert len(np.unique(out[y:y + block, x:x + block].reshape(-1, 3), axis=0)) <= 4   # edges may straddle


def test_a_scan_asks_for_no_picture(monkeypatch, opened):
    monkeypatch.setattr(cctv, "check_access", lambda u: ("ok", 200))
    opened["cap"] = cap = FakeCap([greyed(scene(1), 0.9), scene(2)])
    res = probe_camera_connection("rtsp://192.0.2.10/live", picture=False)
    assert res["ok"] and "snapshot_jpeg_b64" not in res and cap.reads == 1


# ---------------------------------------------------------------------------- end to end: B2's fake cameras
def _tool(name):
    try:
        return str(fc.find_tool(name))
    except fc.FakeCamError:
        return None


FFMPEG, MEDIAMTX = _tool("ffmpeg"), _tool("mediamtx")
needs_binaries = pytest.mark.skipif(not (FFMPEG and MEDIAMTX), reason="ffmpeg and mediamtx are needed")


@contextlib.contextmanager
def fake_cameras(tmp_path, brand: str, codecs: str):
    """One B2 fake-camera instance (one channel per codec) on 127.0.0.1; yields its RTSP port."""
    control, port = fc.free_port(), fc.free_port()
    channels = len(codecs.split(","))
    if brand in ("hanwha", "vivotek"):                 # one port per channel from --port up: keep them free
        while not all(_free(port + i) for i in range(channels)):
            port = fc.free_port()
    run = tmp_path / brand
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "fake_cameras.py"), "--ffmpeg", FFMPEG, "--mediamtx", MEDIAMTX,
         "--brand", brand, "--channels", str(channels), "--codec", codecs, "--no-main", "--tcp-only",
         "--listen", "127.0.0.1", "--port", str(port), "--control-port", str(control), "--size", "320x180",
         "--user", USER, "--password", "pa-ss", "--status-file", str(run / "status.json"),
         "--run-dir", str(run / "run"), "--duration", "180"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 60
        while True:
            assert proc.poll() is None and time.monotonic() < end, "fake cameras did not start"
            if (run / "status.json").exists():
                try:
                    if all(c["sending"] for c in fc.control_request(control, "GET", "/status", timeout=3)["channels"]):
                        break
                except fc.FakeCamError:
                    pass
            time.sleep(0.3)
        yield port
    finally:
        try:
            fc.control_request(control, "POST", "/shutdown", timeout=5)
            proc.wait(20)
        except (fc.FakeCamError, subprocess.TimeoutExpired):
            proc.kill()


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def dialog_probe(brand: str, port: int, password: str = "pa-ss", channel: int = 1) -> dict:
    """What /api/cameras/test runs for these fields: build_rtsp_url, then cameras._probe_redacted with the API's
    own PROBE_TIMEOUT_S (blur off, to look at the picture)."""
    url = build_rtsp_url(brand, f"127.0.0.1:{port}", 554, USER, password, channel)
    return cameras._probe_redacted(url, blur=False)


@needs_binaries
def test_h265_thumbnail_is_a_whole_picture_and_h264_does_not_time_out(tmp_path):
    """#33 (the lead's B6 addition): with the first frame only, the H.265 thumbnail was grey almost every time
    (B2's fake cameras: a 2 s GOP), and an H.264 open took up to 3.9 s against a 3.5 s timeout.  How long an
    open takes depends on where in the GOP the reader joins, so this run may not hit a slow one;
    test_ffmpeg_gets_the_dialogs_open_timeout checks the timeout itself."""
    with fake_cameras(tmp_path, "hikvision", "h264,h265") as port:
        for _ in range(3):                                   # three joins at different points of the GOP
            res = dialog_probe("hikvision", port, channel=2)
            assert res["ok"] and res["complete"], res
            assert grey_share(thumb(res)) < GREY_SHARE
            time.sleep(0.4)
        res = dialog_probe("hikvision", port, channel=1)
        assert res["ok"] and res["complete"], res
        assert grey_share(thumb(res)) < GREY_SHARE
        res = dialog_probe("hikvision", port, password="wrong")
        assert (res["ok"], res["code"]) == (False, "bad_credentials")
        res = dialog_probe("hikvision", port, channel=9)
        assert (res["ok"], res["code"], res["hint"]) == (False, "no_video", "not_found")


@needs_binaries
@pytest.mark.parametrize("brand,codec", [("dahua", "h265"), ("uniview", "h264"), ("hanwha", "h265"),
                                         ("vivotek", "h264"), ("xmeye", "h265")])
def test_every_brand_template_shows_a_picture_and_tells_a_wrong_password(tmp_path, brand, codec):
    """The acceptance of #33: each brand's template, as the dialog builds it, gets a whole picture from B2's fake
    camera of that brand, and a wrong password says so (XMEye checks the one in its path itself)."""
    with fake_cameras(tmp_path, brand, codec) as port:
        res = dialog_probe(brand, port)
        assert res["ok"] and res["complete"] and grey_share(thumb(res)) < GREY_SHARE, res
        assert "pa-ss" not in str(res)
        res = dialog_probe(brand, port, password="wrong")
        assert (res["ok"], res["code"]) == (False, "bad_credentials"), res

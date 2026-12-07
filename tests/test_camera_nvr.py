"""B9 (#36): the NVR channel list.  The login is checked once, and a wrong password stops the scan there; with the
right one the channels are listed (bounded parallelism) for the owner to tick, and the ticked ones are added with one
call (POST /api/cameras/batch, one rebuild).

- The scan asks a real (in-process) RTSP server on 127.0.0.1 over a real socket (FakeNvr), so the requests counted
  are the ones an NVR would get.  Its thumbnails are FFmpeg's (cctv.probe_camera_connection), which this server does
  not stream: they are faked here, and read for real from B2's fake cameras at the end (skipped where mediamtx and
  FFmpeg are not installed, as on CI).
- The batch endpoint runs the real B4 path (create_app, local.yaml, rebuild) of tests/test_cameras.py.
Addresses are 127.0.0.1 or from the documentation range (RFC 5737).
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import socket
import socketserver
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from sayguard import cameras, cctv
from sayguard.config import read_local
from sayguard.runtime import current
from sayguard.server import create_app
from tests.test_camera_api import FakePipe
from tests.test_camera_probe import fake_cameras, needs_binaries
from tests.test_cameras import HIK, SECRET, env, local_file, make_app, served, write_config  # noqa: F401 (fixtures)

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
USER, PASSWORD = "admin", "Nvr-pa55:w@rd"
REALM, NONCE = "NVR(DS-7608)", "6a1f0c33b2"


# ---------------------------------------------------------------------------- an NVR on 127.0.0.1
@dataclass
class Request:
    method: str
    uri: str
    auth: str | None
    connection: int

    @property
    def channel(self) -> int | None:
        m = re.search(r"/Streaming/Channels/(\d+)02$|channel=(\d+)&stream=1\.sdp$", self.uri)
        return int(m.group(1) or m.group(2)) if m else None

    @property
    def credentials(self) -> bool:
        """Whether this request carried the user name and password: in a header, or in XMEye's path."""
        return self.auth is not None or "password=" in self.uri


class FakeNvr:
    """Answers RTSP DESCRIBE as an NVR does: a login first, then 200 with an SDP for a channel that has a camera and
    404 for one that has none.  login: "digest" (RFC 2069 MD5), "basic", "xmeye" (the credentials in the path,
    401 when they are wrong) or "none".  keep_alive: serve the next request on the same connection (as RTSP servers
    do); else close after each answer, saying so (Connection: close) only with say_close.  per_connection: a new
    Digest nonce for each connection, valid only on it (live555).  missing_first: a channel without a camera answers
    404 before any login.  delay: seconds before each answer.  Records every request, and the most requests it was
    answering at once."""

    def __init__(self, online=(1, 2, 3, 4), login="digest", keep_alive=True, say_close=False,
                 per_connection=False, missing_first=False, delay=0.0):
        self.requests: list[Request] = []
        self.in_flight = self.max_in_flight = 0
        lock = threading.Lock()
        outer = self
        counter = iter(range(1, 10**6))

        def H(s: str) -> str:
            return hashlib.md5(s.encode("utf-8")).hexdigest()

        def allowed(method: str, uri: str, auth: str | None, nonce: str) -> bool:
            if login == "none":
                return True
            if login == "xmeye":
                return f"user={USER}&password={PASSWORD}&" in uri.replace("%3A", ":").replace("%40", "@")
            if login == "basic":
                return auth == "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            p = dict(re.findall(r'(\w+)="([^"]*)"', auth[len("Digest "):])) if auth and auth.startswith("Digest ") \
                else {}
            want = H(f"{H(f'{USER}:{REALM}:{PASSWORD}')}:{nonce}:{H(f'{method}:{uri}')}")
            return p.get("nonce") == nonce and p.get("uri") == uri and p.get("response") == want

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                conn = next(counter)
                nonce = f"{NONCE}{conn:04d}" if per_connection else NONCE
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
                    lines = head.decode("latin-1").split("\r\n")
                    method, uri = lines[0].split(" ")[:2]
                    auth = next((ln.split(":", 1)[1].strip() for ln in lines[1:]
                                 if ln.lower().startswith("authorization:")), None)
                    cseq = next((ln.split(":", 1)[1].strip() for ln in lines[1:] if ln.lower().startswith("cseq:")),
                                "1")
                    with lock:
                        outer.requests.append(Request(method, uri, auth, conn))
                        outer.in_flight += 1
                        outer.max_in_flight = max(outer.max_in_flight, outer.in_flight)
                    try:
                        time.sleep(delay)
                        ch = Request(method, uri, auth, conn).channel
                        body = b""
                        if method != "DESCRIBE":
                            status, extra = 405, []
                        elif missing_first and ch not in online:
                            status, extra = 404, []
                        elif not allowed(method, uri, auth, nonce):
                            status = 401
                            extra = ([] if login == "xmeye" else
                                     [f'WWW-Authenticate: Basic realm="{REALM}"'] if login == "basic" else
                                     [f'WWW-Authenticate: Digest realm="{REALM}", nonce="{nonce}"'])
                        elif ch in online:
                            status, extra = 200, ["Content-Type: application/sdp"]
                            body = b"v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Media Presentation\r\nm=video 0 RTP/AVP 96\r\n"
                        else:
                            status, extra = 404, []
                        text = {200: "OK", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed"}[status]
                        closing = not keep_alive
                        out = [f"RTSP/1.0 {status} {text}", f"CSeq: {cseq}"] + extra + \
                            [f"Content-Length: {len(body)}"] + (["Connection: close"] if closing and say_close else [])
                        self.request.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + body)
                    finally:
                        with lock:
                            outer.in_flight -= 1
                    if closing:
                        return

        socketserver.ThreadingTCPServer.allow_reuse_address = False
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def with_credentials(self) -> list[Request]:
        return [r for r in self.requests if r.credentials]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def nvr():
    made = []

    def make(**kw):
        made.append(FakeNvr(**kw))
        return made[-1]

    yield make
    for n in made:
        n.close()


@pytest.fixture
def thumbs(monkeypatch):
    """FFmpeg's read of one picture per channel, faked (FakeNvr streams nothing): records the URLs it was given."""
    calls: list[str] = []

    def probe(url, timeout_s=3.5, **kw):
        calls.append(url)
        # a picture (pixelated or not), no second check of what the scan just checked, time for an H.264 key frame
        assert set(kw) == {"blur", "precheck"} and kw["precheck"] is False and timeout_s == cctv.NVR_OPEN_TIMEOUT_S
        return {"ok": True, "code": None, "latency_ms": 7, "width": 640, "height": 360, "snapshot_jpeg_b64": "AAAA",
                "snapshot_blurred": kw.get("blur", True), "complete": True}
    monkeypatch.setattr(cctv, "probe_camera_connection", probe)
    return calls


def scan(n: FakeNvr, password: str = PASSWORD, brand: str = "hikvision", channels: int = 8) -> dict:
    return cctv.scan_nvr(brand, f"127.0.0.1:{n.port}", 554, USER, password, max_channels=channels)


def listed(res: dict) -> list[tuple]:
    return [(c["channel"], c["online"], c["code"]) for c in res["channels"]]


FOUR_OF_EIGHT = [(1, True, None), (2, True, None), (3, True, None), (4, True, None),
                 (5, False, "not_found"), (6, False, "not_found"), (7, False, "not_found"), (8, False, "not_found")]


# ---------------------------------------------------------------------------- acceptance 1: a wrong password
@pytest.mark.parametrize("kind", [
    dict(login="digest"),
    dict(login="digest", per_connection=True),
    dict(login="basic"),
    dict(login="digest", keep_alive=False, say_close=True),
    dict(login="basic", keep_alive=False, say_close=True),
], ids=["digest", "digest-nonce-per-connection", "basic", "digest-closes-saying-so", "basic-closes-saying-so"])
def test_a_wrong_password_is_sent_once_and_the_scan_stops(nvr, thumbs, kind):
    """#36 acceptance 1: one request with the credentials, then 「帳號或密碼錯」 (bad_credentials); no other channel
    is asked and no stream is opened, so a wrong password cannot lock the NVR's account."""
    n = nvr(**kind)
    res = scan(n, password="wrong-pass")
    assert (res["ok"], res["code"], res["channels"]) == (False, "bad_credentials", [])
    assert res["message"] == cctv.NVR_FAIL_TEXT["bad_credentials"]
    assert len(n.with_credentials) == 1                    # exactly one login attempt
    assert len(n.requests) == 2                            # and the DESCRIBE before it, without credentials
    assert n.requests[0].auth is None
    assert {(r.method, r.channel) for r in n.requests} == {("DESCRIBE", 1)}
    assert thumbs == []
    assert "wrong-pass" not in json.dumps(res)


def test_a_wrong_password_in_xmeyes_path_is_sent_once(nvr, thumbs):
    """XMEye carries the credentials in the path, so the first DESCRIBE is the one request with them."""
    n = nvr(login="xmeye")
    res = scan(n, password="wrong-pass", brand="xmeye")
    assert (res["ok"], res["code"]) == (False, "bad_credentials")
    assert len(n.requests) == len(n.with_credentials) == 1 and n.requests[0].channel == 1
    assert thumbs == []


def test_an_nvr_that_closes_after_its_challenge_without_saying_so_still_gets_one_attempt(nvr, thumbs):
    """The challenge is asked for again, without credentials, on a new connection and answered there.  This NVR closes
    that one too, so the answer has to go on a third connection, where a 401 may only mean its nonce was another
    connection's: "login_unknown", and still nothing more is asked."""
    n = nvr(login="digest", keep_alive=False, per_connection=True)
    res = scan(n, password="wrong-pass")
    assert (res["ok"], res["code"]) == (False, "login_unknown")
    assert len(n.with_credentials) == 1 and [r.auth is None for r in n.requests] == [True, True, False]
    assert thumbs == []


def test_no_user_name_for_an_nvr_that_asks_for_one_is_refused_without_trying(nvr, thumbs):
    n = nvr(login="digest")
    res = cctv.scan_nvr("hikvision", f"127.0.0.1:{n.port}", 554, "", "", max_channels=8)
    assert (res["ok"], res["code"]) == (False, "bad_credentials")
    assert n.with_credentials == [] and len(n.requests) == 1


# ---------------------------------------------------------------------------- acceptance 1: the right password
@pytest.mark.parametrize("kind", [
    dict(login="digest"),
    dict(login="digest", per_connection=True),
    dict(login="basic"),
    dict(login="digest", keep_alive=False, say_close=True),
    dict(login="digest", keep_alive=False),              # closes without saying so: the nonce is good on a new one
], ids=["digest", "digest-nonce-per-connection", "basic", "digest-closes-saying-so", "digest-closes-silently"])
def test_the_right_password_lists_the_channels(nvr, thumbs, kind):
    """#36 acceptance 1: with the right password the channels are listed, a picture read of each one that answered;
    a channel without a camera (404) is listed as such.  Only DESCRIBE was sent (acceptance 3)."""
    n = nvr(**kind)
    res = scan(n)
    assert res["ok"] and res["login"] == "checked" and listed(res) == FOUR_OF_EIGHT
    assert (res["brand"], res["ip"], res["port"]) == ("hikvision", "127.0.0.1", n.port)
    assert all(c["snapshot_jpeg_b64"] == "AAAA" and c["width"] == 640 for c in res["channels"][:4])
    assert sorted(re.search(r"Channels/(\d)02", u).group(1) for u in thumbs) == ["1", "2", "3", "4"]
    assert {r.method for r in n.requests} == {"DESCRIBE"}
    assert {r.channel for r in n.requests} == set(range(1, 9))
    text = json.dumps(res)
    assert PASSWORD not in text and "Nvr-pa55" not in text and all("***" in c["url"] for c in res["channels"])


def test_xmeye_lists_the_channels(nvr, thumbs):
    n = nvr(login="xmeye")
    res = scan(n, brand="xmeye")
    assert res["ok"] and res["login"] == "checked" and listed(res) == FOUR_OF_EIGHT
    assert len(thumbs) == 4 and "Nvr-pa55" not in json.dumps(res)


def test_an_nvr_without_a_login_is_listed_and_gets_no_credentials(nvr, thumbs):
    n = nvr(login="none")
    res = scan(n)
    assert res["ok"] and res["login"] == "not_needed" and listed(res) == FOUR_OF_EIGHT
    assert n.with_credentials == []


def test_channel_1_without_a_camera_still_checks_the_login_once(nvr, thumbs):
    """An NVR that answers 404 before it asks for a login (channel 1 empty): the next channel is asked, without
    credentials, until one asks for the login; that one gets the one request with them."""
    n = nvr(online=(2, 3), login="digest", missing_first=True)
    res = scan(n, password="wrong-pass")
    assert (res["ok"], res["code"]) == (False, "bad_credentials") and len(n.with_credentials) == 1
    assert [(r.channel, r.auth is None) for r in n.requests] == [(1, True), (2, True), (2, False)]
    res = scan(nvr(online=(2, 3), login="digest", missing_first=True))
    assert res["login"] == "checked" and [c["channel"] for c in res["channels"] if c["online"]] == [2, 3]
    assert res["channels"][0]["code"] == "not_found"


def test_channels_are_asked_at_most_eight_at_a_time(nvr, thumbs):
    """#36: bounded parallelism, up to 32 channels by default, 8 at once."""
    n = nvr(online=range(1, 33), delay=0.15)
    t0 = time.monotonic()
    res = cctv.scan_nvr("hikvision", f"127.0.0.1:{n.port}", 554, USER, PASSWORD)     # the default: 32 channels
    took = time.monotonic() - t0
    assert len(res["channels"]) == cctv.NVR_MAX_CHANNELS == 32 and all(c["online"] for c in res["channels"])
    assert cctv.NVR_PARALLEL == 8 and 4 <= n.max_in_flight <= 8
    assert took < 0.15 * len(n.requests) / 2           # one at a time it would take 0.15 s for every request


def test_an_address_that_does_not_answer_is_unreachable_and_nothing_is_sent(thumbs):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]           # closed again before the scan: nothing listens there
    res = cctv.scan_nvr("hikvision", f"127.0.0.1:{port}", 554, USER, PASSWORD, max_channels=8)
    assert (res["ok"], res["code"], res["channels"]) == (False, "unreachable", []) and thumbs == []


def test_a_port_where_nothing_answers_as_an_nvr_is_no_answer(monkeypatch, thumbs):
    monkeypatch.setattr(cctv, "ASK_TIMEOUT_S", 0.5)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    try:
        res = cctv.scan_nvr("hikvision", f"127.0.0.1:{srv.getsockname()[1]}", 554, USER, PASSWORD, max_channels=8)
    finally:
        srv.close()
    assert (res["ok"], res["code"]) == (False, "no_answer") and thumbs == []


# ---------------------------------------------------------------------------- through the API
@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    pipe = FakePipe()
    pipe.blur = True
    # a browser on the SayGuard PC: this config (no local_file) has no login and answers loopback peers only
    return TestClient(create_app(pipe), base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


def test_the_api_answers_a_wrong_password_after_one_attempt(nvr, thumbs, api):
    n = nvr(login="digest")
    res = api.post("/api/cameras/nvr-channels", json={"brand": "hikvision", "ip": f"127.0.0.1:{n.port}",
                                                     "user": USER, "password": "wrong-pass"})
    assert res.status_code == 200
    assert (res.json()["ok"], res.json()["code"]) == (False, "bad_credentials") and len(n.with_credentials) == 1
    assert "wrong-pass" not in res.text and not cameras._probe_lock.locked()


def test_the_api_lists_the_channels_with_pixelated_thumbnails(nvr, monkeypatch, api):
    kwargs = []
    monkeypatch.setattr(cctv, "probe_camera_connection", lambda url, t, **kw: kwargs.append(kw) or {
        "ok": True, "width": 640, "height": 360, "latency_ms": 5, "snapshot_jpeg_b64": "AAAA",
        "snapshot_blurred": kw["blur"], "complete": True})
    n = nvr(login="digest")
    res = api.post("/api/cameras/nvr-channels", json={"brand": "hikvision", "ip": f"127.0.0.1:{n.port}",
                                                     "user": USER, "password": PASSWORD, "max_channels": 8})
    assert res.status_code == 200 and listed(res.json()) == FOUR_OF_EIGHT
    assert kwargs == [{"blur": True, "precheck": False}] * 4        # the dashboard blurs faces: so do thumbnails
    assert "Nvr-pa55" not in res.text and "pa55" not in res.text


def test_the_api_scan_holds_the_probe_lock(nvr, thumbs, api):
    n = nvr(login="digest")
    body = {"brand": "hikvision", "ip": f"127.0.0.1:{n.port}", "user": USER, "password": PASSWORD}
    assert cameras._probe_lock.acquire(blocking=False)
    try:
        res = api.post("/api/cameras/nvr-channels", json=body)
        assert res.status_code == 409 and res.json()["detail"]["code"] == "probe_busy" and n.requests == []
    finally:
        cameras._probe_lock.release()


# ---------------------------------------------------------------------------- the ticked channels: one call
def channel_cam(ch: int, name: str | None = None, zone: str = "yard") -> dict:
    return {"name": name or f"Channel {ch:02d}", "zone": zone, "brand": "hikvision", "ip": "192.0.2.10", "port": 554,
            "channel": ch, "stream": "sub", "user": "admin", "password": SECRET}


def test_ticked_channels_are_added_with_one_call_and_one_rebuild(served, env, monkeypatch):
    """#36: the owner ticks channels; they are added with one call of B4's camera API, saved and applied together."""
    app, client = served
    rebuilds = []
    real = cameras.rebuild
    monkeypatch.setattr(cameras, "rebuild", lambda a, change: rebuilds.append(1) or real(a, change))
    res = client.post("/api/cameras/batch", json={"cameras": [channel_cam(2), channel_cam(4)]})
    assert res.status_code == 201, res.text
    added = res.json()["cameras"]
    assert [(c["id"], c["channel"], c["has_password"]) for c in added] == [("cam02", 2, True), ("cam03", 4, True)]
    assert rebuilds == [1]
    assert SECRET not in res.text and SECRET not in local_file(env).read_text(encoding="utf-8")
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01", "cam02", "cam03"]
    states = current(app).pipe.states
    assert states["cam02"].source.started and states["cam03"].source.started
    assert "Channels/202" in str(states["cam02"].source.source) and "Channels/402" in str(states["cam03"].source.source)
    # a later single add takes the next id
    assert client.post("/api/cameras", json=HIK).json()["id"] == "cam04"


def test_a_refused_camera_saves_none_of_the_batch(served, env, monkeypatch):
    app, client = served
    rebuilds = []
    monkeypatch.setattr(cameras, "rebuild", lambda a, change: rebuilds.append(1))
    before = local_file(env).read_bytes() if local_file(env).exists() else None
    res = client.post("/api/cameras/batch", json={"cameras": [channel_cam(2), channel_cam(3, zone="nowhere")]})
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert detail["code"] == "unknown_zone" and detail["message"].startswith("Camera 2: ")
    assert rebuilds == [] and SECRET not in res.text
    assert (local_file(env).read_bytes() if local_file(env).exists() else None) == before
    for body in ({"cameras": []}, {"cameras": [channel_cam(1)] * (cameras.BATCH_MAX + 1)},
                 {"cameras": [{**channel_cam(1), "id": "cam09"}]}):
        assert client.post("/api/cameras/batch", json=body).status_code == 422
    assert rebuilds == []


def test_the_batch_is_a_rebuilding_write_that_needs_a_login(served):
    app, _ = served
    assert not cameras.takes_shared_hold("POST", "/api/cameras/batch")
    assert any(m == "POST" and p.fullmatch("/api/cameras/batch") for m, p in cameras.REBUILDING_WRITES)
    stranger = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))    # not logged in
    res = stranger.post("/api/cameras/batch", json={"cameras": [channel_cam(2)]})
    assert res.status_code == 401 and read_local(current(app).cfg).get("cameras") is None


# ---------------------------------------------------------------------------- the dashboard
def test_the_dialog_scans_and_adds_the_ticked_channels_in_one_call():
    form = APP[APP.index("function cameraForm("):APP.index("async function openAddCamera(")]
    assert '"/api/cameras/nvr-channels"' in form and '"/api/cameras/batch"' in form
    assert form.count('api("/api/cameras/batch"') == 1
    # the browser run showed a "null" under the add button: replaceChildren takes no null, unlike h()
    fill = form[form.index("nvrBox.replaceChildren(...["):]
    assert fill[:fill.index(";")].endswith("].filter(Boolean))")


def test_a_wrong_password_says_what_the_issue_asks():
    """#36: 「帳號或密碼錯」, and that nothing more was tried."""
    zh = APP[APP.index("\n    zh: {\n"):]
    line = next(ln for ln in zh.splitlines() if ln.strip().startswith("cam_nvr_err_bad_credentials:"))
    assert "帳號或密碼錯" in line


CHANNEL_CODES = {"not_found", "no_video", "no_answer", "unreachable", "bad_credentials", "unknown", "not_scanned"}


def test_every_code_a_scan_answers_is_translated():
    from tests.test_camera_dialog import EN, ZH
    for code in cctv.NVR_FAIL_TEXT:
        assert f"cam_nvr_err_{code}" in EN and f"cam_nvr_err_{code}" in ZH, code
    for code in CHANNEL_CODES:
        assert f"cam_nvr_ch_{code}" in EN and f"cam_nvr_ch_{code}" in ZH, code


def test_the_channel_codes_are_the_ones_the_scan_sets():
    src = (ROOT / "sayguard" / "cctv.py").read_text(encoding="utf-8")
    body = src[src.index("def scan_nvr("):]
    found = set(re.findall(r'code="([a-z_]+)"', body)) | set(re.findall(r'"code": "([a-z_]+)"', body)) | \
        set(cctv._CHANNEL_CODE.values()) | {"unknown"}
    assert found == CHANNEL_CODES


# ---------------------------------------------------------------------------- end to end: B2's fake NVR
@needs_binaries
def test_b2s_fake_nvr_lists_its_four_channels_with_pictures(tmp_path):
    """#36 acceptance 2, the server's half: B2's fake NVR with 4 channels (mediamtx; FFmpeg reads the pictures for
    real).  The other half, ticking 2 and seeing 2 views, is the browser run in the PR report."""
    with fake_cameras(tmp_path, "hikvision", "h264,h264,h264,h264") as port:
        res = cctv.scan_nvr("hikvision", f"127.0.0.1:{port}", 554, "admin", "wrong", max_channels=8)
        assert (res["ok"], res["code"]) == (False, "bad_credentials")
        res = cctv.scan_nvr("hikvision", f"127.0.0.1:{port}", 554, "admin", "pa-ss", max_channels=8, blur=False)
    assert res["ok"] and res["login"] == "checked"
    assert [c["online"] for c in res["channels"]] == [True] * 4 + [False] * 4, listed(res)
    assert {c["code"] for c in res["channels"][4:]} == {"not_found"}
    for c in res["channels"][:4]:
        img = cv2.imdecode(np.frombuffer(base64.b64decode(c["snapshot_jpeg_b64"]), np.uint8), cv2.IMREAD_COLOR)
        assert img is not None and img.shape[1] > 100 and (c["width"], c["height"]) == (320, 180)

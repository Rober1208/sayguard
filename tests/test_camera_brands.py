"""B11 (#38): the Hikvision and Dahua presets against the fake cameras, logging in the way those cameras do by default.

Both vendors' documents (docs/CAMERA_SIMULATOR.md section 11) make RTSP Digest the default login; Hikvision offers SHA-256 as
well as MD5.  `fake_cameras.py --auth digest | digest-sha256` has its proxy check the Digest login itself:
- the unit tests drive that proxy with SayGuard's own connection check (sayguard.cctv.check_access) in front of a
  small RTSP server on 127.0.0.1, so the challenge, the answer and what reaches mediamtx are real bytes;
- the end-to-end tests run the fake cameras with mediamtx and FFmpeg (skipped where those are not installed, as on
  CI): the dialog's test and the NVR listing with vendor-style passwords, H.264 and H.265, the SHA-256 limit of the
  FFmpeg inside OpenCV, and a reader that reconnects after the fake cameras restart.
"""
from __future__ import annotations

import base64
import contextlib
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from sayguard import cameras, cctv  # noqa: E402
from sayguard.cctv import GREY_SHARE, build_rtsp_url, check_access, grey_share, scan_nvr  # noqa: E402
from sayguard.sources import VideoSource  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fake_cameras as fc  # noqa: E402
from tests.test_camera_probe import FFMPEG, MEDIAMTX, _free, needs_binaries, thumb  # noqa: E402

HIK_PW = 'Hk:p@ss/w#rd%&?"9'         # Hikvision allows special characters and names no exception
DAHUA_PW = "Dh@/#%?!=+,(1)"          # Dahua's passwords exclude ' " ; : &
READER = ("fakecam-reader", "r3ader-secret")


# ---------------------------------------------------------------------------- DigestLogin
def answer(login: fc.DigestLogin, nonce: str, password: str, method: str = "DESCRIBE",
           uri: str = "rtsp://192.0.2.7:554/Streaming/Channels/102", qop: str | None = None) -> str:
    """SayGuard's own answer (cctv._authorization) to the fake camera's challenge."""
    challenge = login.challenge(nonce) + (f', qop="{qop}"' if qop else "")
    header, sure = cctv._authorization(method, uri, login.user, password,
                                       cctv._challenges([("www-authenticate", challenge)]))
    assert header and sure
    return header


@pytest.mark.parametrize("algorithm", ["MD5", "SHA-256"])
@pytest.mark.parametrize("password", [HIK_PW, DAHUA_PW, "pw"])
def test_the_fake_camera_accepts_sayguards_digest_answer(algorithm, password):
    login = fc.DigestLogin("admin", password, "Hikvision fake camera", algorithm)
    assert login.accepts("DESCRIBE", answer(login, "n0nce", password), "n0nce")
    assert login.accepts("DESCRIBE", answer(login, "n0nce", password, qop="auth"), "n0nce")


def test_the_fake_camera_refuses_a_wrong_answer():
    login = fc.DigestLogin("admin", HIK_PW, "Hikvision fake camera")
    good = answer(login, "n0nce", HIK_PW)
    assert not login.accepts("DESCRIBE", answer(login, "n0nce", HIK_PW + "x"), "n0nce")      # wrong password
    assert not login.accepts("DESCRIBE", good, "another-nonce")      # another connection's nonce
    assert not login.accepts("SETUP", good, "n0nce")                 # the method is in the hash
    other = fc.DigestLogin("admin", HIK_PW, "Hikvision fake camera", "SHA-256")
    assert not other.accepts("DESCRIBE", good, "n0nce")              # MD5 where SHA-256 was asked
    basic = "Basic " + base64.b64encode(f"admin:{HIK_PW}".encode()).decode()
    assert not login.accepts("DESCRIBE", basic, "n0nce")             # digest mode takes no Basic


def test_the_challenge_names_sha256_only_when_asked():
    assert "algorithm" not in fc.DigestLogin("u", "p", "r").challenge("n")
    assert fc.DigestLogin("u", "p", "r", "SHA-256").challenge("n").endswith("algorithm=SHA-256")


# ---------------------------------------------------------------------------- the proxy, with SayGuard's check
class Upstream:
    """Stands in for mediamtx: answers 200 to every request head, and records them."""

    def __init__(self):
        self.heads: list[str] = []
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                data = b""
                while True:
                    try:
                        chunk = self.request.recv(65536)
                    except OSError:
                        return
                    if not chunk:
                        return
                    data += chunk
                    while b"\r\n\r\n" in data:
                        head, data = data.split(b"\r\n\r\n", 1)
                        text = head.decode("utf-8", "replace")
                        outer.heads.append(text)
                        cseq = next((ln.split(":", 1)[1].strip() for ln in text.split("\r\n")
                                     if ln.lower().startswith("cseq:")), "0")
                        self.request.sendall(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nContent-Length: 0\r\n\r\n".encode())

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@contextlib.contextmanager
def digest_proxy(brand: str, password: str, algorithm: str = "MD5"):
    """A fake-camera proxy with the Digest login in front of Upstream; yields (port, upstream)."""
    up = Upstream()
    port = fc.free_port()
    login = fc.DigestLogin("admin", password, f"{fc.BRANDS[brand].label} fake camera", algorithm)
    router = fc.Router(fc.BRANDS[brand], port, "admin", password, login=login, reader=READER)
    proxy = fc.RtspProxy(router, "127.0.0.1", [port], ("127.0.0.1", up.port)).start()
    try:
        yield port, up
    finally:
        proxy.stop()
        up.close()


READER_BASIC = "Authorization: Basic " + base64.b64encode(":".join(READER).encode()).decode()


@pytest.mark.parametrize("brand,password", [("hikvision", HIK_PW), ("dahua", DAHUA_PW)])
@pytest.mark.parametrize("algorithm", ["MD5", "SHA-256"])
def test_sayguards_check_logs_in_through_the_digest_proxy(brand, password, algorithm):
    with digest_proxy(brand, password, algorithm) as (port, up):
        url = build_rtsp_url(brand, f"127.0.0.1:{port}", 554, "admin", password, channel=2)
        assert check_access(url) == ("ok", 200)
        # only the request with the right answer reached "mediamtx", as the proxy's reader, the client's own
        # Authorization gone; the request without one was answered 401 by the proxy itself
        assert len(up.heads) == 1
        head = up.heads[0]
        assert head.startswith("DESCRIBE rtsp://127.0.0.1:")
        assert READER_BASIC in head and "Digest" not in head and password not in head
        if brand == "dahua":            # the proxy also rewrites Dahua's query into the channel's mediamtx path
            assert f":{port}/ch2/sub RTSP/1.0" in head
        else:
            assert f":{port}/Streaming/Channels/202 RTSP/1.0" in head


@pytest.mark.parametrize("brand,password", [("hikvision", HIK_PW), ("dahua", DAHUA_PW)])
def test_a_wrong_password_never_reaches_mediamtx(brand, password):
    with digest_proxy(brand, password) as (port, up):
        url = build_rtsp_url(brand, f"127.0.0.1:{port}", 554, "admin", password + "x")
        assert check_access(url) == ("unauthorized", 401)
        assert cctv.check_login(url, time.monotonic() + 10) == ("bad_credentials", 401)
        assert up.heads == []


def test_options_passes_without_a_login_and_as_the_reader():
    with digest_proxy("hikvision", HIK_PW) as (port, up):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.sendall(f"OPTIONS rtsp://127.0.0.1:{port}/Streaming/Channels/102 RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode())
            assert c.recv(4096).startswith(b"RTSP/1.0 200 OK")
            c.sendall(f"DESCRIBE rtsp://127.0.0.1:{port}/Streaming/Channels/102 RTSP/1.0\r\nCSeq: 2\r\n\r\n".encode())
            refusal = c.recv(4096).decode()
        assert refusal.startswith("RTSP/1.0 401 Unauthorized\r\nCSeq: 2\r\n")
        assert 'WWW-Authenticate: Digest realm="Hikvision fake camera", nonce="' in refusal
        assert len(up.heads) == 1 and up.heads[0].startswith("OPTIONS") and READER_BASIC in up.heads[0]


def test_each_connection_has_its_own_nonce():
    """Like live555: an answer to one connection's challenge does not log in another connection."""
    with digest_proxy("hikvision", HIK_PW) as (port, up):
        uri = f"rtsp://127.0.0.1:{port}/Streaming/Channels/102"
        nonces = []
        for _ in range(2):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
                c.sendall(f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode())
                nonces.append(c.recv(4096).decode().split('nonce="')[1].split('"')[0])
        assert nonces[0] != nonces[1]
        login = fc.DigestLogin("admin", HIK_PW, "Hikvision fake camera")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            stale = answer(login, nonces[0], HIK_PW, uri=uri)
            c.sendall(f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: 1\r\nAuthorization: {stale}\r\n\r\n".encode())
            assert c.recv(4096).startswith(b"RTSP/1.0 401")
        assert up.heads == []


# ---------------------------------------------------------------------------- options
def parse(*argv):
    return fc.build_parser().parse_args(["--brand", "hikvision", *argv])


@pytest.fixture
def no_tools(monkeypatch):
    monkeypatch.setattr(fc, "find_tool", lambda name, flag=None: Path(name))
    monkeypatch.setattr(fc, "ffmpeg_encoders", lambda ffmpeg: {"libx264", "libx265"})


def test_digest_takes_any_printable_character_basic_does_not(no_tools):
    cfg = fc.settings_from_args(parse("--auth", "digest", "--user", "admin", "--password", HIK_PW + " é"))
    assert (cfg.auth, cfg.password) == ("digest", HIK_PW + " é")
    with pytest.raises(fc.FakeCamError, match="--auth digest takes any character"):
        fc.settings_from_args(parse("--user", "admin", "--password", HIK_PW))


@pytest.mark.parametrize("argv,msg", [
    (["--auth", "digest"], "needs --user and --password"),
    (["--auth", "digest", "--brand", "xmeye", "--user", "a", "--password", "b"], "XMEye"),
    (["--auth", "digest-sha256", "--user", "a", "--password", "b\tc"], "control characters"),
])
def test_digest_options_are_checked(no_tools, argv, msg):
    with pytest.raises(fc.FakeCamError, match=msg):
        fc.settings_from_args(parse(*argv))


def test_digest_serves_every_brand_through_the_proxy(tmp_path):
    for brand in ("hikvision", "dahua", "uniview"):
        sup = fc.Supervisor(fc.Settings(brand=brand, user="admin", password=HIK_PW, auth="digest",
                                        runtime_dir=str(tmp_path / "run"), status_file=str(tmp_path / "s.json")))
        assert sup.proxied and sup.proxy_reader[1] != HIK_PW and sup.status()["transports"] == ["tcp"]
    plain = fc.Supervisor(fc.Settings(brand="hikvision", user="admin", password="pw",
                                      runtime_dir=str(tmp_path / "run"), status_file=str(tmp_path / "s.json")))
    assert not plain.proxied and plain.proxy_reader is None and plain.status()["transports"] == ["udp", "tcp"]


# ---------------------------------------------------------------------------- end to end: mediamtx and FFmpeg
@contextlib.contextmanager
def digest_cameras(tmp_path, brand: str, password: str, auth: str = "digest", codecs: str = "h264,h265",
                   port: int | None = None, control: int | None = None):
    """Fake cameras of this brand with the Digest login on 127.0.0.1, one channel per codec; yields
    (port, control port).  Given ports are reused (a restart)."""
    control, port = control or fc.free_port(), port or fc.free_port()
    run = tmp_path / f"{brand}-{auth}"
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "fake_cameras.py"), "--ffmpeg", FFMPEG, "--mediamtx", MEDIAMTX,
         "--brand", brand, "--auth", auth, "--user", "admin", "--password", password,
         "--channels", str(len(codecs.split(","))), "--codec", codecs, "--no-main", "--listen", "127.0.0.1",
         "--port", str(port), "--control-port", str(control), "--size", "320x180",
         "--status-file", str(run / "status.json"), "--run-dir", str(run / "run"), "--duration", "240"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 60
        while True:
            assert proc.poll() is None and time.monotonic() < end, "fake cameras did not start"
            try:
                if all(c["sending"] for c in fc.control_request(control, "GET", "/status", timeout=3)["channels"]):
                    break
            except fc.FakeCamError:
                pass
            time.sleep(0.3)
        yield port, control
    finally:
        try:
            fc.control_request(control, "POST", "/shutdown", timeout=5)
            proc.wait(20)
        except (fc.FakeCamError, subprocess.TimeoutExpired):
            proc.kill()


def dialog_probe(brand: str, port: int, password: str, channel: int = 1) -> dict:
    """What /api/cameras/test runs for these fields (blur off, to look at the picture)."""
    return cameras._probe_redacted(build_rtsp_url(brand, f"127.0.0.1:{port}", 554, "admin", password, channel),
                                   blur=False)


@needs_binaries
@pytest.mark.parametrize("brand,password", [("hikvision", HIK_PW), ("dahua", DAHUA_PW)])
def test_dialog_and_nvr_listing_log_in_with_digest_and_vendor_passwords(tmp_path, brand, password):
    """Acceptance 1 of #38 below the web page: the preset's H.264 (channel 1) and H.265 (channel 2) sub-streams show
    a whole picture through a Digest login with a password full of URL characters; a wrong one is named; the NVR
    listing logs in once and finds both channels."""
    with digest_cameras(tmp_path, brand, password) as (port, _):
        for channel in (1, 2):
            res = dialog_probe(brand, port, password, channel)
            assert res["ok"] and res["complete"] and grey_share(thumb(res)) < GREY_SHARE, res
            assert password not in str(res)
        res = dialog_probe(brand, port, password + "x")
        assert (res["ok"], res["code"]) == (False, "bad_credentials"), res
        scan = scan_nvr(brand, f"127.0.0.1:{port}", 554, "admin", password, max_channels=4, blur=False)
        assert (scan["ok"], scan["login"]) == (True, "checked"), scan
        assert [(c["channel"], c["online"]) for c in scan["channels"]] == [(1, True), (2, True), (3, False), (4, False)]
        assert password not in str(scan)


@needs_binaries
def test_sha256_digest_passes_the_check_but_not_opencvs_ffmpeg(tmp_path):
    """Hikvision offers SHA-256 Digest (its hardening guide recommends it; MD5 is the default).  SayGuard's own
    check answers it, but the FFmpeg inside OpenCV does not (it is refused 401), so the dialog says the camera sent
    no picture.  docs/CAMERA_SIMULATOR.md section 11 tells the owner to keep MD5."""
    with digest_cameras(tmp_path, "hikvision", HIK_PW, auth="digest-sha256", codecs="h264") as (port, _):
        url = build_rtsp_url("hikvision", f"127.0.0.1:{port}", 554, "admin", HIK_PW)
        assert check_access(url) == ("ok", 200)
        res = dialog_probe("hikvision", port, HIK_PW)
        assert (res["ok"], res["code"]) == (False, "no_video"), res


@needs_binaries
@pytest.mark.parametrize("brand,password", [("hikvision", HIK_PW), ("dahua", DAHUA_PW)])
def test_the_reader_reconnects_after_the_fake_cameras_restart(tmp_path, brand, password):
    """A camera (or NVR) that restarts: SayGuard's reader logs in again with Digest and gets frames, untouched."""
    port, control = fc.free_port(), fc.free_port()
    url = build_rtsp_url(brand, f"127.0.0.1:{port}", 554, "admin", password, channel=1)
    src = VideoSource("cam1", url)

    def frames_after(t: float, within: float) -> bool:
        end = time.monotonic() + within
        while time.monotonic() < end:
            pkt = src.latest()
            if pkt is not None and pkt.ts > t:
                return True
            time.sleep(0.2)
        return False

    try:
        with digest_cameras(tmp_path, brand, password, codecs="h265", port=port, control=control):
            src.start()
            assert frames_after(0, 30), "no frame before the restart"
        down = time.time()
        time.sleep(2)
        assert _free(port)
        with digest_cameras(tmp_path, brand, password, codecs="h265", port=port, control=control):
            assert frames_after(down + 2, 30), "no frame after the restart"
    finally:
        src.stop()

"""Camera endpoints.  No network (probes are faked); SAYGUARD_WORK is a temporary folder.  The PIN and the
login are tested in tests/test_auth.py.  Addresses are from the documentation range (RFC 5737)."""
from __future__ import annotations

import pytest
# Imported directly, not with importorskip: these tests carry the acceptance evidence for the
# camera endpoints, and fastapi and python-multipart are required dependencies (CI
# installs both).  A missing one must fail the run, not skip the module and leave it green.
# (create_app needs python-multipart for /api/asr; FastAPI itself checks it there.)
from fastapi.testclient import TestClient

from sayguard import cameras, cctv, server
from sayguard.server import create_app

SECRET = "Zq7secretpw"       # a camera password that must never come back to the browser


class FakeStore:
    def __init__(self):
        self.version = 0

    def recent(self, limit=50, since=None, kind=None):
        return []

    def get(self, event_id):
        return None

    def offline_since(self):            # B7: /api/state reads the open offline events and system_24h
        return {}

    def system_count(self, t0, t1):
        return 0


class FakeDetector:
    name = "YOLOv8s-helmet (Ultralytics, cpu)"     # the shape of the real backends' names


class FakeVerifier:
    label = "fake-verifier"


class FakeLLM:
    """Same interface as sayguard.llm.LLMClient: available() is a plain (blocking) method,
    which the server calls through run_in_threadpool."""

    def available(self) -> bool:
        return True

    def status(self) -> dict:
        return {"ok": True, "code": "ok", "error": None, "retry_in_s": None, "online": True, "model": "test-llm"}


class FakePipe:
    def __init__(self):
        self.cfg = {
            "site_name": "Test Site",
            "cameras": [{"id": "cam01", "name": "Entrance", "zone": "gate"}],
            "zones": {"gate": {"name": "Gate", "zh": "大門"}},
            "llm": {"model": "test-llm"},
            "server": {"allowed_hosts": ["testserver", "localhost", "127.0.0.1"]}
        }
        self.detector = FakeDetector()
        self.verifier = FakeVerifier()
        self.llm = FakeLLM()
        self.store = FakeStore()
        self.states = {}
        self.fps_target = 10.0
        self.blur = False

    def start(self):
        pass

    def stop(self):
        pass

    def status(self):
        """The keys of sayguard.pipeline.Pipeline.status() that the server reads; "hailo" has
        the shape of Pipeline.hailo_estimate() (load_batch8_pct is None when not comparable)."""
        return {
            "detector": self.detector.name,
            "cameras": {"cam01": {"online": True, "fps": 10.0, "people": 0, "no_helmet": 0}},
            "hailo": {"comparable": True, "load_batch8_pct": 35.0},
            "alerts_24h": {"total": 0, "confirmed": 0, "false_alarms": 0, "unchecked": 0,
                           "not_applicable": 0},
        }


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    return tmp_path


class FakeProbe:
    """Stands in for sayguard.cctv.probe_camera_connection and records the URLs it gets.
    Its failure echoes the raw URL, as an OpenCV/FFmpeg error text can."""

    def __init__(self):
        self.mode = "ok"
        self.calls: list[str] = []
        self.kwargs: list[dict] = []
        self.timeouts: list[float] = []

    def __call__(self, url, timeout_s=3.5, **kwargs):
        self.calls.append(url)
        self.kwargs.append(kwargs)
        self.timeouts.append(timeout_s)
        if self.mode == "raise":
            raise RuntimeError("the probe broke")
        if self.mode == "fail":
            return {"ok": False, "code": "no_video", "latency_ms": 9, "error": f"The test failed: cannot open {url}",
                    "message": f"failed {url}"}
        return {"ok": True, "code": None, "latency_ms": 5, "width": 640, "height": 360,
                "snapshot_jpeg_b64": "", "message": "Connected (640x360, 5 ms)"}


@pytest.fixture
def probes(monkeypatch):
    probe = FakeProbe()
    monkeypatch.setattr(cameras, "probe_camera_connection", probe)  # /api/cameras/test
    monkeypatch.setattr(cctv, "probe_camera_connection", probe)     # the NVR scan's thumbnails
    # the NVR scan's TCP check, login check and channel checks (no network here; tests/test_camera_nvr.py has them)
    monkeypatch.setattr(cctv, "_reachable", lambda ep, deadline=None: True)
    monkeypatch.setattr(cctv, "check_login", lambda url, deadline, in_path=False: ("accepted", 200))
    monkeypatch.setattr(cctv, "check_access", lambda url, deadline=None: ("ok", 200))
    return probe


@pytest.fixture
def client(work, probes):
    app = create_app(FakePipe())
    # a browser on the SayGuard PC: this config (no local_file) has no login and answers loopback peers only
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


def test_camera_templates_api(client):
    res = client.get("/api/cameras/templates")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)
    brands = {item["id"] for item in data}
    assert {"hikvision", "dahua", "uniview", "hanwha", "vivotek", "xmeye"} <= brands


def test_camera_test_api(client, probes):
    res = client.post("/api/cameras/test", json={
        "brand": "hikvision", "ip": "192.0.2.1", "port": 554,
        "user": "admin", "password": SECRET, "channel": 1
    })
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert probes.calls == ["rtsp://admin:" + SECRET + "@192.0.2.1:554/Streaming/Channels/102"]
    assert data["rtsp_url"] == "rtsp://***@192.0.2.1:554/Streaming/Channels/102"
    assert SECRET not in res.text


@pytest.mark.parametrize("mode", ["ok", "fail"])
def test_camera_test_xmeye_password_is_masked(client, probes, mode):
    probes.mode = mode
    res = client.post("/api/cameras/test", json={
        "brand": "xmeye", "ip": "192.0.2.1", "user": "admin", "password": SECRET, "channel": 2
    })
    assert res.status_code == 200
    assert SECRET in probes.calls[0]                 # the camera gets the real password ...
    assert SECRET not in res.text                    # ... the browser never sees it
    data = res.json()
    assert data["rtsp_url"] == "rtsp://192.0.2.1:554/user=***&password=***&channel=2&stream=1.sdp"
    if mode == "fail":
        assert "password=***" in data["error"] and "password=***" in data["message"]


def test_camera_test_custom_url_is_masked(client, probes):
    probes.mode = "fail"
    res = client.post("/api/cameras/test", json={
        "brand": "custom", "ip": "", "custom_url": f"rtsp://admin:{SECRET}@198.51.100.7:554/s1"
    })
    assert res.status_code == 200
    assert SECRET not in res.text
    assert res.json()["rtsp_url"] == "rtsp://***@198.51.100.7:554/s1"


@pytest.mark.parametrize("field", ["custom_url", "ip"])
@pytest.mark.parametrize("source", [
    "C:/Windows/Web/Wallpaper/Windows/img0.jpg", "/etc/hosts", "file:///C:/Users/x/photo.jpg",
    "concat:a.mp4|b.mp4", "0", "ftp://198.51.100.7/x",
])
def test_camera_test_custom_source_must_be_a_network_stream(client, probes, field, source):
    """FFmpeg opens local files too: the endpoint would hand back a picture of any image or
    video the service account can read.  Refused before anything is opened."""
    body = {"brand": "custom", "ip": "", "custom_url": ""}
    body[field] = source
    res = client.post("/api/cameras/test", json=body)
    # 422 {code, message} since B6, as docs/INTERFACES.md section 3 says; #33's acceptance text says 400, which the
    # lead changed for B6 in the first review of PR #79 (item 3)
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_url" and "rtsp://" in res.json()["detail"]["message"]
    assert probes.calls == []


@pytest.mark.parametrize("url", ["rtsp://198.51.100.7:554/s1", "rtsps://198.51.100.7/s1",
                                 "http://198.51.100.7/video.mjpg", "https://198.51.100.7/v"])
def test_camera_test_custom_network_streams_are_probed(client, probes, url):
    res = client.post("/api/cameras/test", json={"brand": "custom", "ip": "", "custom_url": url})
    assert res.status_code == 200 and res.json()["ok"] is True
    assert probes.calls == [url]


@pytest.mark.parametrize("mode", ["ok", "fail"])
def test_camera_test_custom_url_gets_the_typed_credentials(client, probes, mode):
    """Before: brand custom ignored the user name and password fields, so the probe went out
    without them and failed with a misleading 'check the password' message."""
    probes.mode = mode
    res = client.post("/api/cameras/test", json={
        "brand": "custom", "ip": "rtsp://198.51.100.7:554/stream1", "user": "admin", "password": SECRET
    })
    assert res.status_code == 200
    assert probes.calls == [f"rtsp://admin:{SECRET}@198.51.100.7:554/stream1"]
    assert res.json()["rtsp_url"] == "rtsp://***@198.51.100.7:554/stream1"
    assert SECRET not in res.text


def test_camera_test_custom_url_in_custom_url_field_gets_them_too(client, probes):
    res = client.post("/api/cameras/test", json={
        "brand": "custom", "ip": "", "custom_url": "http://198.51.100.7/video.mjpg",
        "user": "op", "password": "p@ss/w:rd#1"
    })
    assert res.status_code == 200
    assert probes.calls == ["http://op:p%40ss%2Fw%3Ard%231@198.51.100.7/video.mjpg"]


@pytest.mark.parametrize("body,code", [
    ({"ip": "rtsp://198.51.100.7:554/stream1", "channel": 3}, "single_channel"),   # was probed, channel ignored
    ({"ip": "192.0.2.1"}, "invalid_url"),                                         # a bare address: no path
    ({"ip": f"rtsp://admin:{SECRET}@198.51.100.7/s1", "user": "op", "password": "pw2"}, "credentials_twice"),
])
def test_camera_test_custom_refuses_what_it_cannot_use(client, probes, body, code):
    res = client.post("/api/cameras/test", json={"brand": "custom", **body})
    assert res.status_code == 422 and res.json()["detail"]["code"] == code
    assert probes.calls == []
    assert SECRET not in res.text


@pytest.mark.parametrize("password", ["Zq7/se#cret", "Zq7/se?cret", "Zq7 se/cret", "p@ss/w0rd"])
def test_camera_test_custom_url_with_raw_characters_is_masked(client, probes, password):
    """A password typed raw into a custom URL ('/' with '#', '?' or a space) came back in rtsp_url.
    Since #19 the test probes what a save would open, and a save refuses such a URL (where the address
    ends is unclear), so the test refuses it too, before anything is opened, and still echoes nothing."""
    probes.mode = "fail"                     # the failure text echoes the URL too
    res = client.post("/api/cameras/test", json={
        "brand": "custom", "ip": "", "custom_url": f"rtsp://admin:{password}@198.51.100.7/live"
    })
    assert res.status_code == 422 and probes.calls == []
    assert res.json()["detail"]["code"] == "invalid_url"
    assert password not in res.text and "cret" not in res.text and "w0rd" not in res.text


@pytest.mark.parametrize("url,masked", [
    (f"http://198.51.100.7/cgi-bin/hi3510/snap.cgi?&-getstream&-usr=admin&-pwd={SECRET}",
     "http://198.51.100.7/cgi-bin/hi3510/snap.cgi?&-getstream&-usr=***&-pwd=***"),
    (f"http://198.51.100.7/snapshot.cgi?login={SECRET}&w=640", "http://198.51.100.7/snapshot.cgi?login=***&w=640"),
], ids=["dash-names", "login"])
@pytest.mark.parametrize("mode", ["ok", "fail"])
def test_camera_test_cgi_credential_parameters_are_masked(client, probes, url, masked, mode):
    """HiSilicon / INSTAR CGIs take ?-usr=..&-pwd=.., and 'login' is in the credential parameter
    list of docs/INTERFACES.md (PR #61).  Both came back to the browser (and into the log)
    unmasked."""
    probes.mode = mode                       # the failure text echoes the URL too
    res = client.post("/api/cameras/test", json={"brand": "custom", "ip": "", "custom_url": url})
    assert res.status_code == 200
    assert probes.calls == [url]             # the camera gets the real URL ...
    assert SECRET not in res.text            # ... the browser never sees it
    assert res.json()["rtsp_url"] == masked


@pytest.mark.parametrize("field", ["ip", "custom_url", "user", "password"])
def test_camera_test_overlong_field_is_a_422_that_does_not_echo_it(client, probes, field):
    """A 128 KB custom_url used to hold the event loop for seconds in redact().  The rest of
    the body is valid, so only the length check can refuse it."""
    body = {"brand": "custom", "ip": "rtsp://198.51.100.7/s1", "custom_url": "", "user": "",
            "password": ""}
    body[field] = "rtsp://198.51.100.7/" + "://" + SECRET * 300
    res = client.post("/api/cameras/test", json=body)
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert detail["code"] == "field_too_long" and "2048" in detail["message"]
    assert SECRET not in res.text
    assert probes.calls == []


@pytest.mark.parametrize("path", ["/api/cameras/test", "/api/cameras/nvr-channels"])
@pytest.mark.parametrize("body", [
    {"brand": "xmeye", "user": "admin", "password": SECRET},              # 'ip' missing
    {"brand": "xmeye", "ip": "192.0.2.1", "user": "admin", "password": 735190246},   # not a string
])
def test_rejected_body_is_not_echoed_in_the_422(client, probes, path, body):
    """FastAPI's default 422 sent the rejected input back: for a missing field, the whole body,
    camera password included."""
    res = client.post(path, json=body)
    assert res.status_code == 422
    assert SECRET not in res.text and "735190246" not in res.text
    assert res.json()["detail"][0]["loc"][0] == "body"       # still says which field is wrong
    assert probes.calls == []


def test_camera_test_unknown_brand_is_a_422(client, probes):
    res = client.post("/api/cameras/test", json={
        "brand": "hikvison", "ip": "192.0.2.1", "user": "admin", "password": SECRET
    })
    assert res.status_code == 422 and res.json()["detail"]["code"] == "unknown_brand"
    assert probes.calls == []


def test_camera_test_credentials_pasted_into_the_address_are_refused(client, probes):
    res = client.post("/api/cameras/test", json={
        "brand": "hikvision", "ip": f"rtsp://admin:{SECRET}@192.0.2.1", "user": "op", "password": "pw2"
    })
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_ip"
    assert probes.calls == []                      # nothing went to a host named 'admin'
    assert SECRET not in res.text


@pytest.mark.parametrize("brand", ["hanwha", "vivotek"])
def test_camera_test_single_camera_template_rejects_channel_2(client, probes, brand):
    res = client.post("/api/cameras/test", json={
        "brand": brand, "ip": "192.0.2.1", "user": "admin", "password": SECRET, "channel": 2
    })
    assert res.status_code == 422 and res.json()["detail"]["code"] == "single_channel"
    assert "single camera" in res.json()["detail"]["message"]
    assert probes.calls == []


@pytest.mark.parametrize("brand", ["hikvision", "dahua", "uniview", "xmeye"])
def test_nvr_channels_do_not_return_credentials(client, probes, brand):
    res = client.post("/api/cameras/nvr-channels", json={
        "brand": brand, "ip": "192.0.2.1", "user": "admin", "password": SECRET, "max_channels": 4
    })
    assert res.status_code == 200
    chans = res.json()["channels"]
    assert [c["channel"] for c in chans] == [1, 2, 3, 4]
    assert len(probes.calls) == 4 and all(SECRET in u for u in probes.calls)
    assert SECRET not in res.text
    assert all("***" in c["url"] for c in chans)


def test_nvr_channels_hanwha_is_a_4xx(client, probes):
    res = client.post("/api/cameras/nvr-channels", json={
        "brand": "hanwha", "ip": "192.0.2.1", "user": "admin", "password": SECRET, "max_channels": 8
    })
    assert res.status_code == 422 and res.json()["detail"]["code"] == "single_channel"
    assert "Hanwha" in res.json()["detail"]["message"]
    assert probes.calls == []


@pytest.mark.parametrize("brand", ["custom", "nosuchbrand"])
def test_nvr_channels_custom_or_unknown_brand_is_a_4xx(client, probes, brand):
    """A custom URL has no channel: a scan would report the same stream N times as N channels."""
    res = client.post("/api/cameras/nvr-channels", json={
        "brand": brand, "ip": "192.0.2.1", "user": "admin", "password": SECRET, "max_channels": 4
    })
    assert 400 <= res.status_code < 500
    assert probes.calls == []


def test_nvr_channels_max_channels_is_bounded(client, probes):
    res = client.post("/api/cameras/nvr-channels", json={
        "brand": "hikvision", "ip": "192.0.2.1", "max_channels": 10_000
    })
    assert res.status_code == 422
    assert probes.calls == []


PROBES = [("/api/cameras/test", {"brand": "hikvision", "ip": "192.0.2.1", "user": "admin", "password": SECRET}),
          ("/api/cameras/nvr-channels", {"brand": "hikvision", "ip": "192.0.2.1", "user": "admin",
                                         "password": SECRET, "max_channels": 2})]


@pytest.mark.parametrize("path,body", PROBES, ids=["test", "nvr"])
def test_probes_run_one_at_a_time_across_test_and_scan(client, probes, path, body):
    """OpenCV opens one FFmpeg stream at a time for the whole process: a second test or scan would queue behind
    the first and hold up the cameras that are reconnecting.  The camera test and the NVR scan share one lock
    (PR #5's review); while it is taken either answers 409 probe_busy at once, without probing."""
    assert cameras._probe_lock.acquire(blocking=False)           # another test or scan is running
    try:
        res = client.post(path, json=body)
        assert res.status_code == 409 and res.json()["detail"]["code"] == "probe_busy"
        assert probes.calls == [] and SECRET not in res.text
    finally:
        cameras._probe_lock.release()
    assert client.post(path, json=body).status_code == 200
    assert len(probes.calls) == (2 if "nvr" in path else 1)          # max_channels 2, or the one test
    assert not cameras._probe_lock.locked()                         # released after the probe
    probes.mode = "raise"                                           # a probe that breaks releases it too
    with pytest.raises(RuntimeError):
        client.post(path, json=body)
    assert not cameras._probe_lock.locked()


@pytest.mark.parametrize("path,body", PROBES, ids=["test", "nvr"])
@pytest.mark.parametrize("field,value", [("user", "admin\r\nX-Injected: 1"), ("password", "pw\nX: 1"),
                                         ("password", "pw\tx")])
def test_control_characters_in_credentials_are_refused(client, probes, path, body, field, value):
    """Round 3 of the review: a line break in the user name ended up in the Digest header as it was."""
    res = client.post(path, json={**body, field: value})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_credentials"
    assert probes.calls == [] and "X-Injected" not in res.text


def test_a_failed_scan_releases_the_probe_lock(client, probes):
    body = {"brand": "hanwha", "ip": "192.0.2.1", "user": "admin", "password": SECRET, "max_channels": 2}
    assert client.post("/api/cameras/nvr-channels", json=body).status_code == 422
    assert not cameras._probe_lock.locked()


def test_the_probe_lock_is_held_while_the_probe_runs(client, probes, monkeypatch):
    seen = []
    monkeypatch.setattr(cameras, "probe_camera_connection",
                        lambda url, t=3.5, **kw: seen.append(cameras._probe_lock.locked()) or {"ok": True})
    assert client.post(PROBES[0][0], json=PROBES[0][1]).status_code == 200
    assert seen == [True] and not cameras._probe_lock.locked()


@pytest.mark.parametrize("blur", [True, False])
def test_the_test_thumbnail_follows_blur_faces(work, probes, blur):
    """The dialog was the one place of the dashboard that showed faces unblurred (PR #5's review): the test
    asks for a pixelated thumbnail whenever the running pipeline blurs faces (privacy.blur_faces)."""
    pipe = FakePipe()
    pipe.blur = blur
    # a loopback peer, as the client fixture: B5 (#32) lets other peers in only after a login
    client = TestClient(create_app(pipe), base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
    assert client.post(PROBES[0][0], json=PROBES[0][1]).status_code == 200
    assert probes.kwargs == [{"blur": blur}]


def test_the_test_waits_long_enough_for_an_h264_key_frame(client, probes):
    """#33 (the lead's B6 addition): an H.264 stream joined between key frames opens only once a key frame came,
    up to 3.9 s on B2's fake cameras (2 s GOP; 2.1-3.9 s measured on the development PC), against the old 3.5 s.
    The dialog's test gives FFmpeg PROBE_TIMEOUT_S, at least a GOP plus that open time."""
    assert client.post(PROBES[0][0], json=PROBES[0][1]).status_code == 200
    assert probes.timeouts == [cameras.PROBE_TIMEOUT_S] and cameras.PROBE_TIMEOUT_S >= 6.0


@pytest.mark.parametrize("body", [
    {"brand": "hikvision", "ip": "192.168..10", "user": "admin", "password": SECRET},
    {"brand": "custom", "ip": "", "custom_url": f"rtsp://admin:{SECRET}@192.168..10/live"},
    {"brand": "hikvision", "ip": "a" * 70 + ".example", "user": "admin", "password": SECRET},
], ids=["empty-label", "custom-empty-label", "label-over-63"])
def test_a_mistyped_address_is_unreachable_not_a_500(work, monkeypatch, body):
    """The real probe, through the API: '192.168..10' cannot even be encoded as a name (a UnicodeError, which is
    a ValueError, not OSError), and once answered 500.  It is 'unreachable', and FFmpeg is never asked."""
    monkeypatch.setattr(cctv, "_open", lambda *a: pytest.fail("FFmpeg was asked to open a mistyped address"))
    client = TestClient(create_app(FakePipe()), base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
    res = client.post("/api/cameras/test", json=body)
    assert res.status_code == 200, res.text
    assert (res.json()["ok"], res.json()["code"]) == (False, "unreachable") and SECRET not in res.text
    scan = client.post("/api/cameras/nvr-channels", json={**body, "brand": "hikvision", "max_channels": 2})
    if body["brand"] != "custom":
        assert scan.status_code == 200 and (scan.json()["ok"], scan.json()["code"]) == (False, "unreachable")
    assert not cameras._probe_lock.locked()


def test_a_failed_test_keeps_its_code(client, probes):
    probes.mode = "fail"
    res = client.post(PROBES[0][0], json=PROBES[0][1])
    data = res.json()
    assert data["ok"] is False and data["code"] == "no_video" and SECRET not in res.text


def test_nvr_channels_overlong_field_is_a_422(client, probes):
    res = client.post("/api/cameras/nvr-channels", json={
        "brand": "hikvision", "ip": "192.0.2.1", "user": "admin", "password": SECRET * 300
    })
    assert res.status_code == 422 and res.json()["detail"]["code"] == "field_too_long"
    assert SECRET not in res.text and probes.calls == []


# ---- PIN and login ----
# The PIN tests moved to tests/test_auth.py with the login (B5, #32): the PIN and sessions belong to a config
# that saves settings.  This config has no local_file, so it has no login at all:

def test_a_config_without_local_file_has_no_login(client, probes):
    """/api/auth answers 409 settings_off, and a local request may write without a session, as before."""
    res = client.get("/api/auth/status")
    assert res.status_code == 409 and res.json()["detail"]["code"] == "settings_off"
    assert client.post("/api/auth/setup", json={"pin": "482915"}).status_code == 409
    assert client.post("/api/cameras/test", json={"brand": "hikvision", "ip": "192.0.2.1"}).status_code == 200


def test_a_config_without_local_file_refuses_lan_peers(work, probes):
    """It has no login, so a request from another computer is refused, reads included (serve never binds
    the LAN for it either: auth.bind_host)."""
    lan = TestClient(create_app(FakePipe()), base_url="http://127.0.0.1:8000", client=("192.0.2.50", 50000))
    for res in (lan.get("/api/state"), lan.get("/api/config"), lan.get("/stream/cam01"),
                lan.post("/api/cameras/test", json={"brand": "hikvision", "ip": "192.0.2.1"})):
        assert res.status_code == 403 and res.json()["detail"]["code"] == "lan_off"
    assert lan.get("/").status_code == 200          # the page itself, which then says so
    assert probes.calls == []


def test_state_does_not_carry_the_plain_status(client):
    """Nothing reads it there, it rebuilt the diagnosis on every poll, and it is the one line
    that clashes with PR #61's build_state.  The plain status lives at /api/status/plain until
    C4 (#47) moves it to sayguard/status.py."""
    state = client.get("/api/state")
    assert state.status_code == 200 and "plain_status" not in state.json()


def test_plain_status_api(client):
    res = client.get("/api/status/plain")
    assert res.status_code == 200
    data = res.json()
    for key in ("level", "summary", "camera_summary", "chip_summary", "issues", "actions"):
        assert key in data
    assert data["camera_summary"] == "攝影機連線: 1/1 上線"
    assert "CPU" in data["chip_summary"] and "未使用 UGen300" in data["chip_summary"]


def _plain(detector_name, hailo=None, cameras=None):
    pipe = FakePipe()
    pipe.detector.name = detector_name          # an instance attribute: FakeDetector is untouched
    s = pipe.status()
    if hailo is not None:
        s["hailo"] = hailo
    if cameras is not None:
        s["cameras"] = cameras
    s["llm_online"] = True
    return server.build_plain_status(pipe, s)


def test_plain_status_reads_the_real_hailo_estimate():
    """Pipeline.status() has no 'hailo_load_estimate'; reading it made the chip load always 0%."""
    name = "YOLOv8s-helmet (HailoRT, Hailo-10H, batch 8)"
    assert "約 35%" in _plain(name)["chip_summary"]
    not_comparable = _plain(name, hailo={"comparable": False, "load_batch8_pct": None})
    assert "無法估計" in not_comparable["chip_summary"] and "0%" not in not_comparable["chip_summary"]


def test_plain_status_tells_cuda_from_cpu():
    assert "GPU" in _plain("YOLOv8s-helmet (Ultralytics, cuda)")["chip_summary"]
    assert "CPU" in _plain("YOLOv8s-helmet (Ultralytics, cpu)")["chip_summary"]


def test_plain_status_names_the_offline_cameras():
    d = _plain("YOLOv8s-helmet (Ultralytics, cpu)",
               cameras={"cam01": {"online": True}, "cam02": {"online": False}})
    assert d["level"] == "error"
    assert any("cam02" in s for s in d["issues"])


def test_plain_status_without_cameras_points_at_what_exists():
    """Before B6 there was no '新增攝影機' button and the wizard saved no camera.  Since B6 (#33) the button is
    there, but only a configuration that saves settings (local_file) outside warehouse mode can use it."""
    d = _plain("YOLOv8s-helmet (Ultralytics, cpu)", cameras={})          # FakePipe: no local_file
    advice = " ".join(d["actions"])
    assert "新增攝影機" not in advice
    assert "site.yaml" in advice and "cameras" in advice
    pipe = FakePipe()
    pipe.cfg["local_file"] = "@work/state/local.yaml"
    s = {**pipe.status(), "cameras": {}, "llm_online": True}
    assert "新增攝影機" in " ".join(server.build_plain_status(pipe, s)["actions"])
    pipe.cfg["site"] = {"calibration": "x"}                              # warehouse mode, saving settings
    advice = " ".join(server.build_plain_status(pipe, s)["actions"])
    assert "新增攝影機" not in advice and "倉儲模式" in advice and "不會存檔" not in advice

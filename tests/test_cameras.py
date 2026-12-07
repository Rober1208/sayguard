"""B4 (#19): the camera list is saved in local.yaml and applied by rebuilding the pipeline.

These run the real code path: create_app, the /api/cameras router, update_local writing local.yaml,
load_config reading it back, and real Pipeline objects (rules, event store, verifier) built and swapped by
cameras.rebuild.  Two things are stand-ins, so the tests need no model, GPU or network:
- the detector (make_detector) returns no detections;
- the camera reader (pipeline.VideoSource) opens nothing.
Stored secrets use SAYGUARD_TEST_SECRETS=1 ("test:" tokens) so the same tests run on Linux CI; the real
DPAPI is tested in test_dpapi.py.  Addresses are from the documentation range (RFC 5737).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from fastapi.testclient import TestClient

from sayguard import cameras, config, dpapi, pipeline, server
from sayguard.config import load_and_build, load_config, read_local
from sayguard.runtime import current
from sayguard.server import create_app

SECRET = "Zq7@se/cret:pw"          # '@', '/' and ':' must not change where the URL points
XMEYE_SECRET = "Xm9secretpw"
HOSTS = ["testserver", "localhost", "127.0.0.1"]


class FakeDetector:
    name = "fake-detector"

    def __init__(self):
        self.closed = 0

    def infer(self, frames):
        return [[] for _ in frames]

    def status(self):
        return {"ok": True, "error": None, "retry_in_s": None}

    def close(self):
        self.closed += 1


class FakeSource:
    """Stands in for VideoSource: records what the pipeline asked it to open, opens nothing."""
    opened: list[str] = []

    def __init__(self, cam_id, source, on_status_change=None):
        self.cam_id, self.source = cam_id, source
        self.kind, self.live, self.online, self.native_fps = "stream", True, False, 0.0
        self.started = self.stopped = False
        self.reported_off = False
        self.dead = False
        FakeSource.opened.append(str(source))

    def carry_offline(self):
        self.reported_off = True

    def rebind(self, on_status_change):
        self.on_status_change = on_status_change

    def start(self):
        self.started = True
        return self

    def stop(self):
        self.stopped = True

    def latest(self):
        return None


BASE = {
    "site_name": "Test Plant",
    "detector": {"backend": "fake"},
    "llm": {"base_url": "http://127.0.0.1:9", "model": "test-llm", "timeout_s": 1},
    "verifier": {"enabled": False},
    "open_vocab": {"enabled": False},
    "streams": {"fps": 10},
    "privacy": {"blur_faces": True},
    "server": {"allowed_hosts": HOSTS},
    "zones": {"gate": {"en": "Gate", "zh": "大門"}, "yard": {"en": "Yard", "zh": "堆置場"}},
    "cameras": [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "rtsp://192.0.2.1:554/live"}],
    "rules_file": "@work/state-t/rules.json",
    "events_db": "@work/state-t/events.db",
    "snapshots_dir": "@work/state-t/snapshots",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: FakeDetector())
    monkeypatch.setattr(pipeline, "VideoSource", FakeSource)
    monkeypatch.setattr(pipeline.LLMClient, "available", lambda self: False)
    FakeSource.opened = []
    return tmp_path


def write_config(tmp_path: Path, name: str = "t", **changes) -> Path:
    cfg = json.loads(json.dumps(BASE))
    cfg["local_file"] = f"@work/state-{name}/local.yaml"
    for k, v in changes.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    p = tmp_path / f"{name}.yaml"
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return p


def local_file(tmp_path: Path, name: str = "t") -> Path:
    return tmp_path / f"state-{name}" / "local.yaml"


OWNER_PIN = "246810"


def owner_client(app) -> TestClient:
    """A browser at the SayGuard PC (a loopback peer), logged in: since B5 (#32) every write on a config that
    saves settings needs a session.  Sets the first PIN (which logs in), or logs in with it when it is set."""
    client = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
    if config.saves_settings(current(app).cfg):
        has_pin = client.get("/api/auth/status").json()["has_pin"]
        res = client.post("/api/auth/login" if has_pin else "/api/auth/setup", json={"pin": OWNER_PIN})
        assert res.status_code == 200, res.text
    return client


def make_app(path: Path, overrides=None):
    cfg, pipe = load_and_build(path, overrides)
    app = create_app(pipe, overrides=overrides)
    return app, owner_client(app)


@pytest.fixture
def served(env):
    app, client = make_app(write_config(env))
    yield app, client
    cameras.stop_current(app, wait_s=1)


HIK = {"name": "Dock", "zone": "yard", "brand": "hikvision", "ip": "192.0.2.10", "user": "admin",
       "password": SECRET}


# ---------------------------------------------------------------------------------- acceptance
def test_added_camera_is_listed_without_its_password(served, env):
    app, client = served
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 201, res.text
    cam = res.json()
    assert cam["id"] == "cam02" and cam["has_password"] is True and cam["needs_password"] is False
    listed = client.get("/api/cameras").json()
    assert [c["id"] for c in listed] == ["cam01", "cam02"]
    assert "password" not in listed[1] and "password_enc" not in listed[1]
    for path in ("/api/cameras", "/api/config", "/api/state"):
        body = client.get(path).text
        assert SECRET not in body and "se%2Fcret" not in body and "test:" not in body, path
    # applied: the running pipeline is a new one, and it opens the camera with its password
    rt = current(app)
    assert "cam02" in rt.pipe.states and rt.pipe.states["cam02"].source.started
    assert "cam02" in [c["id"] for c in client.get("/api/config").json()["cameras"]]


def test_added_camera_is_still_there_after_load_config_again(served, env):
    app, client = served
    assert client.post("/api/cameras", json=HIK).status_code == 201
    cfg = load_config(write_config(env))           # a restart reads the same files
    cam = next(c for c in cfg["cameras"] if c["id"] == "cam02")
    assert cam["name"] == "Dock" and cam["zone"] == "yard"
    # in memory only: the URL is built with the password, percent-encoded so the host stays the host
    assert cam["source"] == "rtsp://admin:Zq7%40se%2Fcret%3Apw@192.0.2.10:554/Streaming/Channels/102"
    assert [c["id"] for c in read_local(cfg)["cameras"]] == ["cam01", "cam02"]


def test_deleted_camera_is_gone(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    res = client.delete("/api/cameras/cam02")
    assert res.status_code == 200
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01"]
    assert "cam02" not in current(app).pipe.states
    assert "cam02" not in [c["id"] for c in load_config(write_config(env))["cameras"]]
    assert client.delete("/api/cameras/cam02").status_code == 404


def test_local_yaml_has_no_password_in_plain_text(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    client.post("/api/cameras", json={"name": "Typed URL", "zone": "gate", "brand": "custom",
                                      "source": f"rtsp://admin:{quote(SECRET, safe='')}@192.0.2.11:554/stream1"})
    text = local_file(env).read_text(encoding="utf-8")
    assert SECRET not in text
    for part in ("Zq7", "se/cret", "se%2Fcret", "cret:pw"):
        assert part not in text
    saved = yaml.safe_load(text)["cameras"]
    assert all(dpapi.unprotect(c["password_enc"]) == SECRET for c in saved[1:])
    assert saved[2]["source"] == "rtsp://{user}:{password}@192.0.2.11:554/stream1" and saved[2]["user"] == "admin"


def test_xmeye_url_is_masked_in_api_answers_and_logs(served, env, caplog, monkeypatch):
    app, client = served
    probed = []

    def probe(url, timeout_s=3.5, **kw):    # fails the way FFmpeg does: its text quotes the raw URL
        probed.append(url)
        logging.getLogger("sayguard.cctv").warning("cannot open %s", cameras.redact(url))
        return {"ok": False, "latency_ms": 3, "error": f"cannot open {url}", "message": f"failed {url}"}

    monkeypatch.setattr(cameras, "probe_camera_connection", probe)
    caplog.set_level(logging.DEBUG)
    body = {"name": "White box", "zone": "gate", "brand": "xmeye", "ip": "192.0.2.12", "user": "admin",
            "password": XMEYE_SECRET, "channel": 2}
    answers = [client.post("/api/cameras", json=body)]
    answers += [client.get(p) for p in ("/api/cameras", "/api/config", "/api/state")]
    answers.append(client.patch("/api/cameras/cam02", json={"name": "White box 2"}))
    answers.append(client.post("/api/cameras/cam02/test"))     # the stored address, with its password
    assert [r.status_code for r in answers] == [201, 200, 200, 200, 200, 200]
    for r in answers:
        assert XMEYE_SECRET not in r.text
    assert "password=***" in answers[-1].json()["error"]
    # the password really is in the URLs that are opened: the masking above is not vacuous
    src = current(app).pipe.states["cam02"].source.source
    assert f"password={XMEYE_SECRET}" in src and "channel=2" in src
    assert probed == [src]
    logged = [r.getMessage() for r in caplog.records]
    assert not any(XMEYE_SECRET in m for m in logged)
    assert any("cam02 added" in m and "password=***" in m for m in logged)


def test_serve_starts_with_an_empty_camera_list(env):
    path = write_config(env, cameras=[])
    app, client = make_app(path)
    with client:                                   # runs startup (pipe.start) and shutdown
        assert client.get("/api/cameras").json() == []
        state = client.get("/api/state")
        assert state.status_code == 200 and state.json()["cameras"] == {}
        assert client.get("/api/config").json()["cameras"] == []
        assert client.get("/").status_code == 200
    assert current(app).pipe._stop.is_set()


def test_saved_empty_list_wins_over_the_base_list(served, env):
    app, client = served
    assert client.delete("/api/cameras/cam01").status_code == 200
    assert yaml.safe_load(local_file(env).read_text(encoding="utf-8"))["cameras"] == []
    assert load_config(write_config(env))["cameras"] == []          # not the base config's cam01 again
    assert current(app).pipe.states == {}
    assert client.get("/api/cameras").json() == []
    assert client.post("/api/cameras", json=HIK).json()["id"] == "cam02"   # cam01 is not reused either


def test_a_failed_build_opens_no_detector(env, monkeypatch):
    """The detector (on the UGen300: the chip) is the last thing Pipeline.__init__ opens, so a build
    that fails before it leaves nothing open for the fallback build to collide with."""
    made = []
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: made.append(FakeDetector()) or made[-1])
    path = write_config(env, verifier={"enabled": True, "backend": "no-such-backend"})
    with pytest.raises(ValueError, match="no-such-backend"):
        load_and_build(path)
    assert made == []


# ---------------------------------------------------------------------------------- ids
def test_ids_are_never_reused(served, env):
    app, client = served
    a = client.post("/api/cameras", json=HIK).json()["id"]
    client.delete(f"/api/cameras/{a}")
    b = client.post("/api/cameras", json=HIK).json()["id"]
    assert (a, b) == ("cam02", "cam03")


def test_next_id_is_above_ids_in_rules_and_events(served, env):
    app, client = served
    state = env / "state-t"
    (state / "rules.json").write_text(json.dumps([{"name": "x", "cameras": ["cam15"]}]), encoding="utf-8")
    con = sqlite3.connect(state / "events.db")
    con.execute("INSERT INTO events (id, ts, cam_id, cam_name, zone, rule_id, rule_name, rule_type, severity, "
                "message) VALUES ('e1', 1, 'cam20', 'old', 'gate', 'r', 'r', 'no_helmet', 'high', 'm')")
    con.commit()
    con.close()
    assert client.post("/api/cameras", json=HIK).json()["id"] == "cam21"


def test_ids_in_a_local_yaml_that_was_set_aside_are_not_reused(served, env):
    app, client = served
    for _ in range(3):
        client.post("/api/cameras", json=HIK)                    # cam02, cam03, cam04
    with open(local_file(env), "a", encoding="utf-8") as f:     # damaged: a hand edit gone wrong
        f.write("cameras: [unclosed\n")
    cameras.stop_current(app, wait_s=1)
    app2, client2 = make_app(write_config(env))
    try:
        assert "set aside" in client2.get("/api/state").json()["config_state"]["error"]
        assert client2.post("/api/cameras", json=HIK).json()["id"] == "cam05"
    finally:
        cameras.stop_current(app2, wait_s=1)


def test_a_post_that_sends_an_id_is_a_422(served):
    app, client = served
    res = client.post("/api/cameras", json={**HIK, "id": "cam07"})
    assert res.status_code == 422 and SECRET not in res.text


# ---------------------------------------------------------------------------------- fields
@pytest.mark.parametrize("change, code", [
    ({"ip": "rtsp://192.0.2.10"}, "invalid_ip"),
    ({"ip": "192.0.2.10/live"}, "invalid_ip"),
    ({"ip": "admin:pw@192.0.2.10"}, "invalid_ip"),
    ({"ip": "192.0.2.10:99999"}, "invalid_port"),     # B6: the code /api/cameras/test gives it
    ({"port": 0}, "invalid_port"),
    ({"stream": "best"}, "invalid_stream"),
    ({"user": "admin\r\nX-Injected: 1"}, "invalid_credentials"),
    ({"password": "pw\nX: 1"}, "invalid_credentials"),
    ({"zone": "nowhere"}, "unknown_zone"),
    ({"brand": "acme"}, "unknown_brand"),
    ({"brand": "hanwha", "channel": 2}, "single_channel"),      # B6: the code /api/cameras/test gives it too
    ({"channel": 0}, "invalid_channel"),
    ({"name": "  "}, "invalid_camera"),
])
def test_bad_fields_are_a_422_with_a_code(served, change, code):
    app, client = served
    res = client.post("/api/cameras", json={**HIK, **change})
    assert res.status_code == 422, res.text
    assert res.json()["detail"]["code"] == code and SECRET not in res.text
    assert len(client.get("/api/cameras").json()) == 1          # nothing saved


@pytest.mark.parametrize("source", ["file:///C:/Windows/win.ini", "@work/videos/streams/cam01.mp4",
                                    "concat:a|b", "C:/Windows/win.ini", "rtsp://", "0"])
def test_custom_source_must_be_a_network_stream(served, source):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": source})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_url"


def test_custom_url_with_two_passwords_is_refused(served):
    app, client = served
    src = "rtsp://192.0.2.13:554/user=admin&password=a&pwd=b&channel=1"
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": src})
    assert res.status_code == 422 and "b&channel" not in res.text


def test_custom_url_credentials_move_out_of_the_url(served, env):
    app, client = served
    src = "http://192.0.2.14/videostream.cgi?loginuse=admin&loginpas=Lp%40ss1&resolution=32"
    res = client.post("/api/cameras", json={"name": "CGI", "zone": "gate", "brand": "custom", "source": src})
    assert res.status_code == 201, res.text
    cam = res.json()
    assert cam["source"] == "http://192.0.2.14/videostream.cgi?loginuse={user}&loginpas={password}&resolution=32"
    assert cam["user"] == "admin" and cam["has_password"]
    assert current(app).pipe.states["cam02"].source.source == src     # filled in again, same encoding
    assert "Lp" not in local_file(env).read_text(encoding="utf-8")


def test_custom_url_and_credential_fields_together_are_refused(served):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "user": "admin",
                                            "source": "rtsp://admin:pw@192.0.2.15/live"})
    assert res.status_code == 422


def test_custom_url_gets_the_credential_fields(served, env):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "user": "op",
                                            "password": SECRET, "source": "rtsps://192.0.2.16:322/live"})
    assert res.status_code == 201
    assert current(app).pipe.states["cam02"].source.source == "rtsps://op:Zq7%40se%2Fcret%3Apw@192.0.2.16:322/live"


# ---------------------------------------------------------------------------------- PATCH and secrets
def test_patch_keeps_the_password_and_a_new_address_drops_it(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    res = client.patch("/api/cameras/cam02", json={"name": "Dock North", "channel": 3})
    assert res.status_code == 200 and res.json()["has_password"] is True
    assert "admin:Zq7%40" in current(app).pipe.states["cam02"].source.source
    res = client.patch("/api/cameras/cam02", json={"ip": "192.0.2.99"})
    assert res.json()["has_password"] is False                       # the old password never goes to a new host
    assert "Zq7" not in current(app).pipe.states["cam02"].source.source
    res = client.patch("/api/cameras/cam02", json={"password": "new"})
    assert res.json()["has_password"] is True
    res = client.patch("/api/cameras/cam02", json={"password": ""})  # an empty string clears it
    assert res.json()["has_password"] is False


def test_patch_cannot_change_the_id_and_404s_an_unknown_camera(served):
    app, client = served
    assert client.patch("/api/cameras/cam01", json={"id": "cam09"}).status_code == 422
    assert client.patch("/api/cameras/cam77", json={"name": "x"}).status_code == 404


def test_patch_renames_a_config_file_camera_without_retyping_its_source(served):
    app, client = served
    res = client.patch("/api/cameras/cam01", json={"name": "Main Gate"})
    assert res.status_code == 200 and res.json()["source"] == "rtsp://192.0.2.1:554/live"


def test_a_demo_video_camera_can_be_renamed_but_not_given_a_password(env):
    video = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "@work/videos/streams/cam01.mp4"}]
    app, client = make_app(write_config(env, cameras=video))
    try:
        res = client.patch("/api/cameras/cam01", json={"name": "Gate video", "zone": "yard"})
        assert res.status_code == 200, res.text
        assert res.json()["source"] == "@work/videos/streams/cam01.mp4"
        assert current(app).pipe.states["cam01"].source.source.endswith("cam01.mp4")
        assert client.patch("/api/cameras/cam01", json={"password": "x"}).status_code == 422
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_custom_url_can_be_retyped_with_new_credentials(served):
    app, client = served
    client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "user": "admin",
                                      "password": "old", "source": "rtsp://192.0.2.17/live"})
    res = client.patch("/api/cameras/cam02", json={"source": "rtsp://op:Np%40ss@192.0.2.18/live"})
    assert res.status_code == 200, res.text
    assert res.json()["user"] == "op" and res.json()["has_password"]
    assert current(app).pipe.states["cam02"].source.source == "rtsp://op:Np%40ss@192.0.2.18/live"
    res = client.patch("/api/cameras/cam02", json={"source": "rtsp://192.0.2.19/live"})
    assert res.json()["has_password"] is False and res.json()["user"] == ""     # a new host, no credentials
    assert current(app).pipe.states["cam02"].source.source == "rtsp://192.0.2.19/live"


def test_a_password_that_cannot_be_decrypted_here_needs_password(served, env, monkeypatch):
    app, client = served
    client.post("/api/cameras", json=HIK)
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS")          # as if local.yaml came from another PC
    cfg = load_config(write_config(env))
    cam = next(c for c in cfg["cameras"] if c["id"] == "cam02")
    assert cam["source"] is None and cam["needs_password"] is True
    app2, client2 = make_app(write_config(env))
    try:
        assert "cam02" not in current(app2).pipe.states                    # not started
        assert client2.get("/api/state").json()["cameras"]["cam02"]["reason"] == "needs_password"
        listed = {c["id"]: c for c in client2.get("/api/cameras").json()}
        assert listed["cam02"]["needs_password"] is True
        assert client2.post("/api/cameras/cam02/test").status_code == 409
    finally:
        cameras.stop_current(app2, wait_s=1)


# ---------------------------------------------------------------------------------- modes
def test_config_without_local_file_answers_settings_off(env):
    app, client = make_app(write_config(env, local_file=None))
    try:
        res = client.post("/api/cameras", json=HIK)
        assert res.status_code == 409 and res.json()["detail"]["code"] == "settings_off"
        assert client.get("/api/config").json()["saves_settings"] is False
        assert client.get("/api/cameras").json()[0]["id"] == "cam01"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_site_mode_writes_answer_409(env, monkeypatch):
    path = write_config(env, site={"calibration": "x"})
    cfg = load_config(path)
    app = create_app(type("P", (), {"cfg": cfg, "stop": lambda self: None})())
    client = owner_client(app)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "site_mode"
    assert client.delete("/api/cameras/cam01").json()["detail"]["code"] == "site_mode"
    assert client.get("/api/cameras").json()[0]["id"] == "cam01"


def test_site_mode_never_takes_cameras_from_local_yaml(env):
    path = write_config(env, site={"calibration": "x"})
    lf = local_file(env)
    lf.parent.mkdir(parents=True)
    lf.write_text("cameras: []\ncamera_next: 9\nsite_name: Renamed\n", encoding="utf-8")
    cfg = load_config(path)
    assert [c["id"] for c in cfg["cameras"]] == ["cam01"] and "camera_next" not in cfg
    assert cfg["site_name"] == "Renamed"


# ---------------------------------------------------------------------------------- rebuild
def test_a_change_that_does_not_build_is_not_saved(served, env, monkeypatch):
    app, client = served
    real = pipeline.Pipeline.__init__

    def init(self, cfg):
        if any(c["name"] == "boom" for c in cfg["cameras"]):
            raise RuntimeError("cannot build this one")
        real(self, cfg)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    before = read_local(current(app).cfg)
    res = client.post("/api/cameras", json={**HIK, "name": "boom"})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "not_applied"
    assert "cannot build this one" in res.json()["detail"]["message"]
    assert read_local(current(app).cfg) == before
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01"]
    s = client.get("/api/state").json()
    assert s["config_state"] == {"code": "ok", "error": None} and "cam01" in s["cameras"]
    assert not current(app).pipe._stop.is_set()                 # rebuilt from the previous settings, running


def test_settings_that_never_build_fall_back_to_the_base_config(served, env, monkeypatch):
    app, client = served
    client.post("/api/cameras", json=HIK)
    real = pipeline.Pipeline.__init__

    def init(self, cfg):
        if any(c["name"] == "Dock" for c in cfg["cameras"]):
            raise RuntimeError("the saved camera list no longer builds")
        real(self, cfg)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    res = client.patch("/api/cameras/cam01", json={"name": "Gate 2"})
    assert res.status_code == 422
    s = client.get("/api/state").json()
    assert s["config_state"]["code"] == "error" and "base configuration" in s["config_state"]["error"]
    assert list(current(app).pipe.states) == ["cam01"]           # the base list
    # the camera that broke the build is still listed, so the owner can fix or delete it
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01", "cam02"]
    monkeypatch.setattr(pipeline.Pipeline, "__init__", real)
    assert client.delete("/api/cameras/cam02").status_code == 200
    assert client.get("/api/state").json()["config_state"] == {"code": "ok", "error": None}


def test_the_old_pipeline_is_stopped_and_an_unchanged_camera_keeps_its_reader(served):
    app, client = served
    old = current(app).pipe
    old.start()
    reader = old.states["cam01"].source
    client.post("/api/cameras", json=HIK)
    new = current(app).pipe
    assert new is not old
    assert old._stop.is_set() and not old._thread.is_alive() and old.detector.closed == 1
    assert new._thread.is_alive()
    # cam01 did not change: the same reader goes on, now reporting to the new pipeline
    assert new.states["cam01"].source is reader and reader.started and not reader.stopped
    assert reader.on_status_change == new._on_source_status_change


def test_config_id_follows_names_not_passwords(served):
    app, client = served
    first = current(app).config_id
    client.post("/api/cameras", json=HIK)
    second = current(app).config_id
    client.patch("/api/cameras/cam02", json={"password": "other"})
    assert first != second and current(app).config_id == second
    client.patch("/api/cameras/cam02", json={"name": "Renamed"})
    assert current(app).config_id != second
    assert client.get("/api/state").json()["config_id"] == current(app).config_id


def test_a_rebuild_resets_the_speech_model_when_its_words_change(served):
    app, client = served
    app.state.asr = "loaded"
    client.patch("/api/cameras/cam01", json={"password": "x"})      # same words
    assert app.state.asr == "loaded"
    client.post("/api/cameras", json=HIK)                            # camera names are in the English words
    assert app.state.asr is None


def _blocking_build(monkeypatch):
    """The next Pipeline build waits until release is set; started is set when it begins."""
    started, release = threading.Event(), threading.Event()
    real = pipeline.Pipeline.__init__
    built = []

    def init(self, cfg):
        if not started.is_set():
            started.set()
            assert release.wait(10)
        real(self, cfg)
        built.append(self)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    return started, release, built


def test_writes_during_a_rebuild_answer_503(served, monkeypatch):
    app, client = served
    started, release, _ = _blocking_build(monkeypatch)
    t = threading.Thread(target=lambda: client.post("/api/cameras", json=HIK))
    t.start()
    try:
        assert started.wait(5)
        res = client.post("/api/rules", json={"rule": {}})
        assert res.status_code == 503 and res.headers["Retry-After"] == "2"
        assert res.json()["detail"]["code"] == "rebuilding"
        assert client.get("/api/state").json()["config_state"]["code"] == "loading"
        assert client.post("/api/rules/parse", json={"text": ""}).status_code == 400   # no hold: still served
        assert client.get("/api/cameras").status_code == 200                           # reads too
    finally:
        release.set()
        t.join(10)
    assert client.get("/api/state").json()["config_state"]["code"] == "ok"
    assert client.post("/api/rules", json={"rule": {}}).status_code == 422             # gate open again


def test_shutdown_during_a_rebuild_leaves_no_pipeline_running(served, monkeypatch):
    app, client = served
    first = current(app).pipe
    first.start()
    started, release, built = _blocking_build(monkeypatch)
    answers = []
    t = threading.Thread(target=lambda: answers.append(client.post("/api/cameras", json=HIK)))
    t.start()
    assert started.wait(5)
    stopper = threading.Thread(target=cameras.stop_current, args=(app, 10))
    stopper.start()
    time.sleep(0.2)
    assert app.state.stopping and stopper.is_alive()        # waits for the rebuild lock
    release.set()
    t.join(10)
    stopper.join(10)
    assert answers[0].status_code == 503
    assert len(built) == 1 and built[0]._stop.is_set() and not built[0]._thread.is_alive()
    assert first._stop.is_set() and not first._thread.is_alive()
    assert current(app).pipe is first                        # the new one was never installed
    assert cameras.rebuild(app, lambda d: None) is not None  # and no rebuild starts any more
    assert "cameras" not in read_local(first.cfg)            # answered 503: nothing may stay saved
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01"]


def test_a_rebuild_called_under_a_shared_hold_fails_fast(served):
    app, client = served

    @app.post("/api/forgot-to-register")
    def bad():
        return cameras.rebuild(app, lambda d: None)

    with pytest.raises(RuntimeError, match="REBUILDING_WRITES"):
        client.post("/api/forgot-to-register")


def test_the_gate_waits_for_running_writes():
    gate = cameras.WriteGate()
    assert gate.try_shared()
    assert gate.acquire_exclusive(0.05) is False        # a write is still running
    assert gate.try_shared()                            # and a refused rebuild does not block writes
    gate.release_shared()
    got = []
    t = threading.Thread(target=lambda: got.append(gate.acquire_exclusive(5)))
    t.start()
    time.sleep(0.05)
    assert gate.try_shared() is False                   # a waiting rebuild keeps new writes out
    gate.release_shared()
    t.join(5)
    assert got == [True]
    gate.release_exclusive()
    assert gate.try_shared()


def test_rebuilding_writes_take_no_shared_hold():
    hold = cameras.takes_shared_hold
    assert not hold("POST", "/api/cameras") and not hold("PATCH", "/api/cameras/cam01")
    assert not hold("DELETE", "/api/cameras/cam01") and not hold("POST", "/api/cameras/cam01/test")
    assert not hold("POST", "/api/cameras/test") and not hold("POST", "/api/cameras/nvr-channels")
    assert not hold("GET", "/api/cameras")
    assert hold("POST", "/api/rules") and hold("DELETE", "/api/rules/r1") and hold("POST", "/api/auth/setup")


# ---------------------------------------------------------------------------------- streams
def test_tile_lookup_follows_the_rebuild_and_ends_on_delete(served):
    app, client = served
    client.post("/api/cameras", json=HIK)
    st = current(app).pipe.states["cam02"]
    st.jpeg, st.jpeg_seq = b"one", 1
    assert server.camera_frame(app, "cam02")[1] == b"one"
    client.patch("/api/cameras/cam02", json={"password": "changed"})   # a new pipeline, same camera
    st2 = current(app).pipe.states["cam02"]
    assert st2 is not st
    st2.jpeg, st2.jpeg_seq = b"two", 1
    key, data = server.camera_frame(app, "cam02")
    assert data == b"two" and key != (id(st), 1)
    client.delete("/api/cameras/cam02")
    assert server.camera_frame(app, "cam02") is None
    assert client.get("/stream/cam02").status_code == 404


def test_the_mjpeg_generator_ends_when_the_camera_is_gone():
    import asyncio
    frames = iter([(1, b"a"), (1, b"a"), (2, b"b"), None])
    resp = server.mjpeg(lambda: next(frames))

    async def drain():
        return [part async for part in resp.body_iterator]

    parts = asyncio.run(drain())
    assert len(parts) == 2 and parts[0].endswith(b"a\r\n") and parts[1].endswith(b"b\r\n")


# ---------------------------------------------------------------------------------- review round 1
def test_ip_with_a_port_is_split_like_the_test_endpoint_does(served):
    app, client = served
    res = client.post("/api/cameras", json={**HIK, "ip": "192.0.2.10:8554"})
    assert res.status_code == 201 and (res.json()["ip"], res.json()["port"]) == ("192.0.2.10", 8554)


def test_serve_keeps_the_backend_override_across_a_rebuild(env, monkeypatch):
    """python -m sayguard serve --backend hailo: a rebuild after a camera change must build the same backend,
    not the one written in the config file."""
    from sayguard import __main__ as main_mod
    from tests import fake_uvicorn
    built, apps = [], []
    monkeypatch.setattr(pipeline, "make_detector",
                        lambda cfg: built.append(cfg["detector"]["backend"]) or FakeDetector())
    # CI installs no uvicorn; serve builds uvicorn.Server(uvicorn.Config(app, ...)) and calls run()
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn.make(lambda app, server: apps.append(app)))
    monkeypatch.setattr(sys, "argv", ["sayguard", "serve", "--config", str(write_config(env)), "--backend", "hailo"])
    main_mod.main()
    app = apps[0]
    try:
        client = owner_client(app)
        assert client.post("/api/cameras", json=HIK).status_code == 201
        assert built == ["hailo", "hailo"] and current(app).cfg["detector"]["backend"] == "hailo"
    finally:
        cameras.stop_current(app, wait_s=1)


@pytest.mark.parametrize("source", [
    "rtsp://192.0.2.20:554/user=admin_password=S3cretPw99_channel=1_stream=0.sdp?real_stream",   # XMEye underscores
    "rtsp://192.0.2.20:554/live;user=admin;password=S3cretPw99",
    "rtsp://192.0.2.20:554/user=admin/password=S3cretPw99/ch1",
])
def test_credentials_that_run_into_each_other_are_refused(served, env, source):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": source})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_url"
    assert "S3cretPw99" not in res.text and len(client.get("/api/cameras").json()) == 1


@pytest.mark.parametrize("name, kind", [
    ("u", "user"), ("user_name", "user"), ("account", "user"),               # added for #19 (PR #5 review)
    ("p", "secret"), ("userpwd", "secret"), ("user_pwd", "secret"), ("passcode", "secret"),
    ("loginpassword", "secret"), ("pswd", "secret"), ("passwd1", "secret"), ("userpass", "secret"),
    ("pass_word", "secret"), ("api_token", "secret"),                         # any name with pass/pwd/psw/token...
])
def test_every_credential_name_is_taken_out_and_masked(served, env, name, kind):
    app, client = served
    src = f"http://192.0.2.21/snap.cgi?res=1&{name}=S3cretPw99&chn=1"
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": src})
    assert res.status_code == 201, res.text
    ph = "{user}" if kind == "user" else "{password}"
    assert res.json()["source"] == f"http://192.0.2.21/snap.cgi?res=1&{name}={ph}&chn=1"
    assert (res.json()["user"] == "S3cretPw99") == (kind == "user")
    saved = yaml.safe_load(local_file(env).read_text(encoding="utf-8"))["cameras"][-1]
    if kind == "secret":                      # a user name is stored as `user`, in plain text by design
        assert "S3cretPw99" not in res.text
        assert "S3cretPw99" not in cameras.redact(src)
        assert "S3cretPw99" not in local_file(env).read_text(encoding="utf-8")
        assert dpapi.unprotect(saved["password_enc"]) == "S3cretPw99"
    else:
        assert saved["user"] == "S3cretPw99" and "password_enc" not in saved
    assert current(app).pipe.states["cam02"].source.source == src


@pytest.mark.parametrize("source", [
    "rtsp://192.0.2.22/live?foo={password}",          # would be logged in clear
    "rtsp://192.0.2.22/{password}/live",
    "rtsp://{password}.example.com/live",             # would become the host name (a DNS lookup)
    "rtsp://{user}@{password}/live",
])
def test_placeholders_only_where_credentials_go(served, caplog, source):
    app, client = served
    caplog.set_level(logging.DEBUG)
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "user": "admin",
                                            "password": "S3cretPw99", "source": source})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_url"
    assert not any("S3cretPw99" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("source", [
    "rtsp://admin:p?pw=S3cretPw99@192.0.2.23/stream",     # the parameter would swallow the host
    "rtsp://192.0.2.23/live?name=a@b",                     # the last '@' would make "b" the host
    "rtsp://admin:pa/ss@192.0.2.23/stream",                # a raw '/' in the password
    "rtsp://admin:p#ss@192.0.2.23/stream",
])
def test_an_at_sign_outside_the_address_is_refused(served, source):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": source})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_url"
    assert "S3cretPw99" not in res.text


def test_a_raw_at_sign_in_the_password_still_works(served):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                            "source": "rtsp://admin:p@ss@192.0.2.24:554/live"})
    assert res.status_code == 201
    assert res.json()["source"] == "rtsp://{user}:{password}@192.0.2.24:554/live"
    assert current(app).pipe.states["cam02"].source.source == "rtsp://admin:p%40ss@192.0.2.24:554/live"


def test_a_config_file_camera_with_credentials_in_its_url(env):
    """A base-config camera with user:pass@ in its URL: GET masks it, and the first saved change moves the
    credentials out of the URL before the list is written to local.yaml.  The camera keeps working."""
    inline = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "rtsp://admin:Inl1nePw@192.0.2.40/live"}]
    app, client = make_app(write_config(env, cameras=inline))
    try:
        listed = client.get("/api/cameras").json()
        assert listed[0]["source"] == "rtsp://***@192.0.2.40/live" and "Inl1nePw" not in json.dumps(listed)
        assert client.post("/api/cameras", json=HIK).status_code == 201
        text = local_file(env).read_text(encoding="utf-8")
        assert "Inl1nePw" not in text and "rtsp://{user}:{password}@192.0.2.40/live" in text
        assert current(app).pipe.states["cam01"].source.source == "rtsp://admin:Inl1nePw@192.0.2.40/live"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_restore_that_fails_still_leaves_a_running_pipeline(served, env, monkeypatch):
    app, client = served
    real = pipeline.Pipeline.__init__

    def init(self, cfg):
        if any(c["name"] == "boom" for c in cfg["cameras"]):
            raise RuntimeError("cannot build this one")
        real(self, cfg)

    calls = []
    real_write = config._write_bytes_durably

    def write(path, data):        # calls 1-2 save; call 3, putting the old file back, fails (held open)
        calls.append(path)
        if len(calls) > 2:
            raise PermissionError(13, "held open by a scanner")
        real_write(path, data)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    monkeypatch.setattr(config, "_write_bytes_durably", write)
    client.post("/api/cameras", json=HIK)          # local.yaml exists now (call 1)
    res = client.post("/api/cameras", json={**HIK, "name": "boom"})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "not_applied"
    s = client.get("/api/state").json()
    assert s["config_state"]["code"] == "error" and "could not be taken back out" in s["config_state"]["error"]
    assert "could not be taken back out" in res.json()["detail"]["message"]
    pipe = current(app).pipe
    assert not pipe._stop.is_set() and pipe._thread.is_alive()       # the base config is running
    assert list(pipe.states) == ["cam01"]


def test_a_new_pipeline_that_cannot_start_is_stopped_and_the_change_undone(served, monkeypatch):
    app, client = served
    old = current(app).pipe
    real_start, started = pipeline.Pipeline.start, []

    def start_fails_once(self):
        started.append(self)
        if len(started) == 1:
            raise RuntimeError("no threads left")
        real_start(self)

    monkeypatch.setattr(pipeline.Pipeline, "start", start_fails_once)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 422 and "no threads left" in res.json()["detail"]["message"]
    assert started[0]._stop.is_set()                                # stopped, not left behind
    assert "cameras" not in read_local(old.cfg)                      # answered "not applied": not saved
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01"]
    now = current(app).pipe
    assert now is started[1] and now._thread.is_alive() and list(now.states) == ["cam01"]


def test_when_nothing_builds_the_answer_is_503(served, monkeypatch):
    app, client = served

    def bad_start(self):
        raise RuntimeError("no threads left")

    monkeypatch.setattr(pipeline.Pipeline, "start", bad_start)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "rebuild_failed"
    assert "does not build" in client.get("/api/state").json()["config_state"]["error"]


def _missing_weights() -> FileNotFoundError:
    return FileNotFoundError(2, "No such file or directory", r"C:\Users\Jane Doe\models\best.pt")


def _no_folders(text: str) -> bool:
    return "best.pt" in text and not any(w in text for w in ("Jane", "Users", "models", "Contoso"))


@pytest.mark.parametrize("method, url, body", [("POST", "/api/cameras", HIK),
                                               ("PATCH", "/api/cameras/cam01", {"name": "Gate 2"}),
                                               ("DELETE", "/api/cameras/cam01", None)])
def test_a_build_error_names_the_file_but_not_the_folders_of_this_pc(served, monkeypatch, caplog, method, url,
                                                                     body):
    """The answer and config_state are read over the LAN (docs/INTERFACES.md, section 6): a missing weights
    file shows as best.pt, not with the user's folder; the log keeps the whole path (merge review of #66
    with B4)."""
    app, client = served

    def bad_start(self):
        raise _missing_weights()

    monkeypatch.setattr(pipeline.Pipeline, "start", bad_start)
    with caplog.at_level(logging.WARNING, logger="sayguard.cameras"):
        res = client.request(method, url, json=body)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "rebuild_failed"
    shown = [res.json()["detail"]["message"], client.get("/api/state").json()["config_state"]["error"]]
    assert all(_no_folders(text) for text in shown), shown
    assert _no_folders(current(app).config_error)                    # rebuild() keeps it scrubbed already
    assert "Jane Doe" in caplog.text and "models" in caplog.text     # the whole path, for the owner at this PC


def test_a_change_that_does_not_build_answers_without_the_folders_of_this_pc(served, monkeypatch, caplog):
    """The same for the 422 answer: the change fails, the settings from before it build again."""
    app, client = served
    real_start, started = pipeline.Pipeline.start, []

    def start_fails_once(self):
        started.append(self)
        if len(started) == 1:
            raise _missing_weights()
        real_start(self)

    monkeypatch.setattr(pipeline.Pipeline, "start", start_fails_once)
    with caplog.at_level(logging.WARNING, logger="sayguard.cameras"):
        res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "not_applied"
    assert _no_folders(res.json()["detail"]["message"]), res.json()
    assert "Jane Doe" in caplog.text and "models" in caplog.text


def _long_path() -> str:
    """A path to best.pt more than twice as long as one error in a reason may be (cameras.REASON_CHARS), so a
    cut before the scrub lands inside a folder name."""
    deep = "\\".join(f"Contoso Hospital shared folder {i}" for i in range(30))
    path = "C:\\Users\\Jane Doe\\" + deep + "\\models\\best.pt"
    assert len(path) > 2 * cameras.REASON_CHARS
    return path


def test_a_long_path_is_scrubbed_before_it_is_cut(served, monkeypatch, caplog):
    """An error longer than a reason shows is scrubbed first and cut after: a cut inside the path would leave
    part of a folder name where the file name was (codes.scrub_paths, rounds 3 and 4 of the merge review)."""
    app, client = served
    path = _long_path()

    def bad_start(self):
        raise FileNotFoundError(2, "No such file or directory", path)

    monkeypatch.setattr(pipeline.Pipeline, "start", bad_start)
    with caplog.at_level(logging.WARNING, logger="sayguard.cameras"):
        res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "rebuild_failed"
    shown = [res.json()["detail"]["message"], client.get("/api/state").json()["config_state"]["error"]]
    assert all(_no_folders(text) for text in shown), shown
    assert "shared folder 29" in caplog.text                         # the log is not cut


def test_the_words_after_a_long_error_are_not_cut_off(served, monkeypatch):
    """Each error is cut on its own, so what follows it still shows: here that the base configuration runs
    (round 4 of the merge review: one cut of the whole text dropped it)."""
    app, client = served
    real_start, started = pipeline.Pipeline.start, []

    def start_fails_twice(self):
        started.append(self)
        if len(started) <= 2:
            raise RuntimeError("CUDA out of memory. " + "y" * 2000)
        real_start(self)

    monkeypatch.setattr(pipeline.Pipeline, "start", start_fails_twice)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "not_applied"
    assert "CUDA out of memory" in res.json()["detail"]["message"]
    assert len(current(app).config_error) < 2 * cameras.REASON_CHARS     # each error cut on its own
    error = client.get("/api/state").json()["config_state"]["error"]
    assert error.startswith("saved settings do not build (RuntimeError: CUDA out of memory")
    assert error.endswith("); running on the base configuration"), error


@pytest.mark.parametrize("fails", [2, 3])
def test_each_failed_build_is_logged_whole_and_kept_without_folders(served, monkeypatch, caplog, fails):
    """The change, the settings from before it and (fails=3) the base configuration each fail with their own
    folder: every one is in the log whole, none in the answer, config_state or the stored config_error
    (round 5 of the merge review)."""
    app, client = served
    real_start, started = pipeline.Pipeline.start, []

    def start(self):
        started.append(self)
        n = len(started)
        if n <= fails:
            raise FileNotFoundError(2, "No such file or directory", f"C:\\Users\\Jane Doe\\try{n}_folder\\best.pt")
        real_start(self)

    monkeypatch.setattr(pipeline.Pipeline, "start", start)
    with caplog.at_level(logging.WARNING, logger="sayguard.cameras"):
        res = client.post("/api/cameras", json=HIK)
    assert res.status_code == (503 if fails == 3 else 422), res.json()
    shown = [res.json()["detail"]["message"], client.get("/api/state").json()["config_state"]["error"],
             current(app).config_error]
    for text in shown:
        assert "best.pt" in text and "_folder" not in text and "Jane" not in text, shown
    for n in range(1, fails + 1):
        assert f"try{n}_folder" in caplog.text, n


@pytest.mark.parametrize("fails", [2, 3])
def test_every_error_is_cut_on_its_own(served, monkeypatch, fails):
    """No answer or stored config_error grows with the error: each error shows at most REASON_CHARS."""
    app, client = served
    real_start, started = pipeline.Pipeline.start, []

    def start(self):
        started.append(self)
        if len(started) <= fails:
            raise RuntimeError("CUDA out of memory. " + "y" * 3000)
        real_start(self)

    monkeypatch.setattr(pipeline.Pipeline, "start", start)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == (503 if fails == 3 else 422)
    assert len(res.json()["detail"]["message"]) < 2 * cameras.REASON_CHARS
    assert len(current(app).config_error) < 2 * cameras.REASON_CHARS


def test_a_failed_undo_shows_after_a_long_error_without_folders(served, monkeypatch, caplog):
    """The change does not build (a long error) and putting the old settings back fails too, on a disk that
    is full: the answer still says the change could not be taken back out, without the folder of the
    temporary file; the log has that folder."""
    app, client = served
    real_init = pipeline.Pipeline.__init__

    def init(self, cfg):
        if any(c["name"] == "boom" for c in cfg["cameras"]):
            raise RuntimeError("CUDA out of memory. " + "y" * 3000)
        real_init(self, cfg)

    calls, real_write = [], config._write_bytes_durably

    def write(path, data):        # calls 1-2 save; call 3, putting the old file back, fails
        calls.append(path)
        if len(calls) > 2:
            raise OSError(28, "No space left on device", "C:\\Users\\Jane Doe\\undo_folder\\local.yaml.tmp")
        real_write(path, data)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    monkeypatch.setattr(config, "_write_bytes_durably", write)
    client.post("/api/cameras", json=HIK)          # local.yaml exists now (call 1)
    with caplog.at_level(logging.WARNING, logger="sayguard.cameras"):
        res = client.post("/api/cameras", json={**HIK, "name": "boom"})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "not_applied"
    message = res.json()["detail"]["message"]
    assert "could not be taken back out" in message and "local.yaml.tmp" in message, message
    assert "undo_folder" not in message and "Jane" not in message
    assert len(message) < 3 * cameras.REASON_CHARS
    error = client.get("/api/state").json()["config_state"]["error"]
    assert "could not be taken back out" in error and "undo_folder" not in error
    assert "undo_folder" in caplog.text


def test_rebuild_itself_returns_its_reason_without_folders(served, monkeypatch):
    """rebuild() is called by other writes too (docs/INTERFACES.md, section 3: B12's zones), not only through
    /api/cameras: what it returns can go straight into an answer."""
    app, client = served

    def bad_start(self):
        raise _missing_weights()

    monkeypatch.setattr(pipeline.Pipeline, "start", bad_start)
    reason = cameras.rebuild(app, lambda data: data.update({"site_name": "Another site"}))
    assert isinstance(reason, cameras.BuildBroken) and _no_folders(reason), reason


def test_a_second_change_waits_for_the_first_but_not_for_ever(served, monkeypatch):
    app, client = served
    monkeypatch.setattr(cameras, "GATE_WAIT_S", 0.2)
    assert app.state.rebuild_lock.acquire()          # a rebuild that hangs
    try:
        res = client.post("/api/cameras", json=HIK)
        assert res.status_code == 503 and res.headers["Retry-After"] == "2"
    finally:
        app.state.rebuild_lock.release()
    assert client.post("/api/cameras", json=HIK).status_code == 201


def test_a_local_yaml_damaged_while_running_shows_in_config_state(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    with open(local_file(env), "a", encoding="utf-8") as f:
        f.write("cameras: [unclosed\n")
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01"]     # the read set it aside
    s = client.get("/api/state").json()["config_state"]
    assert s["code"] == "error" and "set aside" in s["error"]
    client.post("/api/cameras", json=HIK)                                       # saved again: cleared
    assert client.get("/api/state").json()["config_state"] == {"code": "ok", "error": None}


@pytest.mark.parametrize("how", ["absent", "empty"])
def test_a_base_config_without_a_camera_list_starts(env, how):
    path = write_config(env, cameras=None)
    if how == "empty":                                   # `cameras:` with nothing after it is None in YAML
        path.write_text(path.read_text(encoding="utf-8") + "cameras:\n", encoding="utf-8")
    app, client = make_app(path)
    try:
        assert client.get("/api/cameras").json() == []
        assert client.get("/api/state").status_code == 200
        assert client.post("/api/cameras", json=HIK).json()["id"] == "cam01"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_the_base_file_gone_never_falls_back_to_the_loaded_urls(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    (env / "t.yaml").unlink()
    with pytest.raises(OSError):
        config.read_base(current(app).cfg)


def test_patch_with_password_null_keeps_it(served):
    app, client = served
    client.post("/api/cameras", json=HIK)
    res = client.patch("/api/cameras/cam02", json={"name": "Dock 2", "password": None})
    assert res.status_code == 200 and res.json()["has_password"] is True


# ---------------------------------------------------------------------------------- review round 2
def test_undo_puts_back_only_what_the_change_touched(served, monkeypatch):
    """Another package's setting saved while the camera change was being built (later: C6, B5 workers)
    survives the undo; only the camera keys go back."""
    app, client = served
    real = pipeline.Pipeline.__init__

    def init(self, cfg):
        if any(c["name"] == "boom" for c in cfg["cameras"]):
            config.update_local(cfg, lambda d: d.update(notify={"outputs": ["changed meanwhile"]}))
            raise RuntimeError("cannot build this one")
        real(self, cfg)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    client.post("/api/cameras", json=HIK)                                    # cam02 saved
    config.update_local(current(app).cfg, lambda d: d.update(notify={"outputs": []}))   # there before the change
    res = client.post("/api/cameras", json={**HIK, "name": "boom"})
    assert res.status_code == 422
    saved = read_local(current(app).cfg)
    assert [c["id"] for c in saved["cameras"]] == ["cam01", "cam02"] and saved["camera_next"] == 3
    assert saved["notify"] == {"outputs": ["changed meanwhile"]}             # not put back to its old value


def test_a_local_yaml_held_open_answers_503_and_changes_nothing(served, env, monkeypatch):
    app, client = served
    client.post("/api/cameras", json=HIK)
    real_read = config.Path.read_bytes

    def locked(self):
        if self.name == "local.yaml":
            raise PermissionError(13, "locked by another program")
        return real_read(self)

    monkeypatch.setattr(config, "REPLACE_RETRY_S", 0.1)
    monkeypatch.setattr(config.Path, "read_bytes", locked)
    for res in (client.get("/api/cameras"), client.post("/api/cameras", json=HIK),
                client.delete("/api/cameras/cam02")):
        assert res.status_code == 503 and res.json()["detail"]["code"] == "settings_busy"
        assert res.headers["Retry-After"] == "2"
    monkeypatch.setattr(config.Path, "read_bytes", real_read)
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01", "cam02"]
    assert list(current(app).pipe.states) == ["cam01", "cam02"]             # nothing was stopped
    with pytest.raises(config.SettingsBusy):                                # never taken for "no settings"
        monkeypatch.setattr(config.Path, "read_bytes", locked)
        load_config(write_config(env))


@pytest.mark.parametrize("source", [
    "rtsp://192.0.2.30;password=S3cretPw99/live",          # the "host" would carry the password
    "rtsp://192.0.2.30 password S3cretPw99/live",
    "rtsp://192.0.2.31:554/user=admin&password=S3cretPw99/ch1",    # '/ch1' would become part of the password
    "rtsp://192.0.2.31:554/live?password=S3cretPw99#frag",
])
def test_custom_urls_that_would_keep_or_mangle_a_password_are_refused(served, env, source):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": source})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_url"
    assert "S3cretPw99" not in res.text
    assert not local_file(env).exists() or "S3cretPw99" not in local_file(env).read_text(encoding="utf-8")


def test_a_parameter_named_like_auth_is_not_taken_for_a_password(served):
    app, client = served
    src = "rtsp://192.0.2.33/live?authmode=digest&user=admin&password=S3cretPw99"
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": src})
    assert res.status_code == 201, res.text
    assert res.json()["source"] == "rtsp://192.0.2.33/live?authmode=digest&user={user}&password={password}"


def test_the_old_pipeline_stops_before_the_new_one_is_built(served, monkeypatch):
    """On the UGen300 the old detector must let go of the chip before the new one opens it (one process,
    one VDevice): the old pipeline is stopped first, then the new detector is made."""
    app, client = served
    order = []
    real_stop = pipeline.Pipeline.stop
    monkeypatch.setattr(pipeline.Pipeline, "stop", lambda self: (order.append("stop old"), real_stop(self)))
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: (order.append("open new"), FakeDetector())[1])
    client.post("/api/cameras", json=HIK)
    assert order == ["stop old", "open new"]


def test_the_stream_endpoint_follows_a_rebuild_and_ends_on_delete(served):
    """Drives the real /stream/{cam_id} route's response, not only the lookup function."""
    import asyncio
    app, client = served
    client.post("/api/cameras", json=HIK)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/stream/{cam_id}")
    st = current(app).pipe.states["cam02"]
    st.jpeg, st.jpeg_seq = b"one", 1

    async def run():
        # B5: the endpoint also takes the request, to ask auth.access_check again while it streams; a request
        # that AuthGuard has not marked (as here) always may
        from types import SimpleNamespace
        resp = await route.endpoint("cam02", SimpleNamespace(scope={"state": {}}, app=app))
        it = resp.body_iterator

        def step():                     # a stream that never moves on fails here instead of hanging
            return asyncio.wait_for(it.__anext__(), 5)

        parts = [await step()]
        await asyncio.to_thread(client.patch, "/api/cameras/cam02", json={"password": "x"})   # new pipeline
        st2 = current(app).pipe.states["cam02"]
        st2.jpeg, st2.jpeg_seq = b"two", 1
        parts.append(await step())
        await asyncio.to_thread(client.delete, "/api/cameras/cam02")
        with pytest.raises(StopAsyncIteration):
            await step()
        return parts

    parts = asyncio.run(run())
    assert parts[0].endswith(b"one\r\n") and parts[1].endswith(b"two\r\n")


def test_testing_a_saved_camera_opens_only_stream_urls(env, monkeypatch):
    probed = []
    monkeypatch.setattr(cameras, "probe_camera_connection", lambda url, t=3.5, **kw: probed.append(url) or {"ok": True})
    bad = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "file:///C:/Windows/win.ini"}]
    app, client = make_app(write_config(env, cameras=bad))
    try:
        res = client.post("/api/cameras/cam01/test")
        assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_url" and probed == []
    finally:
        cameras.stop_current(app, wait_s=1)


@pytest.mark.parametrize("ip", ["192.0.2.10", " 192.0.2.10 ", "192.0.2.10:8554", "nvr-01.site.example",
                                "[2001:db8::10]:8554", "rtsp://192.0.2.10", "192.0.2.10/", "http://192.0.2.10:8554/",
                                "cam-", "-cam", "cam.", "admin:pw@192.0.2.10", "192.0.2.10/live", "192.0.2.10:99999"])
def test_an_address_the_test_accepts_is_one_a_save_accepts(served, monkeypatch, ip):
    """B6, review round 4: the dialog's test accepted 'rtsp://ip' and a trailing '/', which saving refused, so
    the owner saw a picture and then 'type only the IP' on Add.  Both read the field the same way now, and refuse
    with the same code."""
    app, client = served
    monkeypatch.setattr(cameras, "probe_camera_connection", lambda url, t=3.5, **kw: {"ok": True})
    tested = client.post("/api/cameras/test", json={"brand": "hikvision", "ip": ip, "user": "admin", "password": "pw"})
    saved = client.post("/api/cameras", json={**HIK, "ip": ip})
    assert (tested.status_code == 200) == (saved.status_code == 201), (tested.text, saved.text)
    if saved.status_code != 201:
        assert tested.json()["detail"]["code"] == saved.json()["detail"]["code"]


LIVE = "rtsp://192.0.2.10:554/live"


@pytest.mark.parametrize("fields,code", [
    # lead's first review of PR #83, item 1: each of these was accepted by one and refused by the other
    ({"brand": "hikvision", "ip": "192.0.2.10:8554", "port": 70000}, "invalid_port"),
    ({"brand": "hikvision", "ip": "192.0.2.10:8554", "port": -1}, "invalid_port"),
    ({"brand": "custom", "source": LIVE, "channel": 2}, "single_channel"),
    ({"brand": "custom", "source": LIVE, "stream": "best"}, "invalid_stream"),
    ({"brand": "custom", "source": LIVE, "port": 70000}, "invalid_port"),
    ({"brand": "hikvision", "ip": "192.0.2.10", "stream": ""}, "invalid_stream"),
    ({"brand": "custom", "source": "rtsp://admin:S3c\tr3t@192.0.2.10/live", "user": ""}, "invalid_credentials"),
    # and the rest of the order, for good measure
    ({"brand": "custom", "source": LIVE}, None),
    ({"brand": "hikvision", "ip": "192.0.2.10", "stream": "main", "channel": 3}, None),
    ({"brand": "custom", "source": "rtsp://admin:pw@192.0.2.10/live", "user": ""}, None),
    ({"brand": "custom", "source": "file:///C:/Windows/win.ini"}, "invalid_url"),
    ({"brand": "custom", "source": "rtsp://admin:pw@192.0.2.10/live", "user": "admin"}, "credentials_twice"),
    ({"brand": "dahua", "ip": "192.0.2.10", "channel": 0}, "invalid_channel"),
    ({"brand": "hanwha", "ip": "192.0.2.10", "channel": 2}, "single_channel"),
    ({"brand": "acme", "ip": "192.0.2.10"}, "unknown_brand"),
    ({"brand": "custom", "source": "rtsp://admin:pw@192.0.2.10:99/live", "port": 0}, "invalid_port"),
    # review round 8, item 2: ':0' in a custom URL was accepted, and the check before FFmpeg asked port 554 instead
    ({"brand": "custom", "source": "rtsp://192.0.2.10:0/live"}, "invalid_port"),
], ids=lambda v: str(v) if isinstance(v, str) or v is None else ",".join(f"{k}={v[k]}" for k in v if k != "brand"))
def test_the_test_and_the_save_answer_the_same_fields_the_same(served, monkeypatch, fields, code):
    """Lead's first review of PR #83, item 1: the test and the save check one set of fields with one function,
    in one order (cameras.camera_target), so what the dialog's test accepts the save accepts, and what either
    refuses both refuse with the same code."""
    app, client = served
    probed = []
    monkeypatch.setattr(cameras, "probe_camera_connection",
                        lambda url, t=3.5, **kw: probed.append(url) or {"ok": True})
    test_body = {"user": "admin", "password": "pw", **{k: v for k, v in fields.items() if k != "source"}}
    if "source" in fields:
        test_body.update(ip="", custom_url=fields["source"])
    save_body = {"name": "Dock", "zone": "yard", "user": "admin", "password": "pw", **fields}
    if fields.get("brand") == "custom" and "@" in fields["source"]:
        save_body.pop("password")          # credentials in the URL: none typed (else credentials_twice)
        test_body.pop("password")
    tested = client.post("/api/cameras/test", json=test_body)
    saved = client.post("/api/cameras", json=save_body)
    got = (None if tested.status_code == 200 else tested.json()["detail"]["code"],
           None if saved.status_code == 201 else saved.json()["detail"]["code"])
    assert got == (code, code), (tested.text, saved.text)
    if code is None:        # the test opened exactly what the saved camera opens
        cam = next(c for c in cameras.saved_cameras(current(app).cfg) if c["id"] == saved.json()["id"])
        assert probed == [cameras.source_for(cam)]


def test_a_camera_made_custom_leaves_its_brands_channel_behind(served):
    """Review round 6, item 1: a PATCH takes the stored fields for what it does not send; a Hikvision camera on
    channel 3 made custom carried channel 3 into the custom URL's check (single_channel), where main answered 200.
    A channel the PATCH itself sends is still checked."""
    app, client = served
    cid = client.post("/api/cameras", json={**HIK, "channel": 3, "port": 8554}).json()["id"]
    custom = {"brand": "custom", "source": "rtsp://192.0.2.10/live"}
    res = client.patch(f"/api/cameras/{cid}", json={**custom, "channel": 2})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "single_channel"
    res = client.patch(f"/api/cameras/{cid}", json=custom)
    assert res.status_code == 200, res.text
    stored = next(c for c in cameras.saved_cameras(current(app).cfg) if c["id"] == cid)
    assert stored["brand"] == "custom" and "channel" not in stored and "port" not in stored


def test_a_custom_camera_patched_with_only_a_channel_is_refused(served, env):
    """Lead's second review of PR #83, item 1: {"channel": 2} alone (no source, user or password) kept the stored
    source and returned before the custom URL's channel check: 200, the channel silently dropped.  Now 422
    single_channel, as with the source retyped, and local.yaml is left as it was."""
    app, client = served
    res = client.post("/api/cameras", json={"name": "Gate", "zone": "yard", "brand": "custom",
                                            "source": "rtsp://192.0.2.10/live"})
    assert res.status_code == 201, res.text
    cid = res.json()["id"]
    before = local_file(env).read_bytes()
    for body in ({"channel": 2}, {"channel": 2, "name": "Gate 2"}):
        res = client.patch(f"/api/cameras/{cid}", json=body)
        assert res.status_code == 422 and res.json()["detail"]["code"] == "single_channel", res.text
    assert local_file(env).read_bytes() == before
    res = client.patch(f"/api/cameras/{cid}", json={"channel": 1, "name": "Gate 2"})       # channel 1 is fine
    assert res.status_code == 200 and res.json()["name"] == "Gate 2", res.text


def test_a_custom_camera_with_a_stored_channel_can_still_be_renamed(served, env):
    """Review round 8, item 1: once the channel check came before keep_source, a custom camera whose local.yaml held
    a channel (or port) of its own (hand-edited, or left from a brand) could not even be renamed: the stored value
    was checked as if the PATCH had sent it.  Only what a PATCH sends is checked."""
    app, client = served
    cid = client.post("/api/cameras", json={"name": "Gate", "zone": "yard", "brand": "custom",
                                            "source": "rtsp://192.0.2.10/live"}).json()["id"]
    path = local_file(env)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    cam = next(c for c in data["cameras"] if c["id"] == cid)
    cam.update(channel=3, port=70000, stream="best")               # by hand: none of them means anything here
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    res = client.patch(f"/api/cameras/{cid}", json={"name": "Gate 2", "zone": "yard"})
    assert res.status_code == 200 and res.json()["name"] == "Gate 2", res.text
    res = client.patch(f"/api/cameras/{cid}", json={"channel": 3})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "single_channel"


def test_a_custom_url_is_checked_again_only_when_the_patch_sends_what_goes_into_it(served, env):
    """To-do 2 of 12:58 (PR #83): INTERFACES section 3 says a PATCH that sends no source, user or password keeps a
    custom camera's stored URL unchecked, and that one sending a password checks it (422 invalid_port for ':0')."""
    app, client = served
    cid = client.post("/api/cameras", json={"name": "Gate", "zone": "yard", "brand": "custom",
                                            "source": "rtsp://192.0.2.10/live"}).json()["id"]
    path = local_file(env)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    next(c for c in data["cameras"] if c["id"] == cid)["source"] = "rtsp://192.0.2.10:0/live"     # by hand
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    res = client.patch(f"/api/cameras/{cid}", json={"name": "Gate 2"})
    assert res.status_code == 200 and res.json()["source"] == "rtsp://192.0.2.10:0/live", res.text
    # what counts as not sent: a null password or source, and the source sent back as GET shows it
    for patch in ({"name": "Gate 2", "password": None}, {"zone": "yard", "source": None},
                  {"name": "Gate 2", "source": "rtsp://192.0.2.10:0/live"}):
        res = client.patch(f"/api/cameras/{cid}", json=patch)
        assert res.status_code == 200, (patch, res.text)
    before = path.read_bytes()
    for patch in ({"password": "pw"}, {"user": "op"}, {"name": "Gate 3", "password": "pw"}):
        res = client.patch(f"/api/cameras/{cid}", json=patch)
        assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_port", (patch, res.text)
    assert path.read_bytes() == before


def test_testing_a_saved_camera_that_makes_no_url_answers_its_code(served, env):
    """Review round 6, item 6: /api/cameras/{id}/test answered invalid_camera with the URL builder's Chinese text;
    it answers the field's code and English message, as the other camera endpoints do."""
    app, client = served
    assert client.post("/api/cameras", json=HIK).status_code == 201
    path = local_file(env)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["cameras"][1].update(brand="hanwha", channel=2)          # by hand: Hanwha addresses channel 1 only
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    res = client.post("/api/cameras/cam02/test")
    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert detail["code"] == "single_channel" and detail["message"].isascii()


def test_a_line_break_hidden_in_a_custom_urls_user_info_is_refused(served):
    """Review round 4: %0D%0A in a typed URL's user name decoded to a line break that went into a header."""
    app, client = served
    url = "rtsp://ad%0D%0AX-Injected:%201:pw@192.0.2.1/live"
    res = client.post("/api/cameras/test", json={"brand": "custom", "ip": "", "custom_url": url})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_credentials"
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": url})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "invalid_credentials"


def test_a_camera_stored_with_a_control_character_can_still_be_renamed(served, env):
    """Only what a request types is checked: a user name saved before B6 (or by hand) does not block a rename."""
    app, client = served
    assert client.post("/api/cameras", json=HIK).status_code == 201
    path = local_file(env)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["cameras"][1]["user"] = "ad\nmin"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    res = client.patch("/api/cameras/cam02", json={"name": "Dock 2"})
    assert res.status_code == 200, res.text
    assert client.patch("/api/cameras/cam02", json={"user": "ad\nmin"}).json()["detail"]["code"] == "invalid_credentials"


def test_testing_a_saved_camera_waits_for_no_other_probe_and_blurs(served, monkeypatch):
    """B6 (#33): the saved camera's test shares the one probe lock with /api/cameras/test and the NVR scan
    (409 probe_busy while it is taken), and its thumbnail is pixelated while the pipeline blurs faces."""
    app, client = served
    calls = []
    monkeypatch.setattr(cameras, "probe_camera_connection",
                        lambda url, t=3.5, **kw: calls.append((url, kw, cameras._probe_lock.locked())) or {"ok": True})
    assert current(app).pipe.blur is True                      # BASE: privacy.blur_faces true
    assert cameras._probe_lock.acquire(blocking=False)
    try:
        res = client.post("/api/cameras/cam01/test")
        assert res.status_code == 409 and res.json()["detail"]["code"] == "probe_busy" and calls == []
    finally:
        cameras._probe_lock.release()
    assert client.post("/api/cameras/cam01/test").status_code == 200
    assert calls == [("rtsp://192.0.2.1:554/live", {"blur": True}, True)] and not cameras._probe_lock.locked()


def test_a_saved_camera_that_makes_no_url_shows_why(env):
    """A hand-edited local.yaml with a camera its template cannot address (Hanwha, channel 2): serve still
    starts (as __main__ builds it), the camera is not started, and /api/state says cannot_open."""
    path = write_config(env)
    lf = local_file(env)
    lf.parent.mkdir(parents=True)
    lf.write_text("cameras:\n- {id: cam01, name: Gate, zone: gate, brand: hanwha, ip: 192.0.2.50, channel: 2}\n",
                  encoding="utf-8")
    cfg = load_config(path)
    app = create_app(pipeline.make_pipeline(cfg))
    try:
        client = owner_client(app)
        assert current(app).pipe.states == {}
        assert client.get("/api/state").json()["cameras"]["cam01"]["reason"] == "cannot_open"
    finally:
        cameras.stop_current(app, wait_s=1)


# ---------------------------------------------------------------------------------- review round 3
@pytest.mark.parametrize("first, patch, opened", [
    # a password added later to a camera saved with a user name only
    ({"source": "rtsp://admin@192.0.2.60/live"}, {"password": "Pw0rdX"}, "rtsp://admin:Pw0rdX@192.0.2.60/live"),
    # a user name added later to a template that only had the password
    ({"source": "rtsp://192.0.2.61/live?password={password}", "password": "Pw0rdX"}, {"user": "op"},
     "rtsp://op@192.0.2.61/live?password=Pw0rdX"),
])
def test_a_kept_credential_always_has_a_place_in_the_url(served, first, patch, opened):
    app, client = served
    assert client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", **first}).status_code == 201
    res = client.patch("/api/cameras/cam02", json=patch)
    assert res.status_code == 200, res.text
    assert current(app).pipe.states["cam02"].source.source == opened


def test_typed_fields_get_a_place_next_to_a_template_parameter(served):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "user": "op",
                                            "password": "Pw0rdX", "source": "rtsp://192.0.2.62/live?user={user}"})
    assert res.status_code == 201
    assert current(app).pipe.states["cam02"].source.source == "rtsp://:Pw0rdX@192.0.2.62/live?user=op"


def test_source_is_only_for_custom_cameras(served):
    app, client = served
    client.post("/api/cameras", json=HIK)
    res = client.patch("/api/cameras/cam02", json={"source": "ignored", "name": "x"})
    assert res.status_code == 422
    cam = client.get("/api/cameras").json()[1]
    assert cam["user"] == "admin" and cam["name"] == "Dock"                  # nothing changed
    assert client.post("/api/cameras", json={**HIK, "source": "rtsp://192.0.2.9/x"}).status_code == 422
    res = client.patch("/api/cameras/cam02", json={"source": None, "name": "Dock 2"})   # null: not given
    assert res.status_code == 200 and res.json()["user"] == "admin" and res.json()["has_password"]


def test_a_saved_camera_without_a_url_does_not_block_other_changes(env):
    path = write_config(env)
    lf = local_file(env)
    lf.parent.mkdir(parents=True)
    lf.write_text("cameras:\n- {id: cam05, name: Gate, zone: gate, brand: hikvision, ip: 192.0.2.50}\n"
                  "- {id: cam06, name: Back, zone: gate, brand: hanwha, ip: 192.0.2.51, channel: 2}\n",
                  encoding="utf-8")
    app = create_app(pipeline.make_pipeline(load_config(path)))       # as serve builds it today
    try:
        client = owner_client(app)
        assert list(current(app).pipe.states) == ["cam05"]
        res = client.post("/api/cameras", json=HIK)
        assert res.status_code == 201, res.text
        assert list(current(app).pipe.states) == ["cam05", "cam07"]        # applied, not the base list
        s = client.get("/api/state").json()
        assert s["config_state"] == {"code": "ok", "error": None} and s["cameras"]["cam06"]["reason"] == "cannot_open"
    finally:
        cameras.stop_current(app, wait_s=1)


def test_duplicate_or_nameless_cameras_never_build():
    with pytest.raises(ValueError, match="used twice"):
        cameras.check_camera_list({"cameras": [{"id": "cam01", "name": "a", "zone": "z"},
                                                {"id": "cam01", "name": "b", "zone": "z"}]})
    with pytest.raises(ValueError, match="no name"):
        cameras.check_camera_list({"cameras": [{"id": "cam01", "name": " ", "zone": "z"}]})
    cameras.check_camera_list({"cameras": [{"id": "cam01", "name": "a", "zone": "z", "source": None,
                                             "_source_error": "x"}]})


def test_a_hand_edited_duplicate_id_is_not_applied(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    text = local_file(env).read_text(encoding="utf-8").replace("id: cam02", "id: cam01")
    local_file(env).write_text(text, encoding="utf-8")
    res = client.patch("/api/cameras/cam01", json={"name": "Gate 2"})
    assert res.status_code == 422 and "used twice" in res.json()["detail"]["message"]


def test_fragments_and_more_secret_names(served, env):
    app, client = served
    assert cameras.redact("rtsp://192.0.2.70/live#password=S3cretPw99") == "rtsp://192.0.2.70/live#password=***"
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                            "source": "rtsp://192.0.2.70/live#password=S3cretPw99"})
    assert res.status_code == 422 and "S3cretPw99" not in res.text
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                            "source": "http://192.0.2.71/snap?pin=S3cretPw99"})
    assert res.status_code == 201 and res.json()["source"] == "http://192.0.2.71/snap?pin={password}"
    assert "S3cretPw99" not in local_file(env).read_text(encoding="utf-8")


def test_a_locked_events_database_answers_503_instead_of_reusing_an_id(served, monkeypatch):
    app, client = served
    (Path(cameras.resolve(current(app).cfg["events_db"]))).touch()
    real = sqlite3.connect

    def locked(target, *a, **k):
        if "mode=ro" in str(target):
            raise sqlite3.OperationalError("database is locked")
        return real(target, *a, **k)

    monkeypatch.setattr(cameras.sqlite3, "connect", locked)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "settings_busy"
    assert [c["id"] for c in client.get("/api/cameras").json()] == ["cam01"]


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI exists only on Windows")
def test_real_dpapi_from_the_api_to_local_yaml_and_back(served, env, monkeypatch):
    app, client = served
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS")
    assert client.post("/api/cameras", json=HIK).status_code == 201
    saved = yaml.safe_load(local_file(env).read_text(encoding="utf-8"))["cameras"][1]
    assert saved["password_enc"].startswith("dpapi:") and SECRET not in local_file(env).read_text(encoding="utf-8")
    cam = next(c for c in load_config(write_config(env))["cameras"] if c["id"] == "cam02")
    assert cam["source"] == "rtsp://admin:Zq7%40se%2Fcret%3Apw@192.0.2.10:554/Streaming/Channels/102"


# ---------------------------------------------------------------------------------- review round 4
def test_an_outage_is_carried_over_a_rebuild(served):
    """cam01 is down when its address changes: the new reader for cam01 starts as already reported, so it does
    not report the outage again and its next report is the recovery.  (Since B7 a report only wakes the offline
    watch; what is recorded is decided from the frame times and the events table.)"""
    app, client = served
    client.post("/api/cameras", json=HIK)
    old = current(app).pipe.states["cam01"].source
    old.reported_off = True                         # the old reader had sent "offline" for cam01
    client.patch("/api/cameras/cam01", json={"source": "rtsp://192.0.2.2:554/live"})
    new_states = current(app).pipe.states
    assert new_states["cam01"].source is not old and old.stopped
    assert new_states["cam01"].source.reported_off is True
    assert new_states["cam02"].source.reported_off is False


def test_a_carried_outage_is_not_reported_again_and_the_recovery_is(caplog):
    """The VideoSource side, on scripted captures: still down after the rebuild -> no second offline;
    back -> one online."""
    from sayguard.sources import VideoSource
    np = pytest.importorskip("numpy")

    class Cap:
        def __init__(self, opened, frames):
            self.opened, self.frames = opened, frames

        def isOpened(self):
            return self.opened

        def read(self):
            if self.frames:
                self.frames -= 1
                return True, np.zeros((2, 2, 3), np.uint8)
            src.stop()                  # the test ends here, after the recovery
            return False, None

        def get(self, prop):
            return 10.0

        def set(self, prop, value):
            return False

        def release(self):
            pass

    events = []
    src = VideoSource("cam01", "rtsp://192.0.2.80/live", lambda *a: events.append(a))
    caps = [Cap(False, 0), Cap(True, 1)]
    src._open = lambda: caps.pop(0)
    src._wait = lambda s: None if caps else src._stop.set()
    src.carry_offline()
    src._run()
    assert events == [("cam01", True, "reconnected")]


def test_shutdown_stops_the_pipeline_running_after_a_rebuild(env):
    """The real shutdown event (not stop_current called by hand) stops the current pipeline, not the one
    create_app was given."""
    app, client = make_app(write_config(env))
    first = current(app).pipe
    with client:                                         # startup ... shutdown
        assert client.post("/api/cameras", json=HIK).status_code == 201
        rebuilt = current(app).pipe
        assert rebuilt is not first and rebuilt._thread.is_alive()
    assert rebuilt._stop.is_set() and not rebuilt._thread.is_alive()


def test_a_damaged_local_yaml_that_cannot_be_moved_is_never_written_over(served, env, monkeypatch):
    app, client = served
    for _ in range(3):
        client.post("/api/cameras", json=HIK)              # cam02..cam04
    with open(local_file(env), "a", encoding="utf-8") as f:
        f.write("cameras: [unclosed\n")
    damaged = local_file(env).read_bytes()
    real_replace = config.os.replace

    def held(src, dst):
        if ".bad-" in str(dst):
            raise PermissionError(13, "held open by a scanner")
        return real_replace(src, dst)

    monkeypatch.setattr(config, "REPLACE_RETRY_S", 0.1)
    monkeypatch.setattr(config.os, "replace", held)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "settings_busy"
    assert local_file(env).read_bytes() == damaged          # nothing written over it
    monkeypatch.setattr(config.os, "replace", real_replace)
    assert client.post("/api/cameras", json=HIK).json()["id"] == "cam05"     # set aside now; ids not reused
    assert len(list(local_file(env).parent.glob("local.yaml.bad-*"))) == 1


def test_a_second_damaged_file_in_the_same_second_keeps_the_first(env, monkeypatch):
    path = write_config(env)
    lf = local_file(env)
    lf.parent.mkdir(parents=True)
    monkeypatch.setattr(config.time, "time", lambda: 1_800_000_000.0)
    for text in ("cameras: [one\n", "cameras: [two\n"):
        lf.write_text(text, encoding="utf-8")
        load_config(path)
    kept = sorted(p.read_text(encoding="utf-8") for p in lf.parent.glob("local.yaml.bad-*"))
    assert kept == ["cameras: [one\n", "cameras: [two\n"]


def test_api_key_names_with_a_hyphen_are_secrets(served, env):
    app, client = served
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                            "source": "http://192.0.2.81/snap?x-api-key=S3cretPw99"})
    assert res.status_code == 201 and res.json()["source"] == "http://192.0.2.81/snap?x-api-key={password}"
    assert "S3cretPw99" not in local_file(env).read_text(encoding="utf-8")


def test_patch_brand_is_case_insensitive(env):
    video = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "@work/videos/streams/cam01.mp4"}]
    app, client = make_app(write_config(env, cameras=video))
    try:
        res = client.patch("/api/cameras/cam01", json={"name": "Gate video", "brand": "Custom"})
        assert res.status_code == 200, res.text
    finally:
        cameras.stop_current(app, wait_s=1)


def test_a_camera_without_a_zone_is_named_in_the_error():
    with pytest.raises(ValueError, match="cam01 has no zone"):
        cameras.check_camera_list({"cameras": [{"id": "cam01", "name": "a"}]})
    with pytest.raises(ValueError, match="not a list"):
        cameras.check_camera_list({"cameras": "foo"})


def test_an_events_database_without_its_table_is_not_busy(served, monkeypatch):
    app, client = served
    real = sqlite3.connect

    def broken(target, *a, **k):
        if "mode=ro" in str(target):
            raise sqlite3.OperationalError("no such table: events")
        return real(target, *a, **k)

    (Path(cameras.resolve(current(app).cfg["events_db"]))).touch()
    monkeypatch.setattr(cameras.sqlite3, "connect", broken)
    assert client.post("/api/cameras", json=HIK).status_code == 201


def test_rebuilds_leave_no_pile_of_timers(served, monkeypatch):
    """At most one pending memory release, and none at all without torch (the CI and unit-test case)."""
    app, client = served
    before = threading.active_count()
    for _ in range(4):
        client.patch("/api/cameras/cam01", json={"password": "x"})
    if "torch" not in sys.modules:
        assert cameras._release_timer is None or not cameras._release_timer.is_alive()
    assert threading.active_count() - before <= 1 + 4    # the new pipelines' own threads aside, no timer pile


def test_a_cfg_without_a_file_is_not_rebuilt_from_another_one(env):
    cfg = load_config(write_config(env))
    cfg.pop("_path")
    app = create_app(pipeline.make_pipeline(cfg))
    try:
        client = owner_client(app)
        assert cameras.rebuild(app, lambda d: None).startswith("this pipeline was not built")
    finally:
        cameras.stop_current(app, wait_s=1)


# ---------------------------------------------------------------------------------- review round 5
def test_a_changed_or_deleted_camera_gets_its_reader_stopped(served):
    app, client = served
    client.post("/api/cameras", json=HIK)
    first = current(app).pipe.states["cam02"].source
    client.patch("/api/cameras/cam02", json={"password": "other"})         # another URL: a new reader
    second = current(app).pipe.states["cam02"].source
    assert second is not first and first.stopped and not second.stopped
    keep = current(app).pipe.states["cam01"].source
    client.delete("/api/cameras/cam02")
    assert second.stopped and current(app).pipe.states["cam01"].source is keep and not keep.stopped


def test_a_rename_keeps_the_reader(served):
    app, client = served
    reader = current(app).pipe.states["cam01"].source
    client.patch("/api/cameras/cam01", json={"name": "Main Gate", "zone": "yard"})
    st = current(app).pipe.states["cam01"]
    assert st.source is reader and not reader.stopped and st.info.name == "Main Gate"


def test_a_failed_change_gives_the_reader_back(served, monkeypatch):
    app, client = served
    reader = current(app).pipe.states["cam01"].source
    real = pipeline.Pipeline.start
    calls = []

    def start_fails_once(self):
        calls.append(self)
        if len(calls) == 1:
            raise RuntimeError("no threads left")
        real(self)

    monkeypatch.setattr(pipeline.Pipeline, "start", start_fails_once)
    assert client.post("/api/cameras", json=HIK).status_code == 422
    assert current(app).pipe.states["cam01"].source is reader and not reader.stopped


def test_readers_nobody_took_are_stopped_when_shutdown_interrupts(served, monkeypatch):
    app, client = served
    reader = current(app).pipe.states["cam01"].source
    started, release, built = _blocking_build(monkeypatch)
    t = threading.Thread(target=lambda: client.post("/api/cameras", json=HIK))
    t.start()
    assert started.wait(5)
    stopper = threading.Thread(target=cameras.stop_current, args=(app, 10))
    stopper.start()
    time.sleep(0.2)
    release.set()
    t.join(10)
    stopper.join(10)
    assert reader.stopped                              # no camera reader left running after shutdown


def test_a_real_reader_can_be_handed_over_without_a_second_thread():
    from sayguard.sources import VideoSource
    src = VideoSource("cam01", "rtsp://192.0.2.90/live")
    src._open = lambda: type("C", (), {"isOpened": lambda s: False, "release": lambda s: None})()
    src._wait = lambda s: src._stop.wait(5)
    src.start()
    first = src._thread
    src.start()                                        # what Pipeline.start does on the new pipeline
    assert src._thread is first and first.is_alive()
    src.rebind(lambda *a: None)
    src.stop()
    first.join(5)
    assert not first.is_alive()


def test_get_s_source_sent_back_keeps_the_user_name(served):
    app, client = served
    client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                      "source": "rtsp://admin:Pw1x@192.0.2.9/live"})
    sent = client.get("/api/cameras").json()[1]["source"]
    assert sent == "rtsp://{user}:{password}@192.0.2.9/live"
    # (not "y": B12 refuses a camera name found inside a shift name, and "y" is inside "Day shift")
    res = client.patch("/api/cameras/cam02", json={"name": "Renamed", "source": sent})
    assert res.status_code == 200 and res.json()["user"] == "admin" and res.json()["has_password"]
    assert current(app).pipe.states["cam02"].source.source == "rtsp://admin:Pw1x@192.0.2.9/live"


def test_a_masked_config_file_url_sent_back_keeps_its_credentials(env):
    inline = [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "rtsp://admin:Inl1nePw@192.0.2.40/live"}]
    app, client = make_app(write_config(env, cameras=inline))
    try:
        sent = client.get("/api/cameras").json()[0]["source"]
        assert sent == "rtsp://***@192.0.2.40/live"
        res = client.patch("/api/cameras/cam01", json={"name": "Gate 2", "source": sent})
        assert res.status_code == 200 and res.json()["user"] == "admin"
        assert current(app).pipe.states["cam01"].source.source == "rtsp://admin:Inl1nePw@192.0.2.40/live"
    finally:
        cameras.stop_current(app, wait_s=1)


@pytest.mark.parametrize("url, user, password", [
    ("http://192.0.2.91/snap.cgi?loginuse=admin&loginpas=a+b!c*", "", ""),
    ("rtsp://192.0.2.91/live", "op", "p@ss+1"),
    ("rtsp://op:p%40ss@192.0.2.91/live", "", ""),
])
def test_the_test_endpoint_probes_what_a_save_would_open(served, monkeypatch, url, user, password):
    app, client = served
    probed = []
    monkeypatch.setattr(cameras, "probe_camera_connection", lambda u, t=3.5, **kw: probed.append(u) or {"ok": True})
    body = {"brand": "custom", "ip": "", "custom_url": url, "user": user, "password": password}
    assert client.post("/api/cameras/test", json=body).status_code == 200
    saved = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": url,
                                              "user": user, "password": password or None})
    assert saved.status_code == 201
    assert probed == [current(app).pipe.states["cam02"].source.source]


def test_an_empty_patch_rebuilds_nothing(served):
    app, client = served
    client.patch("/api/cameras/cam01", json={"name": "Gate"})               # the list is saved now
    before = current(app)
    reader = before.pipe.states["cam01"].source
    assert client.patch("/api/cameras/cam01", json={}).status_code == 200
    assert current(app) is before and not before.pipe._stop.is_set() and not reader.stopped


@pytest.mark.parametrize("patch", [{"port": 8554}, {"brand": "dahua"}])
def test_a_new_port_or_brand_drops_the_password(served, patch):
    app, client = served
    client.post("/api/cameras", json=HIK)
    res = client.patch("/api/cameras/cam02", json=patch)
    assert res.status_code == 200 and res.json()["has_password"] is False


def test_a_build_error_that_quotes_a_url_is_masked(served, monkeypatch):
    app, client = served
    real = pipeline.Pipeline.__init__

    def init(self, cfg):
        if any(c["name"] == "boom" for c in cfg["cameras"]):
            raise RuntimeError("cannot open rtsp://admin:Zq7leak@192.0.2.10/live")
        real(self, cfg)

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    res = client.post("/api/cameras", json={**HIK, "name": "boom"})
    assert res.status_code == 422 and "Zq7leak" not in res.text and "rtsp://***@192.0.2.10" in res.text


@pytest.mark.parametrize("where", ["after build", "after start"])
def test_shutdown_noticed_after_the_build_or_after_the_start(served, monkeypatch, where):
    """Each of the two stopping checks on its own: the new pipeline is stopped, not installed."""
    app, client = served
    first = current(app).pipe
    real_init, real_start = pipeline.Pipeline.__init__, pipeline.Pipeline.start
    built = []

    def init(self, cfg):
        real_init(self, cfg)
        built.append(self)
        if where == "after build":
            app.state.stopping = True

    def start(self):
        real_start(self)
        if where == "after start":
            app.state.stopping = True

    monkeypatch.setattr(pipeline.Pipeline, "__init__", init)
    monkeypatch.setattr(pipeline.Pipeline, "start", start)
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 503
    assert current(app).pipe is first and built[0]._stop.is_set()
    assert "cameras" not in read_local(first.cfg)
    if where == "after build":                    # noticed before it ever started
        assert built[0]._thread.ident is None


def test_session_and_key_names_are_secrets(served, env):
    app, client = served
    src = "http://192.0.2.92/snap?authkey=S3cretPw99&keyframe=1"
    res = client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom", "source": src})
    assert res.status_code == 201 and res.json()["source"] == "http://192.0.2.92/snap?authkey={password}&keyframe=1"
    assert cameras.redact("http://h/x?sessionid=S1&sid=S2") == "http://h/x?sessionid=***&sid=***"


def test_a_camera_list_that_is_not_a_list(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    local_file(env).write_text("cameras: 5\n", encoding="utf-8")
    res = client.post("/api/cameras", json=HIK)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "invalid_local"
    with pytest.raises(ValueError, match="must be a list"):
        load_config(write_config(env))


def test_load_config_of_a_stage1_config_needs_no_web_stack():
    import subprocess
    code = ("import sys; from sayguard.config import load_config; load_config('configs/site.yaml'); "
            "print(sorted(m for m in ('fastapi', 'cv2', 'sayguard.cameras') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=str(Path(config.ROOT)), check=True).stdout.strip()
    assert out == "[]"


def test_test_secrets_are_refused_in_the_service(monkeypatch):
    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    token = dpapi.protect("pw")
    monkeypatch.setenv("SAYGUARD_SERVICE", "1")
    with pytest.raises(RuntimeError, match="refused in the SayGuard service"):
        dpapi.protect("pw")
    with pytest.raises(ValueError):
        dpapi.unprotect(token)


# ---------------------------------------------------------------------------------- review round 6
def test_a_dead_reader_is_not_handed_on(served):
    """A reader whose thread ended with an exception never reads again: a rebuild gives the camera a new one
    (before the readers were handed on, every rebuild did)."""
    app, client = served
    dead = current(app).pipe.states["cam01"].source
    dead.dead = True
    client.post("/api/cameras", json=HIK)
    fresh = current(app).pipe.states["cam01"].source
    assert fresh is not dead and dead.stopped and fresh.started


def test_a_real_reader_that_crashed_is_dead():
    from sayguard.sources import VideoSource
    src = VideoSource("cam01", "rtsp://192.0.2.93/live")
    assert src.dead is False                           # not started yet: not dead

    def crash():
        raise RuntimeError("decoder crashed")

    src._open = crash
    src.start()
    src._thread.join(5)
    assert src.dead is True and src.online is False


def test_a_hand_edited_port_that_is_not_a_number(served, env):
    app, client = served
    client.post("/api/cameras", json=HIK)
    text = local_file(env).read_text(encoding="utf-8").replace("port: 554", "port: abc")
    local_file(env).write_text(text, encoding="utf-8")
    res = client.get("/api/cameras")
    assert res.status_code == 200 and res.json()[1]["port"] == 554
    assert client.delete("/api/cameras/cam02").status_code == 200


# ---------------------------------------------------------------------------------- review round 7
@pytest.mark.parametrize("retyped", [
    "rtsp://evil@198.51.100.9/live",                  # a user name only, before the new host
    "rtsp://evil:@198.51.100.9/live",                 # an empty password
    "rtsp://198.51.100.9/live?user=evil",             # a user name only, as a parameter
])
def test_a_retyped_url_with_only_a_user_name_never_gets_the_old_password(served, env, retyped):
    app, client = served
    client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                      "source": "rtsp://admin:T0psecret@192.0.2.50/live"})
    res = client.patch("/api/cameras/cam02", json={"source": retyped})
    assert res.status_code == 200 and res.json()["has_password"] is False
    opened = current(app).pipe.states["cam02"].source.source
    assert "T0psecret" not in opened and "198.51.100.9" in opened
    assert "password_enc" not in yaml.safe_load(local_file(env).read_text(encoding="utf-8"))["cameras"][1]


def test_any_retyped_source_without_the_password_drops_it(served):
    """docs/INTERFACES.md section 3: a PATCH that changes the source and does not bring the secret again drops
    the stored one, even on the same host (only GET's own source sent back unchanged keeps it)."""
    app, client = served
    client.post("/api/cameras", json={"name": "x", "zone": "gate", "brand": "custom",
                                      "source": "rtsp://admin:T0psecret@192.0.2.50/live"})
    res = client.patch("/api/cameras/cam02", json={"source": "rtsp://op@192.0.2.50/live"})
    assert res.status_code == 200 and res.json()["user"] == "op" and res.json()["has_password"] is False
    assert current(app).pipe.states["cam02"].source.source == "rtsp://op@192.0.2.50/live"


def test_psk_and_authbasic_are_secrets():
    assert cameras.redact("http://h/x?psk=S1&authbasic=S2") == "http://h/x?psk=***&authbasic=***"

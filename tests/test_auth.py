"""B5 (#32): the PIN login really guards the API, with API keys for other systems.

These run the real code path: create_app with LocalGuard, auth.AuthGuard and the camera write gate, the
/api/auth router, the PIN and session files in the config's state folder, local.yaml through
update_local, and a real Pipeline (rules, event store) built by load_and_build.  Stand-ins, so no model,
GPU or network is needed: the detector returns nothing and the camera reader opens nothing.  The last
tests start a real uvicorn server and send real HTTP requests (skipped where uvicorn is not installed).

"Local" is the TCP peer: TestClient's client=(address, port) sets it.  192.0.2.0/24 (RFC 5737) stands
for the LAN.
"""
from __future__ import annotations

import hashlib
import json
import logging
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from sayguard import auth, cameras, pipeline
from sayguard.config import load_and_build, read_base, read_local
from sayguard.runtime import current
from sayguard.server import create_app
from tests import fake_uvicorn as fake_uvicorn_module

PIN = "246813"
NEW_PIN = "975310"
RULE = {"rule": {"name": "hard hat", "type": "no_helmet"}}
LOCAL_PEER = ("127.0.0.1", 50000)
LAN_PEER = ("192.0.2.50", 50000)
COOKIE = "sg_session_8000"


class FakeDetector:
    name = "fake-detector"

    def infer(self, frames):
        return [[] for _ in frames]

    def status(self):
        return {"ok": True, "error": None, "retry_in_s": None}

    def close(self):
        pass


class FakeSource:
    """Stands in for VideoSource: opens nothing."""

    def __init__(self, cam_id, source, on_status_change=None):
        self.cam_id, self.source = cam_id, source
        self.kind, self.live, self.online, self.native_fps = "stream", True, False, 0.0

    def carry_offline(self):
        pass

    def rebind(self, on_status_change):
        pass

    def start(self):
        return self

    def stop(self):
        pass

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
    "server": {"allowed_hosts": ["localhost", "127.0.0.1"]},
    "zones": {"gate": {"en": "Gate", "zh": "大門"}},
    "cameras": [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "rtsp://192.0.2.1:554/live"}],
    "local_file": "@work/state-t/local.yaml",
    "rules_file": "@work/state-t/rules.json",
    "events_db": "@work/state-t/events.db",
    "snapshots_dir": "@work/state-t/snapshots",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    monkeypatch.delenv("SAYGUARD_SERVICE", raising=False)
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: FakeDetector())
    monkeypatch.setattr(pipeline, "VideoSource", FakeSource)
    monkeypatch.setattr(pipeline.LLMClient, "available", lambda self: False)
    return tmp_path


def write_config(tmp_path: Path, **changes) -> Path:
    cfg = json.loads(json.dumps(BASE))
    for k, v in changes.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    p = tmp_path / "t.yaml"
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return p


def state(tmp_path: Path) -> Path:
    return tmp_path / "state-t"


def used_config(tmp_path: Path) -> Path:
    """A config whose state folder SayGuard has used (it has a PIN): reset-pin refuses one with no data."""
    p = write_config(tmp_path)
    cfg = read_base({"_path": str(p)})
    cfg["_path"] = str(p)
    auth.write_pin(cfg, PIN)
    return p


@pytest.fixture
def app(env):
    cfg, pipe = load_and_build(write_config(env))
    a = create_app(pipe)
    yield a
    cameras.stop_current(a, wait_s=1)


def browser(app, peer=LOCAL_PEER) -> TestClient:
    host = "127.0.0.1" if peer == LOCAL_PEER else "192.0.2.10"    # LocalGuard takes any IP literal
    return TestClient(app, base_url=f"http://{host}:8000", client=peer)


def owner(app) -> TestClient:
    """The owner at the SayGuard PC, after the wizard's first step: the first PIN is set, which logs in."""
    c = browser(app)
    res = c.post("/api/auth/setup", json={"pin": PIN})
    assert res.status_code == 200, res.text
    return c


def code(res) -> str | None:
    d = res.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


# ====================================================================== acceptance (#32)
def test_a_write_without_a_session_is_401_and_200_after_login(app):
    owner(app)
    c = browser(app)
    res = c.post("/api/rules", json=RULE)
    assert res.status_code == 401 and code(res) == "login_required"
    assert current(app).pipe.engine.list() == []                     # nothing was added
    assert c.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    res = c.post("/api/rules", json=RULE)
    assert res.status_code == 200, res.text
    assert [r.name for r in current(app).pipe.engine.list()] == ["hard hat"]


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/api/rules", RULE), ("PATCH", "/api/rules/x", {"enabled": False}), ("DELETE", "/api/rules/x", None),
    ("POST", "/api/rules/parse", {"text": "hard hats at the gate"}), ("POST", "/api/report", {}),
    ("POST", "/api/cameras", {"name": "Dock", "brand": "hikvision", "ip": "192.0.2.10"}),
    ("PATCH", "/api/cameras/cam01", {"name": "x"}), ("DELETE", "/api/cameras/cam01", None),
    ("POST", "/api/cameras/test", {"brand": "hikvision", "ip": "192.0.2.10"}),
    ("POST", "/api/cameras/cam01/test", None),
    ("POST", "/api/cameras/nvr-channels", {"brand": "hikvision", "ip": "192.0.2.10"}),
    ("POST", "/api/asr", None), ("PUT", "/api/anything", None),
], ids=lambda x: x if isinstance(x, str) else None)
def test_every_kind_of_write_needs_a_session(app, monkeypatch, method, path, body):
    """Rules, cameras, settings, connection tests, NVR scan and ASR (#32's list), locally and from the LAN."""
    probe = []
    monkeypatch.setattr(cameras, "probe_camera_connection", lambda *a, **k: probe.append(a) or {"ok": False})
    owner(app)
    for peer in (LOCAL_PEER, LAN_PEER):
        res = browser(app, peer).request(method, path, json=body)
        assert res.status_code == 401, (peer, res.text)
    assert probe == []
    assert read_local(current(app).cfg).get("cameras") is None        # nothing was saved


def test_changing_the_pin_without_the_current_pin_is_403(app, env):
    c = owner(app)
    before = (state(env) / "pin.json").read_bytes()
    for old in ("", "000000", "1234", PIN + "0"):
        res = c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": old})
        assert res.status_code == 403 and code(res) == "wrong_pin", old
    assert (state(env) / "pin.json").read_bytes() == before            # unchanged
    # without a session it is not even tried
    assert browser(app).post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}).status_code == 401
    assert c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}).status_code == 200
    other = browser(app)
    assert other.post("/api/auth/login", json={"pin": PIN}).status_code == 403
    assert other.post("/api/auth/login", json={"pin": NEW_PIN}).status_code == 200


def test_five_wrong_pins_lock_out_even_the_right_one(app):
    owner(app)
    clock = [1000.0]
    app.state.auth_throttle = auth.Throttle(clock=lambda: clock[0])
    lan = browser(app, LAN_PEER)
    for _ in range(5):
        res = lan.post("/api/auth/login", json={"pin": "111111"})
        assert res.status_code == 403 and code(res) == "wrong_pin"
    res = lan.post("/api/auth/login", json={"pin": PIN})
    assert res.status_code == 429 and code(res) == "locked"
    assert 290 <= int(res.headers["Retry-After"]) <= 300
    assert COOKIE not in lan.cookies
    # failures from the LAN never lock the owner out at the host
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200
    clock[0] += 299
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 429
    clock[0] += 2
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200


def test_the_old_pin_check_counts_as_a_failed_login(app):
    c = owner(app)
    app.state.auth_throttle = auth.Throttle(clock=lambda: 0.0)
    for _ in range(5):
        assert c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": "111111"}).status_code == 403
    res = c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN})
    assert res.status_code == 429


def test_many_lan_addresses_together_pause_lan_logins_but_not_local_ones(app):
    owner(app)
    clock = [0.0]
    app.state.auth_throttle = auth.Throttle(clock=lambda: clock[0])
    for i in range(20):                               # 4 failures each from 5 addresses: none locked alone
        peer = (f"192.0.2.{100 + i // 4}", 50000)
        assert browser(app, peer).post("/api/auth/login", json={"pin": "111111"}).status_code == 403
    fresh = browser(app, ("192.0.2.200", 50000))
    assert fresh.post("/api/auth/login", json={"pin": PIN}).status_code == 429
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200
    clock[0] += auth.LAN_PAUSE_S + 1
    assert fresh.post("/api/auth/login", json={"pin": PIN}).status_code == 200


def test_parallel_tries_cannot_get_past_the_limit():
    """A try that is still being checked counts, so 50 requests at once still get 5 tries."""
    t = auth.Throttle(clock=lambda: 0.0)
    allowed = [t.begin("192.0.2.9", False) == 0 for _ in range(50)]
    assert sum(allowed) == auth.FAILS_PER_ADDRESS
    # not locked yet (the tries are still being checked): "try again shortly", not the 5-minute lock
    wait = t.begin("192.0.2.9", False)
    assert wait == auth.BUSY_RETRY_S and isinstance(wait, auth.Busy)


def test_lan_host_without_a_pin_is_refused(env):
    cfg, _ = load_and_build(write_config(env))
    for host in ("0.0.0.0", "192.0.2.10", "::", "mypc"):
        with pytest.raises(auth.HostRefused, match="no PIN"):
            auth.bind_host(host, cfg)
    assert auth.bind_host("127.0.0.1", cfg) == "127.0.0.1" and auth.bind_host("localhost", cfg) == "localhost"
    auth.write_pin(cfg, PIN)
    assert auth.bind_host("0.0.0.0", cfg) == "0.0.0.0"


def test_serve_on_the_lan_without_a_pin_exits_2_before_opening_anything(env, monkeypatch, capsys):
    from sayguard import __main__ as main_mod
    built = []
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: built.append(1) or FakeDetector())
    fake_uvicorn = fake_uvicorn_module.make()            # CI installs no uvicorn
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    path = str(write_config(env))
    monkeypatch.setattr(sys, "argv", ["sayguard", "serve", "--config", path, "--host", "0.0.0.0"])
    with pytest.raises(SystemExit) as e:
        main_mod.main()
    assert e.value.code == 2 and "no PIN is set" in capsys.readouterr().err
    assert built == [] and fake_uvicorn.runs == []       # no camera, detector or chip was opened
    # with a PIN it binds the address asked for, without proxy headers ("local" is the real peer)
    cfg, _ = load_and_build(write_config(env))
    auth.write_pin(cfg, PIN)
    main_mod.main()
    kw = fake_uvicorn.runs[0].config.kw
    assert kw["host"] == "0.0.0.0" and kw["proxy_headers"] is False


def test_auto_follows_lan_enabled_only_with_a_pin(env):
    cfg, _ = load_and_build(write_config(env))
    assert auth.bind_host("auto", cfg) == "127.0.0.1"
    (state(env) / "local.yaml").write_text("lan: {enabled: true}\n", encoding="utf-8")
    assert auth.bind_host("auto", cfg) == "127.0.0.1"    # no PIN: ignored with a warning, never an exit
    auth.write_pin(cfg, PIN)
    assert auth.bind_host("auto", cfg) == "0.0.0.0"
    (state(env) / "local.yaml").write_text("lan: {enabled: false}\n", encoding="utf-8")
    assert auth.bind_host("auto", cfg) == "127.0.0.1"


def test_a_config_without_local_file_never_binds_the_lan(env):
    cfg, _ = load_and_build(write_config(env, local_file=None))
    assert auth.bind_host("auto", cfg) == "127.0.0.1"
    with pytest.raises(auth.HostRefused, match="no login"):
        auth.bind_host("0.0.0.0", cfg)


def test_pin_file_holds_no_plain_pin_and_is_salted(app, env):
    c = owner(app)
    f = state(env) / "pin.json"
    raw = f.read_bytes()
    assert PIN.encode() not in raw
    rec = json.loads(raw)
    assert rec["algo"] == "scrypt" and rec["n"] >= 2 ** 14 and len(bytes.fromhex(rec["salt"])) == 16
    for other in ("sessions.json", "local.yaml"):
        p = state(env) / other
        assert not p.exists() or PIN.encode() not in p.read_bytes()
    # the same PIN set again gets a fresh salt, hence another hash
    assert c.post("/api/auth/setup", json={"pin": PIN, "old_pin": PIN}).status_code == 200
    rec2 = json.loads(f.read_bytes())
    assert rec2["salt"] != rec["salt"] and rec2["hash"] != rec["hash"]


def test_there_is_no_reset_endpoint(app):
    """A forgotten PIN is reset at the host with `sayguard reset-pin` (docs/INTERFACES.md section 4), so a
    reset request from another computer finds nothing, logged in or not."""
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "script", "scope": "write"}).json()["key"]
    paths = ("/api/auth/reset", "/api/auth/reset-pin", "/api/auth/pin/reset")
    lan = browser(app, LAN_PEER)
    with_key = browser(app, ("192.0.2.51", 50000))
    for path in paths:
        res = lan.post(path, json={"pin": NEW_PIN})          # the login check answers before the routes
        assert res.status_code == 401 and code(res) == "login_required", path
        res = with_key.post(path, json={"pin": NEW_PIN}, headers={"X-SayGuard-Key": key})
        assert res.status_code == 403 and code(res) == "session_required", path
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    for path in paths:
        assert lan.post(path, json={"pin": NEW_PIN}).status_code == 404, path
        assert lan.get(path).status_code == 404, path
    assert not [r for r in auth.router.routes if "reset" in r.path]
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200   # the PIN is unchanged


def test_an_api_key_can_write_until_it_is_revoked(app, env):
    c = owner(app)
    res = c.post("/api/auth/keys", json={"name": "webhook test", "scope": "write"})
    assert res.status_code == 201, res.text
    key = res.json()["key"]
    assert key.startswith("sgk_") and len(key.split("_", 2)[1]) == 8 and len(key.split("_", 2)[2]) == 43
    listed = c.get("/api/auth/keys").json()
    assert listed == [{"id": res.json()["id"], "name": "webhook test", "scope": "write",
                       "created": res.json()["created"]}]
    saved = (state(env) / "local.yaml").read_text(encoding="utf-8")
    assert key not in saved and key.split("_", 2)[2] not in saved and "sha256" in saved

    script = browser(app, LAN_PEER)                      # another computer, no cookie
    assert script.post("/api/rules", json=RULE).status_code == 401
    assert script.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": key}).status_code == 200
    assert script.get("/api/state", headers={"X-SayGuard-Key": key}).status_code == 200

    assert c.delete(f"/api/auth/keys/{res.json()['id']}").status_code == 200
    res = script.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": key})
    assert res.status_code == 401 and code(res) == "bad_key"
    assert c.get("/api/auth/keys").json() == []
    assert c.delete(f"/api/auth/keys/{listed[0]['id']}").status_code == 404


def test_a_read_key_reads_the_five_endpoints_only(app):
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "peer", "scope": "read"}).json()["key"]
    peer = browser(app, LAN_PEER)
    h = {"X-SayGuard-Key": key}
    for path in ("/api/state", "/api/config", "/api/events", "/api/cameras", "/api/rules"):
        assert peer.get(path, headers=h).status_code == 200, path
    for path in ("/stream/cam01", "/api/events/x/snapshot", "/api/docs", "/openapi.json", "/api/health",
                 "/api/auth/keys"):
        assert peer.get(path, headers=h).status_code == 403, path
    res = peer.post("/api/rules", json=RULE, headers=h)
    assert res.status_code == 403 and code(res) == "key_scope"


def test_keys_cannot_manage_keys_the_pin_or_lan_access(app):
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "ci", "scope": "write"}).json()["key"]
    script = browser(app, LAN_PEER)
    h = {"X-SayGuard-Key": key}
    assert script.post("/api/auth/keys", json={"name": "x", "scope": "write"}, headers=h).status_code == 403
    assert script.get("/api/auth/keys", headers=h).status_code == 403
    assert script.post("/api/auth/lan", json={"enabled": True}, headers=h).status_code == 403
    assert script.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}, headers=h).status_code == 401


def test_a_wrong_key_is_refused_even_where_reading_is_open(app):
    owner(app)
    res = browser(app).get("/api/state", headers={"X-SayGuard-Key": "sgk_00000000_" + "A" * 43})
    assert res.status_code == 401 and code(res) == "bad_key"
    assert browser(app).get("/api/state", headers={"X-SayGuard-Key": "nonsense"}).status_code == 401


# ====================================================================== the lead's items moved from PR #5
def test_a_pin_file_that_cannot_be_read_still_counts_as_set(app, env, monkeypatch):
    """Python 3.14's Path.exists() answers False on errors; the PIN is read with read_bytes() directly, so a
    state folder that denies access is "a PIN is set" (fail closed), never first-time setup again."""
    owner(app)
    real = Path.read_bytes

    def denied(self):
        if self.name == "pin.json":
            raise PermissionError(13, "Permission denied")
        return real(self)

    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self, *a, **k: False)
    monkeypatch.setattr(Path, "read_bytes", denied)
    c = browser(app)
    st = c.get("/api/auth/status")
    assert st.status_code == 200 and st.json()["has_pin"] is True
    assert c.post("/api/auth/setup", json={"pin": NEW_PIN}).status_code == 401       # not a first PIN
    res = c.post("/api/auth/login", json={"pin": PIN})      # no PIN matches: says so, not "wrong PIN"
    assert res.status_code == 503 and code(res) == "pin_damaged" and "reset-pin" in res.text
    with pytest.raises(auth.HostRefused, match="reset-pin"):
        auth.bind_host("0.0.0.0", current(app).cfg)
    monkeypatch.setattr(Path, "exists", real_exists)     # not undo(): that drops SAYGUARD_WORK
    monkeypatch.setattr(Path, "read_bytes", real)


@pytest.mark.parametrize("content", [
    '{"algo": "scrypt", "n": Infinity, "r": 8, "p": 1, "salt": "%s", "hash": "%s"}',
    '{"algo": "scrypt", "n": 1e400, "r": 8, "p": 1, "salt": "%s", "hash": "%s"}',
    '{"algo": "scrypt", "n": NaN, "r": 8, "p": 1, "salt": "%s", "hash": "%s"}',
    '{"algo": "scrypt", "n": 16384, "r": -Infinity, "p": 1, "salt": "%s", "hash": "%s"}',
    '{"algo": "scrypt", "n": 1000, "r": 8, "p": 1, "salt": "%s", "hash": "%s"}',
    '{"algo": "scrypt", "n": 1073741824, "r": 8, "p": 1, "salt": "%s", "hash": "%s"}',
    '{"algo": "scrypt", "n": 16384, "r": 8, "p": 1, "salt": "zz", "hash": "%s%s"}',
    '{"algo": "pbkdf2_hmac_sha256", "iterations": 200000, "salt": "%s", "hash": "%s"}',
    "[" * 100_000 + "]" * 100_000,
    '{"algo": ' * 50_000 + '1' + "}" * 50_000,
    "not json", "[]", "{}", "",
], ids=["inf", "1e400", "nan", "neg-inf", "n-not-pow2", "n-huge", "bad-hex", "old-pbkdf2", "deep-list",
        "deep-dict", "text", "list", "empty-obj", "empty"])
def test_a_damaged_pin_file_is_never_a_500(app, env, content):
    owner(app)
    if "%s" in content:
        content = content % ("ab" * 16, "cd" * 32)
    (state(env) / "pin.json").write_text(content, encoding="utf-8")
    for peer in (LOCAL_PEER, LAN_PEER):                  # status is open: the dashboard needs it to ask
        st = browser(app, peer).get("/api/auth/status")
        assert st.status_code == 200 and st.json()["has_pin"] is True
    clock = [0.0]
    app.state.auth_throttle = auth.Throttle(clock=lambda: clock[0])
    for _ in range(auth.FAILS_PER_ADDRESS + 1):            # not counted as wrong PINs: never a lockout
        res = browser(app).post("/api/auth/login", json={"pin": PIN})
        assert res.status_code == 503 and code(res) == "pin_damaged"
    assert browser(app).post("/api/auth/setup", json={"pin": NEW_PIN}).status_code == 401
    with pytest.raises(auth.HostRefused, match="reset-pin"):
        auth.bind_host("0.0.0.0", current(app).cfg)


@pytest.mark.parametrize("error, status", [
    ("resource", 503), ("value", 400),
])
def test_asr_errors_name_no_folder_of_this_pc(app, error, status):
    """POST /api/asr used to send the speech model's full path to the browser on 503 (str(e)); it goes
    through codes.scrub_paths now, the 400 too.  Logged in, so the request reaches the endpoint."""
    from sayguard import resources
    path = r"C:\Users\Jane Doe\SayGuard\models\hf\whisper-small"

    class Broken:
        def transcribe(self, data, name, lang, vocabulary=None):
            if error == "resource":
                raise resources.ResourceError(f"not enough memory to load {path}")
            raise ValueError(f"cannot decode {path}\\rec.webm")

    app.state.asr = Broken()
    c = owner(app)
    res = c.post("/api/asr", files={"audio": ("rec.webm", b"\x1a\x45\xdf\xa3" * 64, "audio/webm")})
    assert res.status_code == status, res.text
    assert "Jane" not in res.text and "Users" not in res.text and "SayGuard\\\\models" not in res.text
    assert ("whisper-small" if error == "resource" else "rec.webm") in res.text


def test_asr_sends_the_words_of_the_config_in_use_with_every_request(app):
    """A9 (#24): the site's words go with each request (site_vocabulary of the current config), so a rebuild that
    renames a zone or a camera takes effect without reloading the speech model."""
    from sayguard.server import site_vocabulary
    seen = []

    class Speech:
        def transcribe(self, data, name, lang, vocabulary=None):
            seen.append((name, lang, vocabulary))
            return {"text": "好", "language": "zh", "ms": 1, "device": "hailo"}

    app.state.asr = Speech()
    res = owner(app).post("/api/asr", files={"audio": ("rec.webm", b"\x1a\x45\xdf\xa3" * 64, "audio/webm")},
                          data={"lang": "zh"})
    assert res.status_code == 200 and res.json()["text"] == "好"
    words = site_vocabulary(current(app).cfg)
    assert seen == [("rec.webm", "zh", words)] and words["zh"] and words["en"]


@pytest.mark.parametrize("retry_in_s, header", [(2.2, "3"), (0, "1"), (None, "30")])
def test_asr_a_chip_that_cannot_take_the_request_is_a_503_with_retry_after(app, retry_in_s, header):
    """A9 (#24), docs/INTERFACES.md section 4: ChipUnavailable from the hailo backend is a 503 with Retry-After
    (retry_in_s, or 30 when that is None) and a {code, message} detail that names no folder of this PC."""
    from sayguard.chip_session import ChipUnavailable

    class Busy:
        def transcribe(self, data, name, lang, vocabulary=None):
            raise ChipUnavailable("busy", r"HEF refused: C:\Users\Jane Doe\models\Whisper-Small.hef",
                                  retry_in_s=retry_in_s)

    app.state.asr = Busy()
    res = owner(app).post("/api/asr", files={"audio": ("rec.webm", b"\x1a\x45\xdf\xa3" * 64, "audio/webm")})
    assert res.status_code == 503 and res.headers["Retry-After"] == header
    assert res.json()["detail"] == {"code": "busy", "message": "HEF refused: Whisper-Small.hef"}


# ====================================================================== sessions and the cookie
def test_the_session_cookie(app):
    c = browser(app)
    res = c.post("/api/auth/setup", json={"pin": PIN})
    cookie = res.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}=")
    low = cookie.lower()
    assert "httponly" in low and "samesite=strict" in low and "path=/" in low and "secure" not in low
    assert f"max-age={30 * 24 * 3600}" in low
    assert res.json() == {"ok": True}                     # the token is in the cookie only


def test_sessions_are_stored_as_hashes_and_survive_a_restart(app, env):
    c = owner(app)
    token = c.cookies[COOKIE]
    assert token not in (state(env) / "sessions.json").read_text(encoding="utf-8")
    cfg, pipe = load_and_build(write_config(env))
    again = create_app(pipe)
    try:
        c2 = browser(again)
        c2.cookies.set(COOKIE, token)
        assert c2.post("/api/rules", json=RULE).status_code == 200
    finally:
        cameras.stop_current(again, wait_s=1)


def test_logout_ends_the_session(app):
    c = owner(app)
    token = c.cookies[COOKIE]
    assert c.post("/api/auth/logout").status_code == 200
    assert COOKIE not in c.cookies
    c.cookies.set(COOKIE, token)                          # a copy kept elsewhere is dead too
    assert c.post("/api/rules", json=RULE).status_code == 401


def test_changing_the_pin_ends_every_other_session(app):
    c = owner(app)
    other = browser(app, LAN_PEER)
    assert other.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    assert other.post("/api/rules", json=RULE).status_code == 200
    assert c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}).status_code == 200
    assert other.post("/api/rules", json=RULE).status_code == 401
    assert c.post("/api/rules", json=RULE).status_code == 200      # this one stays logged in


def test_an_expired_session_is_refused(app, env):
    c = owner(app)
    assert c.post("/api/rules", json=RULE).status_code == 200
    f = state(env) / "sessions.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    assert [s["expires"] - time.time() > auth.SESSION_TTL_S - 60 for s in data["sessions"]] == [True]
    data["sessions"][0]["expires"] = time.time() - 1
    f.write_text(json.dumps(data) + " ", encoding="utf-8")       # another size: the cache sees the change
    assert c.post("/api/rules", json=RULE).status_code == 401


def test_deleting_the_sessions_file_logs_everyone_out(app, env):
    """reset-pin deletes it while SayGuard is stopped; even a running one notices at once."""
    c = owner(app)
    (state(env) / "sessions.json").unlink()
    assert c.post("/api/rules", json=RULE).status_code == 401


# ====================================================================== who may read and set up
def test_lan_reads_and_streams_need_a_login_local_reads_do_not(app):
    owner(app)
    lan, here = browser(app, LAN_PEER), browser(app)
    for path in ("/api/state", "/api/config", "/api/events", "/api/rules", "/api/cameras", "/stream/cam01",
                 "/api/health", "/api/nonexistent"):
        assert lan.get(path).status_code == 401, path
    assert here.get("/api/state").status_code == 200 and here.get("/api/rules").status_code == 200
    assert lan.get("/").status_code == 200 and lan.get("/static/app.js").status_code == 200
    assert lan.get("/api/auth/status").json()["logged_in"] is False
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    assert lan.get("/api/state").status_code == 200 and lan.get("/api/auth/status").json()["logged_in"] is True


def test_the_api_documentation_needs_a_session_even_locally(app):
    c = browser(app)
    assert c.get("/api/docs").status_code == 401 and c.get("/openapi.json").status_code == 401
    assert c.post("/api/auth/setup", json={"pin": PIN}).status_code == 200
    assert c.get("/api/docs").status_code == 200 and c.get("/openapi.json").status_code == 200


def test_the_first_pin_can_only_be_set_locally(app, env):
    res = browser(app, LAN_PEER).post("/api/auth/setup", json={"pin": PIN})
    assert res.status_code == 403 and code(res) == "local_only"
    assert not (state(env) / "pin.json").exists()
    st = browser(app).get("/api/auth/status").json()
    assert st["has_pin"] is False and st["auth_required"] is True and st["pin_digits"] == list(auth.PIN_DIGITS)


def test_without_a_pin_nothing_can_be_written(app):
    """No default PIN: until the first one is set nobody can log in, so no write gets through."""
    c = browser(app)
    res = c.post("/api/auth/login", json={"pin": "0000"})
    assert res.status_code == 409 and code(res) == "no_pin"
    assert c.post("/api/rules", json=RULE).status_code == 401


@pytest.mark.parametrize("pin", ["", "12345", "1234567890123", "48ab12", "48 2912", "４８２９１２", "-48291"])
def test_pin_rules_follow_d5(app, env, pin):
    res = browser(app).post("/api/auth/setup", json={"pin": pin})
    assert res.status_code == 400 and code(res) == "bad_pin"
    assert not (state(env) / "pin.json").exists()


def test_a_rejected_pin_is_not_echoed_in_the_422(app):
    res = browser(app).post("/api/auth/setup", json={"old_pin": "482916"})      # 'pin' missing
    assert res.status_code == 422 and "482916" not in res.text


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-le"])
def test_a_pin_file_saved_again_by_an_editor_still_reads(app, env, encoding):
    owner(app)
    f = state(env) / "pin.json"
    f.write_bytes(f.read_text(encoding="utf-8").encode(encoding))
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200


def test_a_pin_that_cannot_be_written_is_a_503_and_keeps_the_old_pin(app, env, monkeypatch):
    c = owner(app)
    before = (state(env) / "pin.json").read_bytes()

    def denied(*a, **k):
        raise PermissionError(13, "Permission denied")

    real = auth._write_bytes_durably
    monkeypatch.setattr(auth, "_write_bytes_durably", denied)
    res = c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN})
    monkeypatch.setattr(auth, "_write_bytes_durably", real)     # not undo(): that drops SAYGUARD_WORK
    assert res.status_code == 503 and code(res) == "state_unwritable"
    assert (state(env) / "pin.json").read_bytes() == before
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200


def test_a_state_folder_that_is_a_file(env):
    """A real file system error, nothing faked: NotADirectoryError (Linux) or FileNotFoundError (Windows) when
    reading means "no PIN"; writing fails with an OSError, which the endpoints turn into 503."""
    (env / "blocked").write_text("not a folder", encoding="utf-8")
    cfg = {"local_file": "@work/blocked/local.yaml"}
    assert auth.load_pin_record(cfg) is None and auth.has_pin(cfg) is False
    with pytest.raises(OSError):
        auth.write_pin(cfg, PIN)
    assert auth.session_valid(cfg, "A" * 43) is False


# ====================================================================== LAN access and /api/state
def test_turning_lan_access_on_needs_a_session_and_a_restart(app, env):
    c = owner(app)
    assert browser(app).post("/api/auth/lan", json={"enabled": True}).status_code == 401
    res = c.post("/api/auth/lan", json={"enabled": True})
    assert res.status_code == 200
    assert res.json() == {"enabled": True, "restart_required": True, "restarting": False}
    assert read_local(current(app).cfg)["lan"] == {"enabled": True}
    st = c.get("/api/auth/status").json()
    assert st["lan"] == {"enabled": True, "active": False}
    assert auth.bind_host("auto", current(app).cfg) == "0.0.0.0"


def test_under_the_service_turning_lan_on_restarts(app, monkeypatch):
    c = owner(app)
    monkeypatch.setenv("SAYGUARD_SERVICE", "1")
    app.state.server = types.SimpleNamespace(should_exit=False)
    res = c.post("/api/auth/lan", json={"enabled": True})
    assert res.json()["restarting"] is True
    assert app.state.server.should_exit is True and app.state.restart_requested is True


def test_api_state_reports_network(app, monkeypatch):
    c = owner(app)
    assert c.get("/api/state").json()["network"] == {"lan": False, "public_network": False}
    monkeypatch.setattr(auth, "public_network", lambda: True)
    app.state.bind_host = "0.0.0.0"
    assert c.get("/api/state").json()["network"] == {"lan": True, "public_network": True}
    assert c.get("/api/auth/status").json()["lan"]["active"] is True


# ====================================================================== reset-pin at the host
class FakeService:
    def __init__(self, running=True):
        self.calls = []
        self.is_running = running

    code = 0                    # sc's codes for the stop and the start, and the states read, as
    start_code = 0              # ServiceControl keeps them
    last_state = None
    state_before_start = None

    def running(self):
        self.last_state = 4 if self.is_running else 1
        return self.is_running

    def stop(self, wait_s=120.0):
        self.calls.append("stop")
        self.is_running, self.last_state = False, 1
        return True

    def start(self):
        self.calls.append("start")
        self.is_running, self.last_state = True, 4
        return True


_REAL_SC = auth.ServiceControl._sc


@pytest.fixture(autouse=True)
def _no_real_sc_exe(monkeypatch):
    """No test here runs the real sc.exe: a ServiceControl that a test does not fake fails at once instead of
    querying, stopping or starting a service on this machine.  Tests of _sc itself put it back and fake
    subprocess.run."""
    def refuse(self, *args):
        raise AssertionError(f"a test reached the real sc.exe: sc.exe {' '.join(args)}")

    monkeypatch.setattr(auth.ServiceControl, "_sc", refuse)


def answers(*xs):
    it = iter(xs)
    return lambda prompt: next(it)


def test_reset_pin_sets_a_new_pin_ends_sessions_and_turns_lan_off(app, env):
    c = owner(app)
    assert c.post("/api/auth/lan", json={"enabled": True}).status_code == 200
    out = []
    rc = auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers("12", "12", ""), out=out.append)
    assert rc == 1 and "Nothing was changed." in out          # an invalid PIN, then giving up
    rc = auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append)
    assert rc == 0, out
    assert c.post("/api/rules", json=RULE).status_code == 401        # every session ended
    assert browser(app).post("/api/auth/login", json={"pin": NEW_PIN}).status_code == 200
    assert read_local(current(app).cfg)["lan"]["enabled"] is False


def test_reset_pin_refuses_while_sayguard_holds_the_state_folder(env):
    cfg, _ = load_and_build(write_config(env))
    auth.write_pin(cfg, PIN)
    held = auth.take_serve_lock(state(env))                  # stands in for a running serve
    try:
        out = []
        rc = auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append)
    finally:
        auth.release_serve_lock(held)
    assert rc == 2 and "Stop it first" in out[-1]
    assert auth.check_pin(cfg, PIN) and not auth.check_pin(cfg, NEW_PIN)


def test_reset_pin_stops_the_service_and_starts_it_again_even_on_failure(env, monkeypatch):
    path = str(used_config(env))
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    svc = FakeService()
    assert auth.reset_pin_cli(path, str(env), ask=answers(PIN, PIN), out=lambda s: None, service=svc) == 0
    assert svc.calls == ["stop", "start"]

    def broken(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(auth, "_write_bytes_durably", broken)
    svc = FakeService()
    out = []
    assert auth.reset_pin_cli(path, str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append, service=svc) == 1
    assert svc.calls == ["stop", "start"] and "could not be reset" in " ".join(out)


def test_the_service_state_is_read_from_sc_numbers(monkeypatch):
    """sc.exe's state numbers, not its words (1 stopped, 2/3 pending, 4 running); not installed = not running."""
    svc = auth.ServiceControl()
    replies = iter([(0, "SERVICE_NAME: sayguard\n        STATE              : 4  RUNNING \n"),   # running()
                    (0, ""),                                                                     # stop
                    (0, "        STATE              : 3  STOP_PENDING \n"),                      # still stopping
                    (0, "        STATE              : 1  STOPPED \n"),                           # stopped
                    (1060, "[SC] OpenService 無法 1060:\n")])                            # running()
    calls = []
    monkeypatch.setattr(svc, "_sc", lambda *a: calls.append(a) or next(replies))
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    assert svc.running() is True
    assert svc.stop(wait_s=5) is True
    assert svc.running() is False
    assert calls[1] == ("stop", "sayguard")


def test_reset_pin_from_the_command_line(env, monkeypatch, capsys):
    from sayguard import __main__ as main_mod
    path = str(used_config(env))
    replies = iter([NEW_PIN, NEW_PIN])
    monkeypatch.setattr(auth.getpass, "getpass", lambda prompt="": next(replies))
    monkeypatch.setattr(sys, "argv", ["sayguard", "reset-pin", "--config", path, "--work", str(env)])
    with pytest.raises(SystemExit) as e:
        main_mod.main()
    assert e.value.code == 0 and "The PIN was reset" in capsys.readouterr().out
    cfg, _ = load_and_build(write_config(env))
    assert auth.check_pin(cfg, NEW_PIN)


def test_reset_pin_on_a_config_without_login(env):
    out = []
    assert auth.reset_pin_cli(str(write_config(env, local_file=None)), str(env), ask=answers(PIN, PIN),
                              out=out.append) == 2
    assert "no login" in out[0]


# ====================================================================== found by the adversarial review, round 1
def test_switching_loopback_addresses_does_not_reset_the_count(app):
    """All of 127.0.0.0/8 (and ::1) is this PC: one failed-PIN count for every loopback address."""
    owner(app)
    app.state.auth_throttle = auth.Throttle(clock=lambda: 0.0)
    for i in range(auth.FAILS_PER_ADDRESS):
        res = browser(app, (f"127.0.0.{2 + i}", 50000)).post("/api/auth/login", json={"pin": "111111"})
        assert res.status_code == 403, i
    for peer in (("127.0.0.99", 50000), ("::1", 50000), LOCAL_PEER):
        assert browser(app, peer).post("/api/auth/login", json={"pin": PIN}).status_code == 429, peer
    assert browser(app, LAN_PEER).post("/api/auth/login", json={"pin": PIN}).status_code == 200


def _flaky_reads(monkeypatch, name, failures):
    """Path.read_bytes of `name` fails with a sharing violation `failures` times (-1: always)."""
    real = Path.read_bytes
    left = [failures]

    def flaky(self):
        if self.name == name and left[0] != 0:
            left[0] -= 1
            raise PermissionError(32, "The process cannot access the file because it is being used")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", flaky)
    return real


def _two_devices(app):
    c = owner(app)
    other = browser(app, LAN_PEER)
    assert other.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    return c, other


def test_a_sessions_file_held_open_for_a_moment_logs_nobody_out(app, env, monkeypatch):
    c, other = _two_devices(app)
    f = state(env) / "sessions.json"
    f.write_bytes(f.read_bytes() + b" ")                  # changed on disk: the next request reads it
    real = _flaky_reads(monkeypatch, "sessions.json", 3)   # held for a moment (well inside READ_RETRY_S)
    assert c.post("/api/rules", json=RULE).status_code == 200
    assert other.post("/api/rules", json=RULE).status_code == 200
    monkeypatch.setattr(Path, "read_bytes", real)          # not undo(): that drops SAYGUARD_WORK


def test_a_sessions_file_that_stays_unreadable_is_a_503_and_is_not_overwritten(app, env, monkeypatch):
    c, other = _two_devices(app)
    f = state(env) / "sessions.json"
    f.write_bytes(f.read_bytes() + b" ")
    before = f.read_bytes()
    monkeypatch.setattr(auth, "READ_RETRY_S", 0.2)
    monkeypatch.setattr(auth, "FAILED_READ_HOLD_S", 0.3)
    real = _flaky_reads(monkeypatch, "sessions.json", -1)
    res = c.post("/api/rules", json=RULE)
    assert res.status_code == 503 and code(res) == "settings_busy"        # not a 401: nobody is logged out
    res = browser(app).post("/api/auth/login", json={"pin": PIN})
    assert res.status_code == 503 and code(res) == "settings_busy"        # and no login overwrites the file
    assert res.headers["Retry-After"] == "2"
    monkeypatch.setattr(Path, "read_bytes", real)
    assert f.read_bytes() == before
    time.sleep(0.4)                                                     # past the hold on a failed read
    assert c.post("/api/rules", json=RULE).status_code == 200
    assert other.post("/api/rules", json=RULE).status_code == 200


def test_a_login_racing_a_pin_change_does_not_survive_it(app, monkeypatch):
    """A login with the old PIN that is being checked while the PIN changes must not leave a session behind:
    the change ends every other session."""
    c = owner(app)
    real = auth._scrypt
    armed, checking = [True], threading.Event()

    def slow(pin, *a):
        if pin == PIN and armed[0]:             # the racing login's check (the first one after arming)
            armed[0] = False
            checking.set()
            time.sleep(0.5)
        return real(pin, *a)

    monkeypatch.setattr(auth, "_scrypt", slow)
    racer = browser(app, LAN_PEER)
    result = {}
    t = threading.Thread(target=lambda: result.update(
        login=racer.post("/api/auth/login", json={"pin": PIN}).status_code))
    t.start()
    assert checking.wait(10)
    assert c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}).status_code == 200
    t.join(10)
    assert result["login"] in (200, 403)
    assert racer.post("/api/rules", json=RULE).status_code == 401       # whatever the order, no session left
    assert c.post("/api/rules", json=RULE).status_code == 200


def test_serve_holds_the_state_folder_so_reset_pin_and_a_second_serve_refuse(env, monkeypatch, capsys):
    """docs/INTERFACES.md section 2, Start-up 1: serve takes serve.lock; reset-pin takes the same lock."""
    from sayguard import __main__ as main_mod
    path = str(used_config(env))
    seen = {}

    def run(app, server):                    # while serve runs
        out = []
        seen["reset"] = auth.reset_pin_cli(path, str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append)
        seen["out"] = out
        monkeypatch.setattr(sys, "argv", ["sayguard", "serve", "--config", path])
        with pytest.raises(SystemExit) as e:
            main_mod.main()                  # a second SayGuard on the same state folder
        seen["second"] = e.value.code

    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn_module.make(run))
    monkeypatch.setattr(sys, "argv", ["sayguard", "serve", "--config", path])
    main_mod.main()
    assert seen["reset"] == 2 and "Stop it first" in seen["out"][-1]
    assert seen["second"] == 2 and "another SayGuard" in capsys.readouterr().err
    # serve has ended: the lock is free again
    assert auth.reset_pin_cli(path, str(env), ask=answers(NEW_PIN, NEW_PIN), out=lambda s: None) == 0


def test_the_first_pin_ends_sessions_left_from_before(app, env):
    """pin.json deleted by hand (not with reset-pin): the sessions from before end with the first new PIN."""
    _, other = _two_devices(app)
    (state(env) / "pin.json").unlink()
    assert browser(app).post("/api/auth/setup", json={"pin": NEW_PIN}).status_code == 200
    assert other.post("/api/rules", json=RULE).status_code == 401


def _who_for(app, headers):
    scope = {"type": "http", "client": LAN_PEER, "server": ("192.0.2.10", 8000), "headers": headers}
    return types.SimpleNamespace(scope={"state": {"sayguard_who": auth.identify(current(app).cfg, scope)}}, app=app)


def test_an_open_stream_is_asked_again_after_logout_or_revoke(app):
    c, other = _two_devices(app)
    check = auth.access_check(_who_for(app, [(b"cookie", f"{COOKIE}={other.cookies[COOKIE]}".encode())]))
    assert check() is True
    assert other.post("/api/auth/logout").status_code == 200
    assert check() is False
    k = c.post("/api/auth/keys", json={"name": "wall", "scope": "write"}).json()
    check = auth.access_check(_who_for(app, [(b"x-sayguard-key", k["key"].encode())]))
    assert check() is True
    assert c.delete(f"/api/auth/keys/{k['id']}").status_code == 200
    assert check() is False
    local = types.SimpleNamespace(scope={"state": {"sayguard_who": auth.Who(local=True, addr="127.0.0.1")}}, app=app)
    assert auth.access_check(local)() is True


def test_a_stream_stops_when_access_ends(monkeypatch):
    import asyncio

    from sayguard import server
    monkeypatch.setattr(auth, "STREAM_RECHECK_S", 0.0)
    allowed, n = [True], [0]

    def frame():
        n[0] += 1
        return n[0], b"jpeg"

    resp = server.mjpeg(frame, lambda: allowed[0])

    async def take():
        parts = []
        async for part in resp.body_iterator:
            parts.append(part)
            if len(parts) == 3:
                allowed[0] = False
            if len(parts) > 20:
                break
        return parts

    assert len(asyncio.run(take())) == 3


@pytest.mark.parametrize("base", ["- not a mapping\n", "site_name: [unclosed\n"], ids=["list", "not-yaml"])
def test_a_key_request_does_not_depend_on_the_base_config(app, env, base):
    """Keys are read from local.yaml only (the lead's review of PR #82), so a base config damaged while
    SayGuard runs neither breaks a key (once a 503) nor lets a wrong one through; never a 500."""
    c = owner(app)
    made = c.post("/api/auth/keys", json={"name": "k", "scope": "write"}).json()
    (env / "t.yaml").write_text(base, encoding="utf-8")
    lan = browser(app, LAN_PEER)
    assert lan.get("/api/state", headers={"X-SayGuard-Key": made["key"]}).status_code == 200
    res = lan.get("/api/state", headers={"X-SayGuard-Key": BASE_KEY})
    assert res.status_code == 401 and code(res) == "bad_key"


@pytest.mark.parametrize("pin", ["135790", "135790246813"], ids=["6-digits", "12-digits"])
def test_pin_length_bounds_are_accepted(app, pin):
    assert browser(app).post("/api/auth/setup", json={"pin": pin}).status_code == 200
    assert browser(app).post("/api/auth/login", json={"pin": pin}).status_code == 200


def test_a_first_pin_that_cannot_be_written_is_a_503(app, env, monkeypatch):
    def denied(*a, **k):
        raise PermissionError(13, "Permission denied")

    real = auth._write_bytes_durably
    monkeypatch.setattr(auth, "_write_bytes_durably", denied)
    res = browser(app).post("/api/auth/setup", json={"pin": PIN})
    monkeypatch.setattr(auth, "_write_bytes_durably", real)
    assert res.status_code == 503 and code(res) == "state_unwritable"
    assert browser(app).get("/api/auth/status").json()["has_pin"] is False


# ====================================================================== found by the adversarial review, round 2
def test_a_pin_file_held_open_for_a_moment_is_not_damaged(app, env, monkeypatch):
    owner(app)
    real = _flaky_reads(monkeypatch, "pin.json", 3)        # a scanner holds it for a moment
    res = browser(app).post("/api/auth/login", json={"pin": PIN})
    monkeypatch.setattr(Path, "read_bytes", real)          # not undo(): that drops SAYGUARD_WORK
    assert res.status_code == 200, res.text


def test_a_pin_file_that_stays_held_is_damaged_after_the_retries(app, monkeypatch):
    owner(app)
    monkeypatch.setattr(auth, "READ_RETRY_S", 0.2)
    real = _flaky_reads(monkeypatch, "pin.json", -1)
    res = browser(app).post("/api/auth/login", json={"pin": PIN})
    monkeypatch.setattr(Path, "read_bytes", real)
    assert res.status_code == 503 and code(res) == "pin_damaged"


def _flaky_unlink(monkeypatch, name, failures):
    real = Path.unlink
    left = [failures]

    def flaky(self, *a, **k):
        if self.name == name and left[0] != 0:
            left[0] -= 1
            raise PermissionError(32, "The process cannot access the file because it is being used")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", flaky)
    return real


def test_reset_pin_with_a_sessions_file_held_for_a_moment_still_ends_every_session(app, env, monkeypatch):
    c, other = _two_devices(app)
    real = _flaky_unlink(monkeypatch, "sessions.json", 3)
    rc = auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=lambda s: None)
    monkeypatch.setattr(Path, "unlink", real)
    assert rc == 0
    assert c.post("/api/rules", json=RULE).status_code == 401 and other.post("/api/rules", json=RULE).status_code == 401


def test_reset_pin_that_cannot_end_the_sessions_changes_nothing_else_and_says_so(app, env, monkeypatch):
    c = owner(app)
    assert c.post("/api/auth/lan", json={"enabled": True}).status_code == 200
    monkeypatch.setattr(auth, "READ_RETRY_S", 0.2)
    real = _flaky_unlink(monkeypatch, "sessions.json", -1)
    out = []
    rc = auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append)
    monkeypatch.setattr(Path, "unlink", real)
    assert rc == 1
    assert "Done: nothing" in out[-1] and "end every session" in out[-1] and "the old PIN is still the PIN" in out[-1]
    assert auth.check_pin(current(app).cfg, PIN) and not auth.check_pin(current(app).cfg, NEW_PIN)


def test_the_lan_cap_holds_for_parallel_tries_from_many_addresses():
    t = auth.Throttle(clock=lambda: 0.0)
    assert sum(t.begin(f"192.0.2.{i}", False) == 0 for i in range(50)) == auth.LAN_FAILS
    assert t.begin("127.0.0.1", True) == 0                 # local tries are not part of the LAN cap


def test_an_ipv4_mapped_loopback_peer_is_local(app):
    owner(app)
    assert auth.is_loopback("::ffff:127.0.0.1") and not auth.is_loopback("::ffff:192.0.2.50")
    res = browser(app, ("::ffff:127.0.0.1", 50000)).get("/api/state")
    assert res.status_code == 200                          # a local read, no login needed
    assert browser(app, ("::ffff:192.0.2.50", 50000)).get("/api/state").status_code == 401


@pytest.mark.parametrize("base", ["- not a mapping\n", "site_name: [unclosed\n"], ids=["list", "not-yaml"])
def test_status_and_the_key_list_with_a_damaged_base_config_are_not_a_500(app, env, base):
    """status reads lan.enabled through the base config (503 to try again); the key list reads local.yaml only."""
    c = owner(app)
    made = c.post("/api/auth/keys", json={"name": "k", "scope": "read"}).json()
    (env / "t.yaml").write_text(base, encoding="utf-8")
    res = c.get("/api/auth/status")
    assert res.status_code == 503 and code(res) == "settings_busy"
    res = c.get("/api/auth/keys")
    assert res.status_code == 200 and [k["id"] for k in res.json()] == [made["id"]]


def test_no_session_is_valid_while_the_pin_file_is_gone(app, env):
    _, other = _two_devices(app)
    (state(env) / "pin.json").unlink()
    assert other.post("/api/rules", json=RULE).status_code == 401
    assert other.post("/api/auth/keys", json={"name": "x", "scope": "write"}).status_code == 401


def test_made_up_keys_do_not_read_the_settings_on_every_request(app, monkeypatch):
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "k", "scope": "write"}).json()
    reads = []
    real = auth.effective
    monkeypatch.setattr(auth, "effective", lambda cfg: reads.append(1) or real(cfg))
    lan = browser(app, LAN_PEER)
    for i in range(20):
        fake = f"sgk_{i:08x}_" + "A" * 43
        assert lan.get("/api/state", headers={"X-SayGuard-Key": fake}).status_code == 401
    assert len(reads) <= 1
    # and a revoke is still seen at the very next request
    assert lan.get("/api/state", headers={"X-SayGuard-Key": key["key"]}).status_code == 200
    assert c.delete(f"/api/auth/keys/{key['id']}").status_code == 200
    assert lan.get("/api/state", headers={"X-SayGuard-Key": key["key"]}).status_code == 401


def test_logging_in_again_ends_the_browsers_old_session(app):
    c = owner(app)
    old = c.cookies[COOKIE]
    assert c.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    assert c.cookies[COOKIE] != old
    stale = browser(app)
    stale.cookies.set(COOKIE, old)
    assert stale.post("/api/rules", json=RULE).status_code == 401
    assert c.post("/api/rules", json=RULE).status_code == 200


def test_lan_access_cannot_be_turned_on_with_a_damaged_pin_file(app, env):
    c = owner(app)
    (state(env) / "pin.json").write_text("not json", encoding="utf-8")
    res = c.post("/api/auth/lan", json={"enabled": True})
    assert res.status_code == 503 and code(res) == "pin_damaged"


@pytest.mark.parametrize("reply, expect", [
    ((5, "[SC] ControlService FAILED 5:\n\nAccess is denied.\n"), False),
    ((5, "[SC] OpenService 無法 5:\n\n存取被拒。\n"), False),   # a localized Windows
    ((1062, "[SC] ControlService FAILED 1062:\n\nThe service has not been started.\n"), True),
], ids=["not-admin", "not-admin-localized", "not-running"])
def test_sc_refusing_the_stop_answers_at_once(monkeypatch, reply, expect):
    """Judged by sc.exe's exit code (the Windows error number), not its words, which a localized Windows
    translates."""
    svc = auth.ServiceControl()
    calls = []
    monkeypatch.setattr(svc, "_sc", lambda *a: calls.append(a) or reply)
    t0 = time.monotonic()
    assert svc.stop(wait_s=60) is expect
    assert time.monotonic() - t0 < 5 and calls == [("stop", "sayguard")]


def test_who_does_not_show_its_token_or_key():
    w = auth.Who(local=False, addr="192.0.2.50", session="T" * 43, key="write", key_value="sgk_00000000_" + "K" * 43)
    assert "T" * 43 not in repr(w) and "K" * 43 not in repr(w)


# ====================================================================== found by the adversarial review, round 3
def test_a_pin_change_that_cannot_log_the_others_out_changes_nothing(app, env, monkeypatch):
    """The other sessions end first and the PIN is written last: if ending them fails, the old PIN stays."""
    c, other = _two_devices(app)
    real = auth._write_bytes_durably

    def no_sessions(path, data):
        if Path(path).name == "sessions.json":
            raise PermissionError(32, "The process cannot access the file because it is being used")
        return real(path, data)

    monkeypatch.setattr(auth, "_write_bytes_durably", no_sessions)
    res = c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN})
    monkeypatch.setattr(auth, "_write_bytes_durably", real)
    assert res.status_code == 503 and code(res) == "state_unwritable" and "current PIN" in res.text
    cfg = current(app).cfg
    assert auth.check_pin(cfg, PIN) and not auth.check_pin(cfg, NEW_PIN)
    # trying again with the current PIN works, and then the other device is logged out
    assert c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}).status_code == 200
    assert other.post("/api/rules", json=RULE).status_code == 401


def test_a_sessions_file_that_stays_held_does_not_queue_every_request(app, env, monkeypatch):
    """A failed read is held for FAILED_READ_HOLD_S: six requests at once (from the LAN, where who is asking
    matters) do not each wait READ_RETRY_S in turn behind one lock."""
    c, other = _two_devices(app)
    f = state(env) / "sessions.json"
    f.write_bytes(f.read_bytes() + b" ")
    monkeypatch.setattr(auth, "READ_RETRY_S", 1.0)
    monkeypatch.setattr(auth, "FAILED_READ_HOLD_S", 10.0)
    real = _flaky_reads(monkeypatch, "sessions.json", -1)
    codes_, t0 = [], time.monotonic()
    threads = [threading.Thread(target=lambda: codes_.append(other.get("/api/state").status_code)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    took = time.monotonic() - t0
    t1 = time.monotonic()
    late = other.get("/api/state").status_code   # right after a failed read: answered at once, no retry window
    late_took = time.monotonic() - t1
    monkeypatch.setattr(Path, "read_bytes", real)
    assert codes_ == [503] * 6 and late == 503
    assert took < 5.0, took                  # about one retry window (1 s), not six in a row (6 s)
    assert late_took < 0.9, late_took        # less than one retry window


def test_a_local_read_goes_on_while_the_sessions_file_is_held(app, env, monkeypatch):
    """The guard's dashboard at the PC (logged in, so it sends its cookie) keeps polling /api/state, which
    carries the alarms; only what needs to know who is asking answers 503."""
    c, other = _two_devices(app)
    f = state(env) / "sessions.json"
    f.write_bytes(f.read_bytes() + b" ")
    monkeypatch.setattr(auth, "READ_RETRY_S", 0.2)
    real = _flaky_reads(monkeypatch, "sessions.json", -1)
    reads = [c.get(p).status_code for p in ("/api/state", "/api/events", "/api/rules")]
    write = c.post("/api/rules", json=RULE)
    keys = c.get("/api/auth/keys")
    lan = other.get("/api/state")
    monkeypatch.setattr(Path, "read_bytes", real)
    assert reads == [200, 200, 200]
    assert write.status_code == 503 and keys.status_code == 503 and lan.status_code == 503


def test_the_serve_lock_is_retried_while_someone_looks_at_it(env, monkeypatch):
    """chiplock.holder() takes the lock for an instant: serve must not take that for another SayGuard."""
    from sayguard import chiplock
    real = chiplock._try_lock
    left = [2]

    def busy_twice(f):
        if left[0]:
            left[0] -= 1
            return False
        return real(f)

    monkeypatch.setattr(chiplock, "_try_lock", busy_twice)
    (env / "state-t").mkdir(exist_ok=True)
    f = auth.take_serve_lock(env / "state-t", what="sayguard serve")
    assert f is not None
    auth.release_serve_lock(f)


def test_reset_pin_says_what_stays_and_what_was_set_aside(app, env):
    c = owner(app)
    assert c.post("/api/auth/keys", json={"name": "webhook test", "scope": "write"}).status_code == 201
    out = []
    assert auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append) == 0
    assert any("1 API key stay valid (webhook test)" in line for line in out), out
    # a damaged local.yaml is set aside by the write that turns LAN off: said, not silent
    (state(env) / "local.yaml").write_text("cameras: [unclosed\n", encoding="utf-8")
    out = []
    assert auth.reset_pin_cli(str(write_config(env)), str(env), ask=answers(PIN, PIN), out=out.append) == 0
    assert any("set aside" in line and "camera list" in line for line in out), out


def test_websockets_from_the_lan_need_a_session(app):
    """No package has a WebSocket yet; one added later is not open to the LAN by default."""
    from starlette.routing import WebSocketRoute
    from starlette.websockets import WebSocketDisconnect

    async def echo(ws):
        await ws.accept()
        await ws.send_text("hi")
        await ws.close()

    app.router.routes.append(WebSocketRoute("/ws-test", echo))
    owner(app)
    # absolute URLs: TestClient would otherwise open ws://testserver (a host LocalGuard refuses, port 80)
    here = browser(app)
    with here.websocket_connect("ws://127.0.0.1:8000/ws-test") as ws:                  # local
        assert ws.receive_text() == "hi"
    lan = browser(app, LAN_PEER)
    with pytest.raises(WebSocketDisconnect) as e:
        with lan.websocket_connect("ws://192.0.2.10:8000/ws-test") as ws:
            ws.receive_text()
    assert e.value.code == 1008
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    with lan.websocket_connect("ws://192.0.2.10:8000/ws-test") as ws:                  # logged in
        assert ws.receive_text() == "hi"


def test_a_websocket_from_another_site_is_refused_even_locally(app):
    """Browsers apply no same-origin rule to WebSockets and LocalGuard checks http only: a page of another site
    (or a DNS-rebound name) must not open one through the owner's browser."""
    from starlette.routing import WebSocketRoute
    from starlette.websockets import WebSocketDisconnect

    async def echo(ws):
        await ws.accept()
        await ws.send_text("hi")
        await ws.close()

    app.router.routes.append(WebSocketRoute("/ws-test", echo))
    here = browser(app)
    for url, headers in (("ws://127.0.0.1:8000/ws-test", {"Origin": "http://evil.example"}),
                         ("ws://evil.example:8000/ws-test", {}),
                         ("ws://127.0.0.1:8000/ws-test", {"Origin": "null"})):
        with pytest.raises(WebSocketDisconnect) as e:
            with here.websocket_connect(url, headers=headers) as ws:
                ws.receive_text()
        assert e.value.code == 1008, (url, headers)
    with here.websocket_connect("ws://127.0.0.1:8000/ws-test", headers={"Origin": "http://127.0.0.1:8000"}) as ws:
        assert ws.receive_text() == "hi"


def test_a_429_for_tries_still_being_checked_says_seconds_not_minutes():
    """Its own code ("busy"), so the dashboard never confuses it with the last minute of a real lock."""
    res = auth._locked_error(auth.Busy(auth.BUSY_RETRY_S))
    assert res.headers["Retry-After"] == "2" and res.detail["code"] == "busy" and "few seconds" in res.detail["message"]
    assert auth._locked_error(300).detail == {"code": "locked", "message": "Too many wrong PINs. Try again in about 5 minutes."}
    end = auth._locked_error(30.0)               # the last half minute of a real lock is still "locked"
    assert end.detail["code"] == "locked" and "less than a minute" in end.detail["message"]


# ====================================================================== found by the adversarial review, round 4
def test_a_logout_that_cannot_be_saved_still_logs_this_browser_out_and_says_so(app, monkeypatch):
    c = owner(app)
    token = c.cookies[COOKIE]
    real = auth._write_bytes_durably

    def no_sessions(path, data):
        if Path(path).name == "sessions.json":
            raise OSError(28, "No space left on device")
        return real(path, data)

    monkeypatch.setattr(auth, "_write_bytes_durably", no_sessions)
    res = c.post("/api/auth/logout")
    monkeypatch.setattr(auth, "_write_bytes_durably", real)
    assert res.status_code == 503 and code(res) == "state_unwritable" and "copy of the cookie" in res.text
    assert f"{COOKIE}=" in res.headers["set-cookie"] and COOKIE not in c.cookies        # this browser forgot it
    assert c.post("/api/rules", json=RULE).status_code == 401
    copy = browser(app)
    copy.cookies.set(COOKIE, token)                         # as the message says: a copy still works
    assert copy.post("/api/rules", json=RULE).status_code == 200


def test_the_stream_endpoint_ends_an_open_stream_after_logout(app, monkeypatch):
    """The real /stream/{cam_id} route, from the LAN with a session: it stays open while logged in and ends
    within STREAM_RECHECK_S of the logout (the endpoint passes access_check to mjpeg)."""
    monkeypatch.setattr(auth, "STREAM_RECHECK_S", 0.1)
    c = owner(app)
    lan = browser(app, LAN_PEER)
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    viewer = browser(app, LAN_PEER)
    viewer.cookies.set(COOKIE, lan.cookies[COOKIE])
    done = threading.Event()
    result = {}

    def watch():                             # TestClient returns once the response has ended
        result["status"] = viewer.get("/stream/cam01").status_code
        done.set()

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        assert not done.wait(1.0)            # logged in: still streaming
        assert lan.post("/api/auth/logout").status_code == 200
        assert done.wait(10), "the stream did not end after the logout"
        assert result["status"] == 200
    finally:
        if not done.is_set():                # end it anyway, so the test run does not hang
            c.delete("/api/cameras/cam01")
            done.wait(10)


def test_two_key_headers_count_as_a_bad_key(app):
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "k", "scope": "write"}).json()["key"]
    lan = browser(app, LAN_PEER)
    junk = "sgk_00000000_" + "A" * 43
    for pair in ([junk, key], [key, junk], [key, key]):
        res = lan.post("/api/rules", json=RULE, headers=[("X-SayGuard-Key", v) for v in pair])
        assert res.status_code == 401 and code(res) == "bad_key", pair
    assert lan.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": key}).status_code == 200


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/setup", "/api/auth/logout"])
def test_the_open_auth_endpoints_take_no_big_body(app, path):
    owner(app)
    lan = browser(app, LAN_PEER)
    res = lan.post(path, content=b"{" + b" " * (auth.MAX_OPEN_BODY + 10) + b"}",
                   headers={"Content-Type": "application/json"})
    assert res.status_code == 413 and code(res) == "too_large"

    def chunks():
        yield b'{"pin": "'
        yield b'246813"}'

    res = lan.post(path, content=chunks(), headers={"Content-Type": "application/json"})    # chunked
    assert res.status_code == 413
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200                 # a normal one


def test_an_empty_host_is_every_address(env):
    cfg, _ = load_and_build(write_config(env))
    with pytest.raises(auth.HostRefused, match="0.0.0.0"):
        auth.bind_host("", cfg)
    auth.write_pin(cfg, PIN)
    assert auth.bind_host("", cfg) == "0.0.0.0" and auth.bind_host("  ", cfg) == "0.0.0.0"


# ====================================================================== found by the adversarial review, round 5
def _disk_full_for_settings(monkeypatch):
    from sayguard import config as config_mod
    real = config_mod._write_bytes_durably

    def full(path, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(config_mod, "_write_bytes_durably", full)
    return lambda: monkeypatch.setattr(config_mod, "_write_bytes_durably", real)


def test_a_full_disk_on_key_and_lan_writes_is_a_503_not_a_500(app, monkeypatch):
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "k", "scope": "write"}).json()
    restore = _disk_full_for_settings(monkeypatch)       # restored by hand: undo() would drop SAYGUARD_WORK
    try:
        for res in (c.post("/api/auth/keys", json={"name": "x", "scope": "read"}),
                    c.delete(f"/api/auth/keys/{key['id']}"),
                    c.post("/api/auth/lan", json={"enabled": True})):
            assert res.status_code == 503 and code(res) == "state_unwritable", res.text
    finally:
        restore()
    assert [k["id"] for k in c.get("/api/auth/keys").json()] == [key["id"]]        # nothing changed


def test_reset_pin_starts_the_service_again_even_when_the_stop_is_interrupted(env, monkeypatch):
    path = str(used_config(env))
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)

    class Interrupted(FakeService):
        def stop(self, wait_s=120.0):
            self.calls.append("stop")
            raise KeyboardInterrupt

    svc = Interrupted()
    with pytest.raises(KeyboardInterrupt):
        auth.reset_pin_cli(path, str(env), ask=answers(PIN, PIN), out=lambda s: None, service=svc)
    assert svc.calls == ["stop", "start"]


def test_starting_again_waits_for_a_service_that_is_still_stopping(monkeypatch):
    svc = auth.ServiceControl()
    replies = iter([(0, "        STATE              : 3  STOP_PENDING \n"),
                    (0, "        STATE              : 3  STOP_PENDING \n"),
                    (0, "        STATE              : 1  STOPPED \n"),
                    (0, ""),
                    (0, "        STATE              : 2  START_PENDING \n")])
    calls = []
    monkeypatch.setattr(svc, "_sc", lambda *a: calls.append(a) or next(replies))
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    assert svc.start(wait_s=60) is True
    assert calls == [("query", "sayguard")] * 3 + [("start", "sayguard"), ("query", "sayguard")]


def test_reset_pin_says_when_the_service_did_not_start_again(env, monkeypatch):
    """ServiceControl.start reports whether the service came back; reset-pin says so when it did not."""
    svc = auth.ServiceControl()
    monkeypatch.setattr(svc, "_sc", lambda *a: (1053, "") if a[0] == "start" else
                        (0, "        STATE              : 1  STOPPED \n"))
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    assert svc.start(wait_s=0.05) is False

    class NoStart(FakeService):
        def start(self):
            self.calls.append("start")
            return False

    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    out = []
    assert auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(PIN, PIN), out=out.append,
                              service=NoStart()) == 0
    assert "did not start again" in out[-1]


def test_serve_with_a_lock_file_that_cannot_be_opened_exits_2(env, monkeypatch, capsys):
    from sayguard import __main__ as main_mod

    def cannot(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(auth, "take_serve_lock", cannot)
    monkeypatch.setitem(sys.modules, "uvicorn", types.ModuleType("uvicorn"))   # CI installs no uvicorn
    monkeypatch.setattr(sys, "argv", ["sayguard", "serve", "--config", str(write_config(env))])
    with pytest.raises(SystemExit) as e:
        main_mod.main()
    assert e.value.code == 2 and "serve.lock" in capsys.readouterr().err


def test_sc_waits_longer_for_a_stop_than_the_service_manager_gives_the_service(monkeypatch):
    """The service manager answers 1053 when the service has not taken a stop in 30 s; sc.exe gets 60 s for a
    stop, so that 1053 arrives instead of sc.exe being killed.  Every other call keeps 30 s."""
    seen = []

    def run(cmd, **k):
        seen.append((cmd[1], k["timeout"]))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(auth.ServiceControl, "_sc", _REAL_SC)
    monkeypatch.setattr(auth.subprocess, "run", run)
    svc = auth.ServiceControl()
    for op in ("stop", "query", "start"):
        assert svc._sc(op, "sayguard") == (0, "")
    assert seen == [("stop", 60), ("query", 30), ("start", 30)]


@pytest.mark.parametrize("error, code", [
    (subprocess.TimeoutExpired("sc.exe", 30), -2),      # killed after 30 s: what it was sending may still arrive
    (FileNotFoundError(2, "No such file"), -1),         # could not be run at all
    (PermissionError(13, "Permission denied"), -1),
], ids=["hangs", "missing", "not-allowed"])
def test_sc_that_cannot_run_or_hangs_answers_soft_and_tells_which(monkeypatch, error, code):
    def boom(*a, **k):
        raise error

    monkeypatch.setattr(auth.ServiceControl, "_sc", _REAL_SC)
    monkeypatch.setattr(auth.subprocess, "run", boom)
    svc = auth.ServiceControl()
    assert svc._sc("query", "sayguard") == (code, "")
    assert svc.running() is False and svc.stop(wait_s=1) is False and svc.code == code
    assert (code in auth.ServiceControl.NOT_SENT) is (code == -1)


def test_a_deeply_nested_local_yaml_is_a_503_not_a_500(app, env):
    c = owner(app)
    key = c.post("/api/auth/keys", json={"name": "k", "scope": "write"}).json()["key"]
    (state(env) / "local.yaml").write_text("a: " + "[" * 5000 + "]" * 5000 + "\n", encoding="utf-8")
    res = browser(app, LAN_PEER).get("/api/state", headers={"X-SayGuard-Key": key})
    assert res.status_code == 503 and code(res) == "settings_busy"
    assert c.get("/api/auth/status").status_code == 503


def test_a_first_pin_saved_without_a_login_says_so(app, env, monkeypatch):
    real = auth._write_bytes_durably

    def no_sessions(path, data):
        if Path(path).name == "sessions.json":
            raise OSError(28, "No space left on device")
        return real(path, data)

    monkeypatch.setattr(auth, "_write_bytes_durably", no_sessions)
    res = browser(app).post("/api/auth/setup", json={"pin": PIN})
    monkeypatch.setattr(auth, "_write_bytes_durably", real)
    assert res.status_code == 503 and "The PIN was set" in res.json()["detail"]["message"]
    assert browser(app).get("/api/auth/status").json()["has_pin"] is True
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200


def test_lan_access_can_always_be_turned_off(app, env):
    c = owner(app)
    assert c.post("/api/auth/lan", json={"enabled": True}).status_code == 200
    (state(env) / "pin.json").write_text("not json", encoding="utf-8")
    assert c.post("/api/auth/lan", json={"enabled": True}).status_code == 503
    res = c.post("/api/auth/lan", json={"enabled": False})
    assert res.status_code == 200 and read_local(current(app).cfg)["lan"]["enabled"] is False


def test_a_lan_peer_cannot_pass_for_local_with_headers(app):
    """"Local" is the TCP peer only: Host: 127.0.0.1 and X-Forwarded-For from a LAN peer change nothing."""
    lan = TestClient(app, base_url="http://127.0.0.1:8000", client=LAN_PEER,
                     headers={"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1", "Forwarded": "for=127.0.0.1"})
    res = lan.post("/api/auth/setup", json={"pin": PIN})
    assert res.status_code == 403 and code(res) == "local_only"
    assert lan.get("/api/state").status_code == 401


# ====================================================================== limits the earlier tests did not pin down
def test_a_lan_pause_is_a_lock_that_says_how_long_not_busy(app):
    owner(app)
    app.state.auth_throttle = auth.Throttle(clock=lambda: 0.0)
    for i in range(auth.LAN_FAILS):                   # 4 failures each from 5 addresses: none locked alone
        peer = (f"192.0.2.{100 + i // 4}", 50000)
        assert browser(app, peer).post("/api/auth/login", json={"pin": "111111"}).status_code == 403
    res = browser(app, ("192.0.2.200", 50000)).post("/api/auth/login", json={"pin": PIN})
    assert res.status_code == 429 and code(res) == "locked"
    assert int(res.headers["Retry-After"]) == auth.LAN_PAUSE_S


def _lan_failures(t: auth.Throttle, n: int, first: int = 0) -> None:
    for i in range(first, first + n):                 # one failure each from n addresses
        addr = f"198.51.100.{i}"
        assert t.begin(addr, False) == 0
        t.end(addr, False, False)


@pytest.mark.parametrize("later, paused", [(auth.LAN_WINDOW_S - 1, True), (auth.LAN_WINDOW_S, False)],
                         ids=["inside-the-window", "after-the-window"])
def test_the_lan_window_slides(later, paused):
    clock = [0.0]
    t = auth.Throttle(clock=lambda: clock[0])
    _lan_failures(t, auth.LAN_FAILS - 1)
    clock[0] = later
    _lan_failures(t, 1, first=200)
    wait = t.begin("198.51.100.250", False)
    assert (wait == auth.LAN_PAUSE_S) if paused else (wait == 0)


@pytest.mark.parametrize("later, locked", [(auth.FAIL_MEMORY_S - 1, True), (auth.FAIL_MEMORY_S, False)],
                         ids=["still-remembered", "forgotten"])
def test_an_address_forgets_its_failures_after_a_while(later, locked):
    clock = [0.0]
    t = auth.Throttle(clock=lambda: clock[0])
    addr = "192.0.2.9"
    for _ in range(auth.FAILS_PER_ADDRESS - 1):
        assert t.begin(addr, False) == 0
        t.end(addr, False, False)
    clock[0] = later
    assert t.begin(addr, False) == 0
    t.end(addr, False, False)
    wait = t.begin(addr, False)
    assert (wait == auth.ADDRESS_LOCK_S and not isinstance(wait, auth.Busy)) if locked else (wait == 0)


def test_past_the_session_cap_a_new_login_still_works(app, env):
    """MAX_SESSIONS keeps the newest: a login when the file is full must not be the one dropped."""
    owner(app)
    cfg = current(app).cfg
    f = auth._sessions_file(cfg)
    soon = time.time() + 3600
    auth._save_sessions(f, {f"{i:064x}": soon + i for i in range(auth.MAX_SESSIONS)})
    lan = browser(app, LAN_PEER)
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    kept = auth._load_sessions(f)
    assert len(kept) == auth.MAX_SESSIONS
    assert f"{0:064x}" not in kept                    # the one that expires first went
    assert lan.get("/api/state").status_code == 200   # and the new login is valid


def test_there_is_a_cap_on_api_keys(app):
    c = owner(app)
    made = auth.MAX_KEYS
    for i in range(made):
        assert c.post("/api/auth/keys", json={"name": f"k{i}", "scope": "read"}).status_code == 201
    res = c.post("/api/auth/keys", json={"name": "one too many", "scope": "read"})
    assert res.status_code == 409 and code(res) == "too_many_keys"
    assert len(c.get("/api/auth/keys").json()) == made


@pytest.mark.parametrize("name", ["   ", "a\nb", "a\tb", "x\x7fy", "a\x85b", "a b", "a b", "a​b",
                                  "a‮b"],
                         ids=["blank", "newline", "tab", "DEL", "C1-NEL", "line-sep", "para-sep", "zero-width",
                              "right-to-left"])
def test_key_names_with_control_or_format_characters_are_refused(app, name):
    c = owner(app)
    res = c.post("/api/auth/keys", json={"name": name, "scope": "read"})
    assert res.status_code == 400 and code(res) == "bad_name"
    assert c.get("/api/auth/keys").json() == []


def test_a_key_name_in_any_language_is_fine(app):
    c = owner(app)
    res = c.post("/api/auth/keys", json={"name": "倉庫 NVR-2 (Zoë)", "scope": "read"})
    assert res.status_code == 201 and res.json()["name"] == "倉庫 NVR-2 (Zoë)"


@pytest.mark.parametrize("stdout, public", [
    ("Private,Public\n", True), ("Public", True), ("DomainAuthenticated , Public\r\n", True),
    ("Private,DomainAuthenticated\n", False), ("", False), ("NotPublic,Publicly\n", False),
])
def test_the_network_profile_is_read_from_powershell(monkeypatch, stdout, public):
    monkeypatch.setattr(auth, "_net", {"public": not public, "checked": -1e9, "running": True})
    monkeypatch.setattr(auth.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=stdout, returncode=0))
    auth._check_public_network()
    assert auth._net["public"] is public and auth._net["running"] is False


def test_a_network_profile_that_cannot_be_read_is_not_public(monkeypatch):
    def fails(*a, **k):
        raise auth.subprocess.TimeoutExpired("powershell", 20)

    monkeypatch.setattr(auth, "_net", {"public": True, "checked": -1e9, "running": True})
    monkeypatch.setattr(auth.subprocess, "run", fails)
    auth._check_public_network()
    assert auth._net["public"] is False and auth._net["running"] is False


def test_a_pin_or_sessions_file_held_by_another_program_is_retried_then_a_503(app, env, monkeypatch):
    """On Windows os.replace fails while a scanner or indexer holds the file: it is retried, then refused
    with 503, no temporary file is left, and nothing changes (only os.replace is replaced here)."""
    from sayguard import config as config_mod

    c = owner(app)
    held: set[str] = set()
    calls: list[str] = []
    real_replace = config_mod.os.replace

    def replace(src, dst):
        if Path(dst).name in held:
            calls.append(Path(dst).name)
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(config_mod.os, "replace", replace)
    monkeypatch.setattr(config_mod, "REPLACE_RETRY_S", 0.3)
    before = (state(env) / "pin.json").read_bytes()

    held = {"pin.json"}
    res = c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN})
    assert res.status_code == 503 and code(res) == "state_unwritable"
    assert calls.count("pin.json") > 1                          # retried, not given up at once
    assert (state(env) / "pin.json").read_bytes() == before
    assert not [p.name for p in state(env).iterdir() if ".tmp-" in p.name]

    held, calls[:] = {"sessions.json"}, []
    lan = browser(app, LAN_PEER)
    res = lan.post("/api/auth/login", json={"pin": PIN})
    assert res.status_code == 503 and code(res) == "state_unwritable"
    assert calls.count("sessions.json") > 1
    assert COOKIE not in lan.cookies
    assert not [p.name for p in state(env).iterdir() if ".tmp-" in p.name]

    held = set()
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200    # the old PIN is still the PIN


# ====================================================================== round 8 of the adversarial review
def test_reset_pin_refuses_a_work_folder_with_no_sayguard_data(env, monkeypatch):
    """A mistyped --work must not make a new state folder, ask for a PIN, stop the service or say "reset"."""
    path = str(used_config(env))                      # the real state folder has a PIN
    before = (state(env) / "pin.json").read_bytes()
    wrong = env / "typo"
    wrong.mkdir()
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    svc = FakeService()
    asked, out = [], []
    rc = auth.reset_pin_cli(path, str(wrong), ask=lambda prompt: asked.append(prompt) or NEW_PIN,
                            out=out.append, service=svc)
    assert rc == 2 and asked == [] and svc.calls == []
    assert "check --work" in out[-1] and "Nothing was changed" in out[-1]
    assert list(wrong.iterdir()) == []                # no state folder made in the wrong place
    assert (state(env) / "pin.json").read_bytes() == before


def test_reset_pin_goes_on_with_settings_but_no_pin_file(env):
    """local.yaml is there (SayGuard ran and saved settings) but pin.json is not: that folder is real."""
    path = write_config(env)
    state(env).mkdir()
    (state(env) / "local.yaml").write_text("{}\n", encoding="utf-8")
    assert auth.reset_pin_cli(str(path), str(env), ask=answers(NEW_PIN, NEW_PIN), out=lambda s: None) == 0
    cfg = read_base({"_path": str(path)})
    cfg["_path"] = str(path)
    assert auth.check_pin(cfg, NEW_PIN)


def test_a_file_that_cannot_be_looked_at_counts_as_present(tmp_path):
    class Denied:
        def stat(self):
            raise PermissionError(13, "Permission denied")

    assert auth._present(tmp_path / "pin.json") is False
    (tmp_path / "pin.json").write_text("{}", encoding="utf-8")
    assert auth._present(tmp_path / "pin.json") is True
    assert auth._present(Denied()) is True            # there, but cannot be looked at: not "no data"


@pytest.mark.parametrize("bad", ["éé", "Ａ" * 64, "x" * 64, ""], ids=["non-ascii", "wide", "not-hex", "empty"])
def test_a_hand_edited_key_hash_never_matches_and_is_not_a_500(app, env, bad):
    c = owner(app)
    made = c.post("/api/auth/keys", json={"name": "script", "scope": "write"}).json()
    lf = state(env) / "local.yaml"
    data = yaml.safe_load(lf.read_text(encoding="utf-8"))
    data["auth"]["api_keys"][0]["sha256"] = bad
    lf.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    res = browser(app, LAN_PEER).post("/api/rules", json=RULE, headers={"X-SayGuard-Key": made["key"]})
    assert res.status_code == 401 and code(res) == "bad_key"


def test_a_first_pin_whose_login_cannot_read_the_sessions_file_says_so(app, monkeypatch):
    def unreadable(f):
        raise PermissionError(13, "held by another program")

    real = auth._load_sessions
    monkeypatch.setattr(auth, "_load_sessions", unreadable)
    res = browser(app).post("/api/auth/setup", json={"pin": PIN})
    monkeypatch.setattr(auth, "_load_sessions", real)
    assert res.status_code == 503 and code(res) == "settings_busy" and res.headers["Retry-After"] == "2"
    assert "log in with the new PIN" in res.json()["detail"]["message"]
    assert auth.has_pin(current(app).cfg)
    assert browser(app).post("/api/auth/login", json={"pin": PIN}).status_code == 200


# ====================================================================== round 9 of the adversarial review
@pytest.mark.parametrize("call", ["create", "revoke", "lan-on", "lan-off"])
def test_key_and_lan_writes_on_a_deeply_nested_local_yaml_are_a_503_not_a_500(app, env, call):
    """PyYAML raises RecursionError on very deep nesting, and config does not set such a file aside: the writes
    must not 500, and nothing is written over the file."""
    c = owner(app)
    made = c.post("/api/auth/keys", json={"name": "k", "scope": "write"}).json()
    lf = state(env) / "local.yaml"
    deep = "a: " + "[" * 5000 + "]" * 5000 + "\n"
    lf.write_text(deep, encoding="utf-8")
    send = {"create": lambda: c.post("/api/auth/keys", json={"name": "k2", "scope": "read"}),
            "revoke": lambda: c.delete(f"/api/auth/keys/{made['id']}"),
            "lan-on": lambda: c.post("/api/auth/lan", json={"enabled": True}),
            "lan-off": lambda: c.post("/api/auth/lan", json={"enabled": False})}[call]
    res = send()
    assert res.status_code == 503 and code(res) == "settings_busy" and res.headers.get("Retry-After") == "2"
    assert lf.read_text(encoding="utf-8") == deep


def _pin_file_lost_after_every_first_read(monkeypatch):
    """load_pin_record answers the first of each pair of reads and fails the second: the usability check
    passes, then the file cannot be read for the check itself."""
    real = auth.load_pin_record
    calls = []

    def flaky(cfg):
        calls.append(1)
        if len(calls) % 2 == 0:
            raise ValueError("the PIN file pin.json cannot be read (PermissionError)")
        return real(cfg)

    monkeypatch.setattr(auth, "load_pin_record", flaky)
    return real


def test_a_pin_file_lost_during_a_login_is_not_a_wrong_pin(app, monkeypatch):
    owner(app)
    app.state.auth_throttle = auth.Throttle(clock=lambda: 0.0)
    real = _pin_file_lost_after_every_first_read(monkeypatch)
    lan = browser(app, LAN_PEER)
    for _ in range(auth.FAILS_PER_ADDRESS + 1):
        res = lan.post("/api/auth/login", json={"pin": "111111"})
        assert res.status_code == 503 and code(res) == "pin_damaged"
        assert "try again" in res.json()["detail"]["message"]
    monkeypatch.setattr(auth, "load_pin_record", real)
    assert lan.post("/api/auth/login", json={"pin": PIN}).status_code == 200      # never counted: not locked


def test_a_pin_file_lost_during_a_pin_change_is_not_a_wrong_pin(app, monkeypatch):
    c = owner(app)
    app.state.auth_throttle = auth.Throttle(clock=lambda: 0.0)
    real = _pin_file_lost_after_every_first_read(monkeypatch)
    for _ in range(auth.FAILS_PER_ADDRESS + 1):
        res = c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": "111111"})
        assert res.status_code == 503 and code(res) == "pin_damaged"
    monkeypatch.setattr(auth, "load_pin_record", real)
    assert c.post("/api/auth/setup", json={"pin": NEW_PIN, "old_pin": PIN}).status_code == 200


def test_check_pin_tells_an_unreadable_file_from_a_wrong_pin(app, monkeypatch):
    owner(app)
    cfg = current(app).cfg
    assert auth.check_pin(cfg, PIN) is True and auth.check_pin(cfg, "111111") is False
    monkeypatch.setattr(auth, "load_pin_record", lambda c: (_ for _ in ()).throw(ValueError("cannot be read")))
    assert auth.check_pin(cfg, PIN) is None


# ====================================================================== the lead's first review of PR #82
BASE_KEY = "sgk_0123abcd_" + "B" * 43


def _base_key_entry() -> dict:
    return {"id": "0123abcd", "name": "written into the config file", "scope": "write",
            "sha256": hashlib.sha256(BASE_KEY.encode("ascii")).hexdigest(), "created": "2026-11-17T00:00:00Z"}


def _warnings_about_base_keys(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "sayguard.auth" and "auth.api_keys" in r.getMessage()]


def test_api_keys_in_the_base_config_are_not_used_and_a_warning_says_so(env, caplog):
    """Keys are made in the dashboard and read only from local.yaml: a key written into the base config is
    refused and not listed, SayGuard starts with a warning, and dashboard keys work and can be revoked."""
    with caplog.at_level(logging.WARNING, logger="sayguard.auth"):
        _, pipe = load_and_build(write_config(env, auth={"api_keys": [_base_key_entry()]}))
        a = create_app(pipe)
    try:
        said = _warnings_about_base_keys(caplog)
        assert len(said) == 1 and "not used" in said[0] and "dashboard" in said[0]
        c = owner(a)
        lan = browser(a, LAN_PEER)
        assert c.get("/api/auth/keys").json() == []
        res = lan.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": BASE_KEY})
        assert res.status_code == 401 and code(res) == "bad_key"
        made = c.post("/api/auth/keys", json={"name": "dashboard", "scope": "write"}).json()
        assert [k["id"] for k in c.get("/api/auth/keys").json()] == [made["id"]]
        assert lan.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": made["key"]}).status_code == 200
        assert lan.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": BASE_KEY}).status_code == 401
        assert c.delete(f"/api/auth/keys/{made['id']}").status_code == 200
        res = lan.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": made["key"]})
        assert res.status_code == 401 and code(res) == "bad_key"
        assert c.delete("/api/auth/keys/0123abcd").status_code == 404      # nothing to revoke in the base config
    finally:
        cameras.stop_current(a, wait_s=1)


def test_no_warning_without_keys_in_the_base_config(env, caplog):
    with caplog.at_level(logging.WARNING, logger="sayguard.auth"):
        _, pipe = load_and_build(write_config(env))
        a = create_app(pipe)
    cameras.stop_current(a, wait_s=1)
    assert _warnings_about_base_keys(caplog) == []


# ====================================================================== B5 follow-up (the lead's review of #82, round 2)
def _start(env, caplog, **changes):
    """create_app on write_config(env, **changes), with its warnings in caplog; stopped again at once."""
    with caplog.at_level(logging.WARNING, logger="sayguard.auth"):
        _, pipe = load_and_build(write_config(env, **changes))
        a = create_app(pipe)
    cameras.stop_current(a, wait_s=1)


@pytest.mark.parametrize("written", [
    [BASE_KEY],                                     # the keys themselves, not entries
    {"0123abcd": _base_key_entry()},                # a mapping
    BASE_KEY,                                       # a string
    False, 0, True,                                 # not empty either, and not used
], ids=["strings", "mapping", "string", "false", "zero", "true"])
def test_anything_under_api_keys_in_the_base_config_is_warned_about(env, caplog, written):
    _start(env, caplog, auth={"api_keys": written})
    said = _warnings_about_base_keys(caplog)
    assert len(said) == 1 and "not used" in said[0] and "dashboard" in said[0], said


@pytest.mark.parametrize("written", [[], {}, "", None], ids=["list", "mapping", "string", "null"])
def test_an_empty_api_keys_in_the_base_config_is_not_warned_about(env, caplog, written):
    _start(env, caplog, auth={"api_keys": written})
    assert _warnings_about_base_keys(caplog) == []


def test_the_base_key_warning_of_a_config_without_login_says_no_keys_are_checked(env, caplog):
    _start(env, caplog, local_file=None, auth={"api_keys": [_base_key_entry()]})
    said = _warnings_about_base_keys(caplog)
    assert len(said) == 1 and "no login" in said[0] and "dashboard" not in said[0], said


def test_keys_made_in_the_dashboard_give_no_warning_at_the_next_start(env, caplog):
    """The warning reads the base config only: keys in local.yaml (merged into the running cfg) are the
    normal place."""
    path = write_config(env)
    _, pipe = load_and_build(path)
    a = create_app(pipe)
    try:
        assert owner(a).post("/api/auth/keys", json={"name": "k", "scope": "read"}).status_code == 201
    finally:
        cameras.stop_current(a, wait_s=1)
    with caplog.at_level(logging.WARNING, logger="sayguard.auth"):
        cfg, pipe = load_and_build(path)
        assert cfg["auth"]["api_keys"]          # the merged cfg has them
        a = create_app(pipe)
    cameras.stop_current(a, wait_s=1)
    assert _warnings_about_base_keys(caplog) == []


def test_the_base_key_warning_is_given_once_however_often_keys_are_read(env, caplog):
    """Once at start: requests with keys, a new key and a revoke (each makes api_keys read local.yaml again)
    add no second warning."""
    with caplog.at_level(logging.WARNING, logger="sayguard.auth"):
        _, pipe = load_and_build(write_config(env, auth={"api_keys": [_base_key_entry()]}))
        a = create_app(pipe)
        try:
            c = owner(a)
            lan = browser(a, LAN_PEER)
            assert lan.get("/api/state", headers={"X-SayGuard-Key": BASE_KEY}).status_code == 401
            made = c.post("/api/auth/keys", json={"name": "k", "scope": "read"}).json()
            assert lan.get("/api/state", headers={"X-SayGuard-Key": made["key"]}).status_code == 200
            assert c.delete(f"/api/auth/keys/{made['id']}").status_code == 200
            assert lan.get("/api/state", headers={"X-SayGuard-Key": made["key"]}).status_code == 401
            assert c.get("/api/auth/keys").json() == []
        finally:
            cameras.stop_current(a, wait_s=1)
    assert len(_warnings_about_base_keys(caplog)) == 1


def test_reset_pin_does_not_say_it_starts_a_service_whose_stop_was_refused(env, monkeypatch):
    """sc refusing the stop (not an administrator prompt) leaves the service running: nothing to start."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)

    class Refused(FakeService):
        def stop(self, wait_s=120.0):
            self.calls.append("stop")
            self.code = auth.ServiceControl.ACCESS_DENIED
            return False                        # is_running stays True

    svc = Refused()
    out = []
    assert auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                              service=svc) == 1
    assert svc.calls == ["stop"], svc.calls
    assert "administrator prompt" in out[-1] and not any("Starting" in s for s in out), out


def test_reset_pin_starts_again_a_service_that_was_still_stopping(env, monkeypatch):
    """A stop that sc took but that did not finish in time: the service may stop later, so it is started."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)

    class StillStopping(FakeService):
        def stop(self, wait_s=120.0):
            self.calls.append("stop")
            return False                        # sent, not refused: STOP_PENDING when the wait ran out

    svc = StillStopping()
    out = []
    assert auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                              service=svc) == 1
    assert svc.calls == ["stop", "start"] and "Starting the SayGuard service again ..." in out, out


SC_RUNNING = (0, "SERVICE_NAME: sayguard\n        STATE              : 4  RUNNING \n")
SC_START_PENDING = (0, "SERVICE_NAME: sayguard\n        STATE              : 2  START_PENDING \n")
SC_DENIED = (5, "[SC] ControlService FAILED 5:\n\nAccess is denied.\n")
SC_NO_ANSWER = (1053, "[SC] ControlService FAILED 1053:\n\nThe service did not respond in a timely fashion.\n")


@pytest.mark.parametrize("first, stop, later, started", [
    (SC_RUNNING, SC_DENIED, SC_RUNNING, False),
    (SC_START_PENDING, SC_DENIED, SC_START_PENDING, False),     # refused while it is still starting
    (SC_RUNNING, SC_DENIED, (-1, ""), False),                   # refused, then sc.exe cannot run any more
    (SC_RUNNING, (-2, ""), SC_RUNNING, True),                   # sc.exe killed after 60 s: the stop may arrive
    (SC_RUNNING, (-1, ""), SC_RUNNING, False),                  # sc.exe could not be run: nothing was sent
    (SC_RUNNING, SC_NO_ANSWER, SC_RUNNING, True),               # 1053: sent, the service did not answer in time
], ids=["refused", "refused-while-starting", "refused-then-no-sc", "sc-killed", "no-sc", "no-answer"])
def test_reset_pin_with_the_real_service_control_starts_again_only_if_the_stop_may_have_been_sent(
        env, monkeypatch, first, stop, later, started):
    """The real ServiceControl, sc.exe faked.  Whether the service is started again follows why the stop failed,
    not what a later query says: a stop that was never sent (5, sc.exe not run) leaves the service alone."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    svc = auth.ServiceControl()
    calls = []

    def sc(*a):
        calls.append(a)
        if a[0] == "stop":
            return stop
        if a[0] == "start":
            return (0, "")
        return first if len(calls) == 1 else later

    monkeypatch.setattr(svc, "_sc", sc)
    path = used_config(env)
    out = []
    assert auth.reset_pin_cli(str(path), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append, service=svc) == 1
    if started:
        assert ("start", "sayguard") in calls, calls
    else:
        assert calls == [("query", "sayguard"), ("stop", "sayguard")], calls      # no second query either
    assert ("Starting the SayGuard service again ..." in out) is started, out
    assert not any("did not start again" in s for s in out), out
    cfg = read_base({"_path": str(path)})
    cfg["_path"] = str(path)
    assert auth.check_pin(cfg, PIN) is True and auth.check_pin(cfg, NEW_PIN) is False


@pytest.mark.parametrize("reply, not_sent", [
    (SC_DENIED, True),
    ((5, "[SC] OpenService 無法 5:\n\n存取被拒。\n"), True),       # a localized Windows: the code is the same
    ((-2, ""), False),
    ((-1, ""), True),
    (SC_NO_ANSWER, False),
    ((1062, "[SC] ControlService FAILED 1062:\n\nThe service has not been started.\n"), False),   # handled apart
], ids=["denied", "denied-localized", "sc-killed", "no-sc", "no-answer", "not-running"])
def test_stop_keeps_sc_s_exit_code(monkeypatch, reply, not_sent):
    svc = auth.ServiceControl()
    monkeypatch.setattr(svc, "_sc", lambda *a: reply)
    assert svc.stop(wait_s=1) is (reply[0] == 1062)
    assert svc.code == reply[0] and (svc.code in auth.ServiceControl.NOT_SENT) is not_sent


SC_STOP_PENDING = (0, "SERVICE_NAME: sayguard\n        STATE              : 3  STOP_PENDING \n")
SC_STOPPED = (0, "SERVICE_NAME: sayguard\n        STATE              : 1  STOPPED \n")
SC_GONE = (1060, "[SC] EnumQueryServicesStatus:OpenService FAILED 1060:\n\nThe specified service does not exist.\n")


def _failed(code):
    return code, f"[SC] ControlService FAILED {code}:\n\n"


class _Clock:
    """time for ServiceControl: sleeping only moves the clock, so a two-minute wait takes no time."""
    def __init__(self):
        self.t = 0.0
        self.slept = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.slept += s


def _reset_pin_with_sc(env, monkeypatch, stop, after):
    """reset-pin on the installed product, with the real ServiceControl and sc.exe faked: the service runs, the
    stop answers `stop`, every later query answers `after` (or after(seconds gone by)) until something starts
    it, then it runs."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    clock = _Clock()
    monkeypatch.setattr(auth, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep,
                                                           time=time.time))
    svc = auth.ServiceControl()
    calls = []

    def sc(*a):
        calls.append(a[0])
        if a[0] == "stop":
            return stop
        if a[0] == "start":
            return 0, ""
        if len(calls) == 1 or "start" in calls:
            return SC_RUNNING
        return after(clock.t) if callable(after) else after

    monkeypatch.setattr(svc, "_sc", sc)
    path = used_config(env)
    out = []
    rc = auth.reset_pin_cli(str(path), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append, service=svc)
    cfg = read_base({"_path": str(path)})
    cfg["_path"] = str(path)
    return rc, out, calls, clock, cfg


@pytest.mark.parametrize("stop, after, started, says", [
    (SC_DENIED, SC_RUNNING, False, "Run this from an administrator prompt."),
    (_failed(1051), SC_RUNNING, False, "other running services depend on it; nothing was changed. Stop those first "
                                       "(`sc.exe enumdepend sayguard` lists them)."),
    (_failed(1052), SC_RUNNING, False, "does not take a stop request (error 1052)"),
    (SC_GONE, SC_GONE, False, "no longer installed"),
    (_failed(1061), SC_START_PENDING, False, "still starting and cannot be stopped yet"),
    (_failed(1061), SC_STOP_PENDING, False, "is stopping just now (someone is stopping it, or SayGuard is "
                                            "restarting itself)"),
    (_failed(1061), SC_STOPPED, False, "stopped just now (someone stopped it, or it exited and Windows may start "
                                       "it again)"),
    (_failed(1061), SC_RUNNING, False, "cannot take a stop request just now (error 1061)"),
    (_failed(1061), (-2, ""), False, "cannot take a stop request just now (error 1061)"),    # that query hangs
    ((-1, ""), SC_RUNNING, False, "sc.exe could not be run, so the SayGuard service was not stopped; nothing was "
                                  "changed. Run this again."),
    ((-2, ""), SC_RUNNING, True, "sc.exe gave no answer to the stop request in 60 s"),
    (SC_NO_ANSWER, SC_RUNNING, True, "did not answer the stop request in time (error 1053)"),
    ((0, ""), lambda t: SC_STOP_PENDING if t < 150 else SC_STOPPED, True,    # stopped 30 s after the wait
     "did not stop within 2 minutes"),
    ((0, ""), lambda t: SC_STOP_PENDING if t < 239.5 else SC_STOPPED, True,  # stopped as the start's wait ends
     "did not stop within 2 minutes"),
    ((0, ""), SC_RUNNING, True, "did not stop within 2 minutes"),        # sc took it, the service still runs
    (SC_NO_ANSWER, SC_STOPPED, True, "did not answer the stop request in time (error 1053)"),   # then it stopped
    ((0, ""), (-1, ""), True, "the last query got no state of the SayGuard service"),
    (_failed(1115), SC_RUNNING, True, "did not stop (sc.exe exit code 1115)"),
], ids=["5", "1051", "1052", "1060", "1061-starting", "1061-stopping", "1061-stopped", "1061-running",
        "1061-no-state", "no-sc",
        "sc-hung", "1053", "wait-ran-out", "stopped-at-start-deadline", "wait-still-running", "1053-then-stopped",
        "wait-no-state", "other"])
def test_reset_pin_says_why_the_service_did_not_stop_and_starts_it_only_if_the_stop_was_sent(
        env, monkeypatch, stop, after, started, says):
    """Each exit code of sc's stop, with the real ServiceControl: what reset-pin says, whether it starts the
    service again (only when the stop may still take effect), that it says to check the service later when the
    stop was not seen to finish and the service did not read as stopped before the start (the stop may arrive
    after it), and that a stop never sent costs no waiting."""
    rc, out, calls, clock, cfg = _reset_pin_with_sc(env, monkeypatch, stop, after)
    assert rc == 1 and any(says in s and "nothing was changed" in s for s in out), out
    assert ("start" in calls) is started and ("Starting the SayGuard service again ..." in out) is started, out
    # the note that the stop may still arrive: after any start, unless the service read as stopped just before it
    stopped_before_start = callable(after) or after == SC_STOPPED
    assert any("may still arrive" in s for s in out) is (started and not stopped_before_start), out
    assert ("administrator prompt" in " ".join(out)) is (stop[0] == 5), out
    assert not any("did not start again" in s or "nothing is watched" in s for s in out), out
    if not started:
        assert clock.slept == 0 and calls == ["query", "stop"] + (["query"] if stop[0] == 1061 else []), calls
    assert auth.check_pin(cfg, PIN) is True and auth.check_pin(cfg, NEW_PIN) is False


def test_reset_pin_leaves_stopped_a_service_someone_else_stopped_first(env, monkeypatch):
    """1062: the service stopped after reset-pin saw it run.  The PIN is reset, and the service is not started
    again, which would undo someone else's stop; it says so, last."""
    rc, out, calls, clock, cfg = _reset_pin_with_sc(env, monkeypatch, _failed(1062), SC_STOPPED)
    assert rc == 0 and calls == ["query", "stop"], (calls, out)
    assert not any("Starting" in s for s in out) and "The PIN was reset" in " ".join(out), out
    assert "had stopped before this could stop it" in out[-1] and "reset-pin did not start it" in out[-1], out
    assert auth.check_pin(cfg, NEW_PIN) is True


def test_reset_pin_after_1062_with_a_sayguard_running_says_only_what_it_knows(env, monkeypatch):
    """1062, then serve.lock is held: by the service its restart settings started again, or by a SayGuard by hand
    while the service stays stopped.  It refuses, and says only that the service had stopped and was not started,
    not that nothing is watched."""
    held = auth.take_serve_lock(state(env))
    try:
        rc, out, calls, clock, cfg = _reset_pin_with_sc(env, monkeypatch, _failed(1062), SC_STOPPED)
    finally:
        auth.release_serve_lock(held)
    assert rc == 2 and "Stop it first" in out[-2], out
    assert out[-1] == ("The SayGuard service itself had stopped before this could stop it, and reset-pin did not "
                       "start it: check in services.msc whether it runs."), out
    assert calls == ["query", "stop"] and auth.check_pin(cfg, PIN) is True


def test_reset_pin_leaves_a_service_that_is_stopping_already_alone(env, monkeypatch):
    """The first check finds the service stopping (someone stopping it, or SayGuard restarting itself): no stop is
    sent, so neither a 1061 nor a Ctrl+C during the stop can lead to starting it again."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    clock = _Clock()                # were a stop sent, its wait would only move this clock
    monkeypatch.setattr(auth, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep,
                                                           time=time.time))
    svc = auth.ServiceControl()
    calls = []
    monkeypatch.setattr(svc, "_sc", lambda *a: calls.append(a[0]) or SC_STOP_PENDING)
    out = []
    path = used_config(env)
    assert auth.reset_pin_cli(str(path), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                              service=svc) == 1
    assert calls == ["query"] and not any("Stopping" in s or "Starting" in s for s in out), (calls, out)
    assert "is stopping just now" in out[-1] and "nothing was changed" in out[-1], out
    cfg = read_base({"_path": str(path)})
    cfg["_path"] = str(path)
    assert auth.check_pin(cfg, PIN) is True


@pytest.mark.parametrize("later, start, says, waits", [
    ((-1, ""), (0, ""), "Whether the SayGuard service started again could not be read", True),
    (SC_STOPPED, (0, ""), "The SayGuard service did not start again: start it now", True),
    (SC_STOPPED, _failed(1058), "did not start again (the service is disabled, error 1058)", False),
    (SC_STOPPED, SC_DENIED, "did not start again (Windows did not let this start it, error 5)", False),
    (SC_GONE, SC_GONE, "is no longer installed, so it was not started again", False),
    ((-1, ""), (-1, ""), "did not start again (sc.exe could not be run)", False),
], ids=["no-state", "stopped", "start-1058", "start-5", "start-1060", "start-no-sc"])
def test_reset_pin_says_what_it_knows_when_the_service_does_not_come_back(env, monkeypatch, later, start, says,
                                                                           waits):
    """1053 (the stop may still arrive), then every query answers `later`, also after the start, which answers
    `start`: it says what sc told it, waits only for a start sc took, and does not say to check later for a stop
    that may still arrive, since the service is not running."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    clock = _Clock()
    monkeypatch.setattr(auth, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep,
                                                           time=time.time))
    svc = auth.ServiceControl()
    calls = []

    def sc(*a):
        calls.append(a[0])
        if a[0] == "stop":
            return SC_NO_ANSWER
        if a[0] == "start":
            return start
        return SC_RUNNING if len(calls) == 1 else later

    monkeypatch.setattr(svc, "_sc", sc)
    out = []
    assert auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                              service=svc) == 1
    assert "start" in calls and says in out[-1] and not any("may still arrive" in s for s in out), out
    assert (clock.slept > 0) is waits, (clock.slept, out)
    # how to start it, as sc.exe (in Windows PowerShell `sc` is Set-Content), unless there is no service to start
    assert ("`sc.exe start sayguard`" in out[-1]) is ("no longer installed" not in says), out


@pytest.mark.parametrize("start", [SC_DENIED, (-1, "")], ids=["5", "no-sc"])
def test_a_start_refused_while_the_service_runs_is_not_called_a_failure(env, monkeypatch, start):
    """sc.exe killed during the stop (it may arrive later), the service still reads as running, and sc refuses the
    start at once: start() goes by the reading just before, so reset-pin does not say the service did not start;
    it says to check later, since the stop may still arrive."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    svc = auth.ServiceControl()
    seen = []
    replies = {"stop": (-2, ""), "start": start}
    monkeypatch.setattr(svc, "_sc", lambda *a: seen.append(a[0]) or replies.get(a[0], SC_RUNNING))
    out = []
    assert auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                              service=svc) == 1
    assert seen == ["query", "stop", "query", "start"] and not any("did not start again" in s for s in out), \
        (seen, out)
    assert "may still arrive" in out[-1], out


def test_reset_pin_says_the_service_may_not_run_when_its_start_is_interrupted(env, monkeypatch):
    """Ctrl+C during the start in the finally: the service reset-pin stopped may stay stopped, so it says so before
    the interrupt goes on."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    svc = auth.ServiceControl()
    calls = []

    def sc(*a):
        calls.append(a[0])
        if a[0] == "start":
            raise KeyboardInterrupt
        return (0, "") if a[0] == "stop" else SC_RUNNING if len(calls) == 1 else SC_STOPPED

    monkeypatch.setattr(svc, "_sc", sc)
    out = []
    with pytest.raises(KeyboardInterrupt):
        auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                           service=svc)
    assert calls[-1] == "start" and "The PIN was reset" in " ".join(out), (calls, out)
    assert "The start was interrupted, so the SayGuard service may not run" in out[-1], out


@pytest.mark.parametrize("left", [1062, 1053], ids=["1062", "1053"])
def test_a_service_control_used_again_does_not_carry_an_old_code_over(env, monkeypatch, left):
    """The finally reads sc's code only when this run asked for a stop: a ServiceControl with a code from an
    earlier run, used again while the service is stopped, neither starts it nor says it was left stopped."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    svc = auth.ServiceControl()
    svc.code = left
    calls = []
    monkeypatch.setattr(svc, "_sc", lambda *a: calls.append(a[0]) or SC_STOPPED)
    out = []
    assert auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                              service=svc) == 0
    assert calls == ["query"] and not any("Starting" in s or "had stopped before" in s for s in out), (calls, out)


def test_reset_pin_interrupted_while_it_looks_at_a_1061_does_not_start_the_service(env, monkeypatch):
    """Ctrl+C during the query after 1061: the stop was never sent, so whoever is stopping the service is not
    undone by a start in the finally."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    svc = auth.ServiceControl()
    calls = []

    def sc(*a):
        calls.append(a[0])
        if a[0] == "stop":
            return _failed(1061)
        if len(calls) == 3:                             # the query after 1061
            raise KeyboardInterrupt
        return SC_RUNNING if len(calls) == 1 else SC_STOP_PENDING

    monkeypatch.setattr(svc, "_sc", sc)
    out = []
    with pytest.raises(KeyboardInterrupt):
        auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                           service=svc)
    assert calls == ["query", "stop", "query"] and not any("Starting" in s for s in out), (calls, out)


def test_a_stop_interrupted_before_sc_answers_is_followed_by_a_start(env, monkeypatch):
    """The code a stop left behind (here 5, from an earlier refused stop on the same object) is cleared before sc
    is asked: Ctrl+C during this `sc stop` counts as a stop that may take effect, so the service is started."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    svc = auth.ServiceControl()
    svc.code = auth.ServiceControl.ACCESS_DENIED
    calls = []

    def sc(*a):
        calls.append(a[0])
        if a[0] == "stop":
            raise KeyboardInterrupt
        return (0, "") if a[0] == "start" else SC_RUNNING

    monkeypatch.setattr(svc, "_sc", sc)
    out = []
    with pytest.raises(KeyboardInterrupt):
        auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                           service=svc)
    assert calls[:2] == ["query", "stop"] and "start" in calls, calls
    assert "Starting the SayGuard service again ..." in out, out
    assert any("may still arrive" in s for s in out), out        # sc never confirmed it: check later


@pytest.mark.parametrize("first", [(-1, ""), (-2, "")], ids=["no-sc", "sc-hung"])
def test_reset_pin_with_sc_failing_at_the_first_check_refuses_on_the_service_s_lock(env, monkeypatch, first):
    """sc.exe that cannot run or hangs when reset-pin first asks: the service reads as not running, nothing is
    stopped, and the lock the running service holds makes it refuse (exit 2)."""
    monkeypatch.setattr(auth, "_is_installed_product", lambda config: True)
    svc = auth.ServiceControl()
    calls = []
    monkeypatch.setattr(svc, "_sc", lambda *a: calls.append(a[0]) or first)
    held = auth.take_serve_lock(state(env))                 # stands in for the running service's serve
    try:
        out = []
        rc = auth.reset_pin_cli(str(used_config(env)), str(env), ask=answers(NEW_PIN, NEW_PIN), out=out.append,
                                service=svc)
    finally:
        auth.release_serve_lock(held)
    assert rc == 2 and calls == ["query"] and "Stop it first" in out[-1], (calls, out)


def _js_function(name: str) -> str:
    js = (Path(__file__).resolve().parents[1] / "web" / "app.js").read_text(encoding="utf-8")
    return js.split(f"function {name}() {{", 1)[1].split("\n  }\n", 1)[0]


def test_logging_in_never_reloads_the_page():
    """A page opened from the LAN before the login wakes init()'s loadConfig instead (checked in a browser
    for the PR; this keeps the reload from coming back)."""
    body = _js_function("onLoggedIn")
    assert "reload" not in body and "wakeConfig()" in body


# ====================================================================== a real server, real HTTP
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live(app):
    uvicorn = pytest.importorskip("uvicorn")
    httpx = pytest.importorskip("httpx")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           proxy_headers=False, timeout_graceful_shutdown=1))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 20
    while not server.started and t.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield httpx, f"http://127.0.0.1:{port}", port
    server.should_exit = True
    t.join(15)


def test_real_server_login_and_api_key(live):
    httpx, base, port = live
    with httpx.Client(base_url=base, timeout=10) as browser_, httpx.Client(base_url=base, timeout=10) as script:
        assert browser_.post("/api/rules", json=RULE).status_code == 401
        res = browser_.post("/api/auth/setup", json={"pin": PIN})
        assert res.status_code == 200 and f"sg_session_{port}=" in res.headers["set-cookie"]
        assert browser_.post("/api/rules", json=RULE).status_code == 200
        key = browser_.post("/api/auth/keys", json={"name": "curl", "scope": "write"}).json()
        assert script.post("/api/rules", json=RULE).status_code == 401
        assert script.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": key["key"]}).status_code == 200
        assert browser_.delete(f"/api/auth/keys/{key['id']}").status_code == 200
        assert script.post("/api/rules", json=RULE, headers={"X-SayGuard-Key": key["key"]}).status_code == 401
        # LocalGuard still stands in front: a cross-site write is refused before the login is looked at
        res = browser_.post("/api/rules", json=RULE, headers={"Origin": "http://evil.example"})
        assert res.status_code == 403 and "cross-site" in res.text

"""/api/state is built in one place, state.build_state, which the plain status page calls too."""
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")   # TestClient

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from sayguard.llm import LLMClient  # noqa: E402
from sayguard.runtime import Runtime  # noqa: E402
from sayguard.state import build_state  # noqa: E402


class FakeLLM(LLMClient):
    """The real status(), with the HTTP check of the server replaced."""

    def __init__(self, online):
        super().__init__("http://llm.invalid", "m")
        self._online = online

    def available(self):
        return self._online


class FakePipe:
    def __init__(self, online=True):
        self.llm = FakeLLM(online)
        self.cfg = {"cameras": [{"id": "cam01", "name": "Gate", "zone": "zone_a"}], "zones": {}, "llm": {"model": "m"}}

    def status(self):
        return {"detector": "fake", "detector_state": {"ok": True, "code": "ok", "error": None, "retry_in_s": None},
                "cameras": {"cam01": {"fps": 0.0, "online": False, "people": 0, "no_helmet": 0}}}


def app_with(pipe, **kw):
    app = FastAPI()
    app.state.runtime = Runtime(pipe=pipe, cfg=pipe.cfg, config_id="cid", boot_id="bid", **kw)
    return app


def test_build_state_has_todays_fields():
    s = build_state(app_with(FakePipe(online=False)))
    assert s["detector"] == "fake" and "cam01" in s["cameras"]
    assert s["asr"] == {"state": "idle", "ok": True, "code": "idle", "error": None, "retry_in_s": None}   # not needed yet
    assert s["llm_online"] is False
    assert (s["llm"]["code"], s["llm"]["ok"], s["llm"]["online"]) == ("unreachable", False, False)
    assert "invalid" not in str(s["llm"])           # the server address is not on a page the LAN can read
    assert s["boot"] == "bid" and s["config_id"] == "cid" and s["time"] > 0
    assert s["config_state"] == {"code": "ok", "error": None}


def test_build_state_has_the_chip_of_this_process(tmp_path, monkeypatch):
    from sayguard import codes
    from sayguard.chip_session import get_session

    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))   # not the lock of this PC
    s = build_state(app_with(FakePipe()))
    assert s["chip"] == get_session().status()
    assert s["chip"]["code"] == codes.DISABLED and s["chip"]["owner"] == "none"   # nothing here uses the chip
    assert set(s["chip"]) >= {"code", "owner", "holder", "users", "active", "generating"}


def test_build_state_reads_the_speech_model_and_a_fallback():
    app = app_with(FakePipe(), config_error="local.yaml could not be read")
    app.state.asr = SimpleNamespace(status=lambda: {"state": "ready", "ok": True, "code": "ok"})
    s = build_state(app)
    assert s["asr"] == {"state": "ready", "ok": True, "code": "ok"}
    assert (s["llm"]["code"], s["llm_online"]) == ("ok", True)
    assert s["config_state"] == {"code": "error", "error": "local.yaml could not be read"}


def test_config_state_names_files_but_not_the_folders_of_this_pc():
    """/api/state is read over the LAN (docs/INTERFACES.md, section 6), whatever made the fallback."""
    app = app_with(FakePipe(), config_error=r"the configuration does not build: C:\Users\Jane Doe\site.yaml is gone")
    err = build_state(app)["config_state"]["error"]
    assert "site.yaml" in err and "Jane" not in err and "Users" not in err


def test_a_long_config_error_is_scrubbed_before_it_is_cut():
    from sayguard.state import ERROR_CHARS
    deep = "\\".join(f"Contoso Hospital shared folder {i}" for i in range(60))
    path = "C:\\Users\\Jane Doe\\" + deep + "\\site.yaml"
    assert len(path) > ERROR_CHARS + 100          # a cut before the scrub would land inside a folder name
    err = build_state(app_with(FakePipe(), config_error=f"cannot read {path}"))["config_state"]["error"]
    assert err == "cannot read site.yaml", err


def test_a_long_config_error_is_cut():
    from sayguard.state import ERROR_CHARS
    err = build_state(app_with(FakePipe(), config_error="no " * 2000))["config_state"]["error"]
    assert len(err) == ERROR_CHARS


def test_build_state_follows_a_rebuilt_pipeline():
    app = app_with(FakePipe(online=True))
    assert build_state(app)["llm_online"] is True
    app.state.runtime = Runtime(pipe=FakePipe(online=False), cfg={}, config_id="new", boot_id="bid")
    s = build_state(app)
    assert s["llm_online"] is False and s["config_id"] == "new"


def test_api_state_returns_build_state():
    from sayguard.server import create_app

    pipe = FakePipe()
    pipe.cfg["_path"] = "configs/demo.yaml"
    app = create_app(pipe, config_error="fell back to the base config")
    # LocalGuard refuses the default "testserver" host; a config without local_file answers loopback peers only
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    r = client.get("/api/state")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["detector"] == "fake"
    assert body["config_id"] == app.state.runtime.config_id
    assert body["asr"]["state"] == "idle" and body["asr"]["code"] == "idle"
    assert body["llm"]["code"] == "ok" and body["llm_online"] is True
    assert body["config_state"]["code"] == "error"
    assert body["network"] == {"lan": False, "public_network": False}       # B5: serve bound nothing yet

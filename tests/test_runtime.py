"""A package's router reads the current pipeline per request (docs/INTERFACES.md, "HTTP API")."""
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")   # TestClient

from fastapi import APIRouter, Depends, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from sayguard.runtime import Runtime, current, get_runtime  # noqa: E402


def demo_app(rt: Runtime | None) -> FastAPI:
    router = APIRouter(prefix="/api/demo")

    @router.get("")
    def demo(r: Runtime = Depends(get_runtime)):
        return {"pipe": r.pipe, "config_id": r.config_id}

    app = FastAPI()
    app.include_router(router)
    if rt is not None:
        app.state.runtime = rt
    return app


def test_router_sees_a_rebuilt_pipeline():
    app = demo_app(Runtime(pipe="first", cfg={}, config_id="aaa", boot_id="b"))
    client = TestClient(app)
    assert client.get("/api/demo").json() == {"pipe": "first", "config_id": "aaa"}
    app.state.runtime = Runtime(pipe="second", cfg={}, config_id="ccc", boot_id="b")   # a camera was added
    assert client.get("/api/demo").json() == {"pipe": "second", "config_id": "ccc"}


def test_no_runtime_yet_is_503():
    assert TestClient(demo_app(None)).get("/api/demo").status_code == 503


def test_runtime_is_replaced_not_edited():
    rt = Runtime(pipe="p", cfg={}, config_id="a", boot_id="b")
    with pytest.raises(AttributeError):
        rt.pipe = "other"


def test_create_app_puts_the_runtime_on_app_state():
    from sayguard.server import create_app

    cfg = {"cameras": [{"id": "cam01", "name": "Gate", "zone": "zone_a"}], "zones": {}, "llm": {"model": "m"},
           "_path": "configs/demo.yaml"}
    pipe = SimpleNamespace(cfg=cfg)        # create_app only reads cfg until a request comes in
    app = create_app(pipe, overrides={"detector.backend": "hailo"})
    rt = current(app)
    assert rt.pipe is pipe and rt.cfg is cfg
    assert len(rt.config_id) == 12 and len(rt.boot_id) == 12
    # a rebuild loads the same file and applies the same command-line overrides again
    assert rt.config_path == "configs/demo.yaml"
    assert dict(rt.overrides) == {"detector.backend": "hailo"}
    assert dict(current(create_app(pipe)).overrides) == {}


def test_request_restart_stops_the_server():
    from sayguard.runtime import request_restart

    app = FastAPI()
    assert request_restart(app) is False           # no server object (a test, or an older serve)
    assert app.state.restart_requested is True
    app.state.server = SimpleNamespace(should_exit=False)
    assert request_restart(app) is True
    assert app.state.server.should_exit is True

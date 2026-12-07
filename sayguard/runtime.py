"""What the HTTP routers of every work package share: the running pipeline and its configuration.

Each package adds its endpoints on its own APIRouter (docs/INTERFACES.md, "HTTP API"). A router never
keeps the pipeline it saw first: adding a camera builds a new Pipeline and puts a new Runtime on
app.state, so every request reads the current one through get_runtime, and a background worker reads
current(app) each time it needs the pipeline. When config_id changes, the dashboard fetches /api/config again
and redraws (it never reloads the page: B6).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

if TYPE_CHECKING:
    from .pipeline import Pipeline


@dataclass(frozen=True)
class Runtime:
    """Replaced whole, never edited. Treat cfg as read-only: it is what this pipeline was built from.
    Settings that need a new pipeline (cameras, zones) go through a rebuild, which loads config_path
    again and re-applies the same command-line overrides; the others are read through
    sayguard.config.effective(cfg) (docs/INTERFACES.md, section 2), except API keys, which are read from
    local.yaml only (sayguard.auth.api_keys, section 4)."""
    pipe: Pipeline
    cfg: dict[str, Any]
    config_id: str      # changes when cameras, zones or examples change; the dashboard then redraws
    boot_id: str        # changes when the server restarts
    config_path: str | None = None
    overrides: Mapping[str, Any] = field(default_factory=dict)   # dotted keys, e.g. {"detector.backend": "hailo"}
    config_error: str | None = None   # why this pipeline was built from a fallback (status page: config_state)


def current(app) -> Runtime | None:
    return getattr(app.state, "runtime", None)


def get_runtime(request: Request) -> Runtime:
    """FastAPI dependency: `rt: Runtime = Depends(get_runtime)`."""
    rt = current(request.app)
    if rt is None:
        raise HTTPException(503, "SayGuard is starting")
    return rt


def request_restart(app) -> bool:
    """Ask serve to shut down normally and exit with code 3, so the service wrapper starts it again
    (docs/INTERFACES.md, "LAN access"). Call it only when SAYGUARD_SERVICE=1: a run started by hand has
    nothing to start it again, so the caller tells the user to restart instead. serve puts its
    uvicorn.Server on app.state.server; returns False when there is none (a test, or an older serve)."""
    app.state.restart_requested = True
    server = getattr(app.state, "server", None)
    if server is None:
        return False
    server.should_exit = True
    return True

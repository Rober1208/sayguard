"""A stand-in for the uvicorn module in tests of `python -m sayguard serve`.

CI installs no uvicorn.  serve builds `uvicorn.Server(uvicorn.Config(app, ...))`, keeps the server on
`app.state.server` (C2) and calls `server.run()`.  `make(on_run)` returns a module whose `Server.run`
records the server in `.runs` and calls `on_run(app, server)` when given, so a test can act "while
serve runs".  `.runs[i].config` is the `Config` (`.app`, `.kw` hold what serve passed).
"""
from __future__ import annotations

import types


def make(on_run=None) -> types.ModuleType:
    mod = types.ModuleType("uvicorn")
    mod.runs = []

    class Config:
        def __init__(self, app, **kw):
            self.app, self.kw = app, kw

    class Server:
        def __init__(self, config):
            self.config = config
            self.should_exit = False

        def run(self):
            mod.runs.append(self)
            if on_run is not None:
                on_run(self.config.app, self)

    mod.Config, mod.Server = Config, Server
    return mod

"""python -m sayguard serve [--config configs/site.yaml | configs/warehouse.yaml] [--host 127.0.0.1 | auto | <address>] [--port 8000]
python -m sayguard reset-pin --config <config> --work <SAYGUARD_WORK>   (administrator prompt on the host)"""
from __future__ import annotations

import argparse
import logging
import sys

RESTART_EXIT_CODE = 3   # a restart someone asked for (the LAN switch); the service wrapper starts serve again


def main() -> None:
    ap = argparse.ArgumentParser(prog="sayguard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the multi-camera pipeline and dashboard")
    s.add_argument("--config", default=None)
    s.add_argument("--host", default="127.0.0.1",
                   help="127.0.0.1 (default); auto: the LAN when lan.enabled is saved and a PIN is set; "
                        "a loopback address (127.x, ::1, localhost) as given; any other address needs a PIN "
                        "(docs/INTERFACES.md section 5)")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--backend", choices=["ultralytics", "hailo"], help="override detector.backend in the config")
    r = sub.add_parser("reset-pin", help="set a new PIN for a forgotten one (when --config is the installed "
                                         "product.yaml, stops the SayGuard service while it does; refuses while "
                                         "any other SayGuard runs on that state folder)")
    r.add_argument("--config", required=True)
    r.add_argument("--work", required=True, help="the SAYGUARD_WORK folder the running SayGuard uses")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if a.cmd == "reset-pin":
        from .auth import reset_pin_cli
        sys.exit(reset_pin_cli(a.config, a.work))

    if a.cmd == "serve":
        import uvicorn

        from .auth import HostRefused, bind_host, release_serve_lock, take_serve_lock
        from .config import DEFAULT_CONFIG, apply_overrides, load_config, local_path, read_base
        from .pipeline import make_pipeline
        from .server import create_app

        # docs/INTERFACES.md section 2, Start-up 1: one SayGuard per state folder, held until this process
        # ends.  reset-pin takes the same lock, so it refuses while this SayGuard runs.
        serve_lock = None
        lf = local_path(read_base({"_path": str(a.config or DEFAULT_CONFIG)}))
        if lf is not None:
            try:
                serve_lock = take_serve_lock(lf.parent, what="sayguard serve")
            except OSError as e:            # the state folder cannot be made or written
                print(f"sayguard serve: cannot open {lf.parent.name}/serve.lock ({type(e).__name__}: {e}).",
                      file=sys.stderr)
                sys.exit(2)
            if serve_lock is None:
                from . import chiplock
                h = chiplock.holder(lf.parent / "serve.lock") or {}
                print(f"sayguard serve: another SayGuard uses the state folder {lf.parent.name} "
                      f"({chiplock.describe(h)}); stop it first.", file=sys.stderr)
                sys.exit(2)
        exit_code = 0
        try:
            # kept on the Runtime, so a pipeline rebuilt after a camera change (B4) runs the same backend
            overrides = {"detector.backend": a.backend} if a.backend else {}
            cfg = apply_overrides(load_config(a.config), overrides)
            # B5: no LAN address without a PIN; checked before the pipeline opens cameras or the chip
            try:
                host = bind_host(a.host, cfg)
            except HostRefused as e:
                print(f"sayguard serve: {e}", file=sys.stderr)
                sys.exit(2)
            app = create_app(make_pipeline(cfg), overrides=overrides)
            app.state.bind_host = host          # /api/state "network.lan" and the LAN switch read it
            # Open MJPEG tiles never finish on their own; without a timeout the first Ctrl+C waits
            # forever and the second one force-quits past the shutdown handler (pipe.stop()).
            # proxy_headers off: the login's "local" is the real TCP peer, never X-Forwarded-For.
            # The server is kept on the app (C2) so sayguard.runtime.request_restart can end it the
            # normal way (docs/INTERFACES.md section 5, "Restarting on request").
            server = uvicorn.Server(uvicorn.Config(app, host=host, port=a.port, log_level="warning",
                                                   timeout_graceful_shutdown=3, proxy_headers=False))
            app.state.server = server
            server.run()
            if getattr(app.state, "restart_requested", False):
                exit_code = RESTART_EXIT_CODE
        finally:
            if serve_lock is not None:
                release_serve_lock(serve_lock)
        # After the normal shutdown (pipe.stop() ran, the chip is released at exit); never os._exit,
        # which would leave the chip open and make the device reset.  The service wrapper starts
        # SayGuard again on this code (it counts it as a failure, docs/INTERFACES.md section 1).
        if exit_code:
            sys.exit(exit_code)


if __name__ == "__main__":
    main()

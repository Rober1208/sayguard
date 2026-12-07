"""A webhook receiver for the 12/19 demo (B16, #53): the customizability example, "a webhook to another computer".

Runs on demo laptop 1 with nothing but Python's standard library and no internet.  SayGuard on laptop 2 sends each
alert to it (the Integrations panel, C6; docs/INTERFACES.md section 11); it shows every alert it gets on a page that
refreshes itself, and prints one line per alert in its console.

    python tools/demo/webhook_receiver.py                       # listens on laptop 1's demo address, 192.0.2.1:9000
    python tools/demo/webhook_receiver.py --host 127.0.0.1      # on one PC, to try it out
    python tools/demo/webhook_receiver.py --secret <the output's signing secret>   # also checks X-SayGuard-Signature

On laptop 2, in Integrations, add a webhook output with the URL http://192.0.2.1:9000/sayguard (any path works) and
press its test button: the test alert shows on laptop 1 within a second.  Open http://192.0.2.1:9000/ on laptop 1 to
see the alerts.  Windows asks laptop 1 for a firewall rule for TCP 9000 the first time (docs/DEMO_CHECKLIST.md).

It keeps the last 100 alerts in memory only (nothing is written to disk), takes one alert per `id` (a later send of the
same alert, with the double-check's verdict, updates it) and drops a repeated X-SayGuard-Delivery.  It is a demo
tool, not part of SayGuard or its installer: it binds one address, takes JSON bodies of up to 256 KB and never
follows any link in them.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import hmac
import html
import json
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEMO_HOST = "192.0.2.1"        # laptop 1 on the demo cable (docs/DEMO_LAPTOPS.md)
DEFAULT_PORT = 9000
MAX_BODY = 256 * 1024
KEEP = 100                      # alerts shown
SEEN_DELIVERIES = 2000          # delivery ids remembered, to drop repeats
MAX_SKEW_S = (300, 60)          # signed calls: at most 300 s old, 60 s in the future (INTERFACES section 11)


class Inbox:
    """The alerts received, newest first; one entry per alert id."""

    def __init__(self, secret: str | None = None):
        self.secret = secret.encode("utf-8") if secret else None
        self.lock = threading.Lock()
        self.alerts: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.deliveries: collections.OrderedDict[str, None] = collections.OrderedDict()
        self.received = 0

    def signature(self, headers, body: bytes) -> str:
        """'ok', 'bad' or 'unsigned' (no --secret: not checked, shown as such)."""
        if self.secret is None:
            return "unsigned"
        ts, delivery = headers.get("X-SayGuard-Timestamp", ""), headers.get("X-SayGuard-Delivery", "")
        got = headers.get("X-SayGuard-Signature", "")
        try:
            age = time.time() - int(ts)
        except ValueError:
            return "bad"
        if not (-MAX_SKEW_S[1] <= age <= MAX_SKEW_S[0]):
            return "bad"
        want = "sha256=" + hmac.new(self.secret, f"{ts}.{delivery}.".encode("utf-8") + body, hashlib.sha256).hexdigest()
        return "ok" if hmac.compare_digest(want, got) else "bad"

    def add(self, headers, body: bytes) -> tuple[int, str]:
        """(HTTP status, what happened).  Any 2xx counts as delivered for SayGuard."""
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 400, "not JSON"
        if not isinstance(data, dict):
            return 400, "not a JSON object"
        sig = self.signature(headers, body)
        delivery = headers.get("X-SayGuard-Delivery", "")
        with self.lock:
            if delivery and delivery in self.deliveries:
                return 200, "repeat"
            if delivery:
                self.deliveries[delivery] = None
                while len(self.deliveries) > SEEN_DELIVERIES:
                    self.deliveries.popitem(last=False)
            key = str(data.get("id") or delivery or self.received)
            entry = {"got": time.time(), "event": headers.get("X-SayGuard-Event", ""), "signature": sig, "body": data}
            self.alerts.pop(key, None)
            self.alerts[key] = entry
            self.alerts.move_to_end(key, last=False)
            while len(self.alerts) > KEEP:
                self.alerts.popitem(last=True)
            self.received += 1
        print(line(entry), flush=True)
        return 200, "ok"

    def snapshot(self) -> list[dict]:
        with self.lock:
            return list(self.alerts.values())


def _s(v) -> str:
    return "" if v is None else str(v)


def summary(entry: dict) -> dict:
    """The fields shown, as text."""
    b = entry["body"]
    cam = b.get("camera") if isinstance(b.get("camera"), dict) else {}
    rule = b.get("rule") if isinstance(b.get("rule"), dict) else {}
    zone = cam.get("zone_name") if isinstance(cam.get("zone_name"), dict) else {}
    verified = b.get("verified")
    kind = _s(b.get("type") or entry["event"])
    return {
        "time": _s(b.get("time")) or datetime.fromtimestamp(entry["got"]).isoformat(timespec="seconds"),
        "type": kind,
        "severity": _s(b.get("severity")),
        "camera": " · ".join(x for x in (_s(cam.get("name")), _s(zone.get("en") or cam.get("zone"))) if x),
        "rule": _s(rule.get("name")),
        "message": _s(b.get("message")),
        # only a violation is double-checked: a system event or a test has no verdict to show
        "verified": {True: "confirmed", False: "false alarm"}.get(verified, "not checked") if kind == "alert" else "",
        "host": _s((b.get("host") or {}).get("name") if isinstance(b.get("host"), dict) else ""),
        "signature": entry["signature"],
    }


def line(entry: dict) -> str:
    s = summary(entry)
    return (f"[{datetime.now():%H:%M:%S}] {s['type']:6} {s['severity']:6} {s['camera']} | {s['rule']} | "
            f"{s['message']} | {s['verified']} | signature {s['signature']}")


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="2"><title>SayGuard webhook receiver</title>
<style>
body {{ margin: 0; font: 15px/1.45 system-ui, "Segoe UI", sans-serif; background: #0f1318; color: #e8edf2; }}
header {{ padding: 14px 20px; background: #161c23; border-bottom: 1px solid #2a3442; }}
h1 {{ margin: 0; font-size: 20px; }} .sub {{ color: #9aa7b4; font-size: 13px; }}
main {{ padding: 12px 20px; }} .empty {{ color: #9aa7b4; padding: 30px 0; }}
.card {{ background: #161c23; border: 1px solid #2a3442; border-left: 5px solid #5b8def; border-radius: 8px;
         padding: 10px 14px; margin: 0 0 10px; }}
.card.high {{ border-left-color: #e5484d; }} .card.medium {{ border-left-color: #fab219; }}
.card.test {{ border-left-color: #8b95a1; }}
.top {{ display: flex; gap: 12px; flex-wrap: wrap; align-items: baseline; }}
.msg {{ font-size: 18px; font-weight: 600; }} .meta {{ color: #9aa7b4; font-size: 13px; }}
.tag {{ font-size: 12px; padding: 1px 7px; border-radius: 5px; background: #222b36; }}
.bad {{ background: #5c1c1f; }}
</style></head><body>
<header><h1>SayGuard webhook receiver</h1>
<div class="sub">On this laptop, from SayGuard on the other one · {count} received · listening on {addr} · {sig} · refreshes every 2 s</div></header>
<main>{cards}</main></body></html>
"""


def page(inbox: Inbox, addr: str) -> str:
    cards = []
    for entry in inbox.snapshot():
        s = {k: html.escape(v) for k, v in summary(entry).items()}
        cls = "test" if s["type"] == "test" else s["severity"] if s["severity"] in ("high", "medium") else ""
        sig = "" if s["signature"] == "unsigned" else (
            f'<span class="tag{" bad" if s["signature"] == "bad" else ""}">signature {s["signature"]}</span>')
        ver = f'<span class="tag">{s["verified"]}</span>' if s["verified"] else ""
        cards.append(
            f'<div class="card {cls}"><div class="top"><span class="msg">{s["message"] or s["rule"] or s["type"]}</span>'
            f'<span class="tag">{s["type"]}</span><span class="tag">{s["severity"] or "-"}</span>'
            f'{ver}{sig}</div>'
            f'<div class="meta">{s["time"]} · {s["camera"] or "-"} · rule: {s["rule"] or "-"} · from {s["host"] or "-"}</div></div>')
    return PAGE.format(count=inbox.received, addr=html.escape(addr),
                       sig="signatures checked" if inbox.secret else "signatures not checked",
                       cards="".join(cards) or '<div class="empty">No alert yet. Press the test button of the '
                                               'webhook output in SayGuard\'s Integrations panel.</div>')


def make_handler(inbox: Inbox, addr: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SayGuardDemoReceiver"
        sys_version = ""

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 (http.server's name)
            if self.path.split("?", 1)[0] == "/alerts.json":
                data = [{**summary(e), "body": e["body"]} for e in inbox.snapshot()]
                self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            else:
                self._send(200, page(inbox, addr).encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self):  # noqa: N802
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._send(413, b"too large", "text/plain")
                return
            status, what = inbox.add(self.headers, self.rfile.read(n))
            self._send(status, what.encode("utf-8"), "text/plain; charset=utf-8")

        def log_message(self, fmt, *args):   # one line per alert (Inbox.add) is enough
            pass

    return Handler


def serve(host: str, port: int, secret: str | None = None) -> ThreadingHTTPServer:
    inbox = Inbox(secret)
    httpd = ThreadingHTTPServer((host, port), None)
    addr = f"{host}:{httpd.server_address[1]}"
    httpd.RequestHandlerClass = make_handler(inbox, addr)
    httpd.inbox = inbox
    return httpd


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    p.add_argument("--host", default=DEMO_HOST, help=f"address to listen on (default {DEMO_HOST}, laptop 1 on the cable)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--secret", default=None, help="the webhook output's signing secret: check X-SayGuard-Signature")
    a = p.parse_args(argv)
    try:
        httpd = serve(a.host, a.port, a.secret)
    except OSError as e:
        print(f"Cannot listen on {a.host}:{a.port}: {e}.  Is the cable in and does this laptop have {a.host}? "
              f"(docs/DEMO_LAPTOPS.md; --host 127.0.0.1 to try it on one PC)", file=sys.stderr)
        return 2
    print(f"SayGuard webhook receiver on http://{a.host}:{httpd.server_address[1]}/  "
          f"(SayGuard's webhook URL: http://{a.host}:{httpd.server_address[1]}/sayguard).  Ctrl+C stops it.", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

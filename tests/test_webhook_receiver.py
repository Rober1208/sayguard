"""B16 (#53): tools/demo/webhook_receiver.py, the receiver of the customizability example on demo laptop 1.

A real HTTP server on 127.0.0.1 (a free port), real POSTs in SayGuard's webhook format (docs/INTERFACES.md section 11),
signed the way sayguard/notify.py signs them."""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("webhook_receiver", ROOT / "tools" / "demo" / "webhook_receiver.py")
wr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wr)

SECRET = "demo-signing-secret"


def body(alert_id="3f9c2a1b7d4e", verified=None, message="Person without a hard hat <b>", type_="alert"):
    return {"version": 1, "type": type_, "id": alert_id, "time": "2026-12-19T10:24:03+08:00", "ts": 1797654243.0,
            "kind": "violation", "severity": "high",
            "camera": {"id": "cam05", "name": "Framing", "zone": "zone_b", "zone_name": {"zh": "B區", "en": "Zone B"}},
            "rule": {"id": "5b0e9c2a", "name": "Hard hat required on site", "type": "no_helmet"},
            "message": message, "verified": verified, "host": {"name": "SayGuard demo", "url": None},
            "snapshot_url": None, "extra": {}}


@pytest.fixture
def receiver():
    httpd = wr.serve("127.0.0.1", 0, SECRET)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def post(url, data, secret=SECRET, delivery=None, ts=None, raw=None):
    raw = raw if raw is not None else json.dumps(data).encode("utf-8")
    delivery = delivery or str(uuid.uuid4())
    ts = str(int(time.time()) if ts is None else ts)
    headers = {"Content-Type": "application/json; charset=utf-8", "X-SayGuard-Event": "alert",
               "X-SayGuard-Delivery": delivery, "X-SayGuard-Timestamp": ts}
    if secret:
        headers["X-SayGuard-Signature"] = "sha256=" + hmac.new(secret.encode(), f"{ts}.{delivery}.".encode() + raw,
                                                               hashlib.sha256).hexdigest()
    req = urllib.request.Request(url + "/sayguard", data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def get(url, path="/"):
    with urllib.request.urlopen(url + path, timeout=5) as r:
        return r.read().decode("utf-8")


def test_an_alert_shows_on_the_page_escaped(receiver):
    httpd, url = receiver
    assert "No alert yet" in get(url)
    assert post(url, body()) == (200, "ok")
    page = get(url)
    assert "Person without a hard hat &lt;b&gt;" in page and "<b>" not in page.split("<main>")[1]
    assert "Framing · Zone B" in page and "Hard hat required on site" in page and "signature ok" in page
    assert 'http-equiv="refresh"' in page
    assert not any(x in page for x in ("src=", "href=", "@import", "url("))        # no resource from anywhere: offline
    alerts = json.loads(get(url, "/alerts.json"))
    assert len(alerts) == 1 and alerts[0]["verified"] == "not checked" and alerts[0]["body"]["id"] == "3f9c2a1b7d4e"


def test_a_later_verdict_updates_the_alert_and_a_repeated_delivery_is_dropped(receiver):
    httpd, url = receiver
    d = str(uuid.uuid4())
    assert post(url, body(), delivery=d) == (200, "ok")
    assert post(url, body(), delivery=d) == (200, "repeat")                  # a retry of the same send
    assert post(url, body(verified=True)) == (200, "ok")                     # the double-check's verdict, a new send
    alerts = json.loads(get(url, "/alerts.json"))
    assert len(alerts) == 1 and alerts[0]["verified"] == "confirmed"
    assert post(url, body(alert_id="test_1", type_="test", message="Test")) == (200, "ok")
    assert json.loads(get(url, "/alerts.json"))[0]["verified"] == ""        # a test or system event has no verdict
    assert [a["body"]["id"] for a in json.loads(get(url, "/alerts.json"))] == ["test_1", "3f9c2a1b7d4e"]   # newest first


def test_a_wrong_or_old_signature_shows_as_bad_but_is_still_shown(receiver):
    httpd, url = receiver
    assert post(url, body(alert_id="a1"), secret="not-the-secret")[0] == 200
    assert post(url, body(alert_id="a2"), ts=int(time.time()) - 600)[0] == 200
    sigs = {a["body"]["id"]: a["signature"] for a in json.loads(get(url, "/alerts.json"))}
    assert sigs == {"a1": "bad", "a2": "bad"}


def test_without_a_secret_nothing_is_checked():
    httpd = wr.serve("127.0.0.1", 0)
    try:
        assert httpd.inbox.signature({}, b"{}") == "unsigned"
    finally:
        httpd.server_close()


def test_bad_bodies_are_refused(receiver):
    httpd, url = receiver
    assert post(url, None, raw=b"not json")[0] == 400
    assert post(url, None, raw=b"[1, 2]")[0] == 400
    try:              # refused before it is read: the client may see the 413 or a reset while it still sends
        assert post(url, None, raw=b"x" * (wr.MAX_BODY + 1))[0] == 413
    except (urllib.error.URLError, ConnectionError):
        pass
    assert json.loads(get(url, "/alerts.json")) == []


def test_it_listens_on_the_demo_address_by_default_and_says_why_it_cannot(capsys):
    assert wr.DEMO_HOST == "192.0.2.1"           # laptop 1 on the demo cable, never every address of the laptop
    assert wr.main(["--host", "203.0.113.77", "--port", "0"]) == 2       # an address this PC does not have
    assert "Is the cable in" in capsys.readouterr().err

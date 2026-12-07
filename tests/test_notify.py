"""C6 (#41): alerts leave the PC as webhooks, routed by zone (sayguard/notify.py).

These run the real app, the real event store (its subscribe) and a real HTTP receiver on 127.0.0.1, with test_cameras.py's
stand-ins for the detector and the camera reader.  What is not tested here: the browser panel (web/integrations.js),
whose wiring is checked at the end, and a receiver on another PC (the manual check in the PR report).
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sayguard import cameras, notify
from sayguard.events import CAMERA_OFFLINE
from sayguard.runtime import current
from sayguard.types import Event
from tests.test_cameras import env, local_file, make_app, write_config  # noqa: F401  (env: fixture)


class Receiver:
    """A local HTTP server that keeps what it was sent; status is what it answers."""

    def __init__(self, status: int = 200):
        self.got: list[dict] = []
        self.headers: list[dict] = []
        self.status = status
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.got.append(json.loads(body.decode("utf-8")))
                outer.headers.append({k: v for k, v in self.headers.items()})
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def wait_for(cond, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def event(i: int, zone: str = "gate", rule_type: str = "fire", cam: str = "cam01", verified=None) -> Event:
    return Event(id=f"n{i:03d}", ts=time.time(), cam_id=cam, cam_name="Gate", zone=zone, rule_id="r1",
                 rule_name="Some rule", rule_type=rule_type, severity="high", message="something happened",
                 verified=verified, box=(1, 2, 3, 4), extra={})


@pytest.fixture()
def served(env, monkeypatch):
    monkeypatch.setattr(notify, "BACKOFF_S", (0.01, 0.01, 0.01))
    app, client = make_app(write_config(env))
    app.state.notifier = notify.Notifier(app)
    app.state.notifier.start()
    receivers: list[Receiver] = []

    def new_receiver(status: int = 200) -> Receiver:
        r = Receiver(status)
        receivers.append(r)
        return r

    try:
        yield app, client, new_receiver
    finally:
        app.state.notifier.stop()
        for r in receivers:
            r.close()
        cameras.stop_current(app, wait_s=1)


def store_of(app):
    return current(app).pipe.store


def add_output(client, url, name="Control room", zones=None):
    r = client.post("/api/notify/outputs", json={"name": name, "url": url, "zones": zones or []})
    assert r.status_code == 201, r.text
    return r.json()


# ---- acceptance 1: events reach a receiver, zones route, a dead target does not hold anything up ----

def test_an_event_reaches_the_receiver_within_a_second_as_the_documented_json(served):
    app, client, new_receiver = served
    rx = new_receiver()
    add_output(client, rx.url)
    t0 = time.time()
    store_of(app).add(event(1))
    assert wait_for(lambda: rx.got, 1.0), "no JSON within 1 s"
    assert time.time() - t0 < 1.0
    body = rx.got[0]
    assert body["version"] == 1 and body["type"] == "alert" and body["id"] == "n001" and body["kind"] == "violation"
    assert body["camera"]["id"] == "cam01" and body["camera"]["zone"] == "gate"
    assert body["rule"] == {"id": "r1", "name": "Some rule", "type": "fire"} and body["message"] == "something happened"
    assert body["verified"] is None and body["snapshot_url"] is None and body["host"]["url"] is None
    assert body["time"].count(":") >= 2 and isinstance(body["ts"], float)
    h = {k.lower(): v for k, v in rx.headers[0].items()}
    assert h["x-sayguard-event"] == "alert" and h["x-sayguard-delivery"] and h["user-agent"].startswith("SayGuard/")
    assert h["content-type"].startswith("application/json")


def test_each_output_gets_only_its_zones(served):
    app, client, new_receiver = served
    a, b, everyone = new_receiver(), new_receiver(), new_receiver()
    zones = list((current(app).cfg.get("zones") or {}).keys())
    za, zb = "gate", "yard"
    assert za in zones and zb in zones
    add_output(client, a.url, "A", [za])
    add_output(client, b.url, "B", [zb])
    add_output(client, everyone.url, "all", [])                  # no zones: every zone
    store_of(app).add(event(1, zone=za))
    store_of(app).add(event(2, zone=zb))
    store_of(app).add(event(3, zone="warehouse"))
    assert wait_for(lambda: len(everyone.got) == 3)
    assert [g["id"] for g in a.got] == ["n001"] and [g["id"] for g in b.got] == ["n002"]
    assert sorted(g["id"] for g in everyone.got) == ["n001", "n002", "n003"]


def test_a_dead_target_does_not_slow_the_detection_loop_and_is_not_sent_again(served, monkeypatch):
    app, client, new_receiver = served
    dead = new_receiver()
    url = dead.url
    dead.close()                                             # nothing listens there any more
    add_output(client, url, "down")
    t0 = time.time()
    for i in range(20):
        store_of(app).add(event(i))                          # what the detection thread does: it must not wait
    assert time.time() - t0 < 1.0
    out = client.get("/api/notify").json()["outputs"][0]
    # a refused connection takes Windows about 2 s per try, and each alert is tried four times: be patient
    assert wait_for(lambda: client.get("/api/notify").json()["outputs"][0]["last_result"] == "failed", 40.0)
    # the target comes back: what it missed is not sent (no catch-up), only new alerts
    back = Receiver()
    try:
        # same port is not guaranteed free: point the output at the new receiver
        oid = client.get("/api/notify").json()["outputs"][0]["id"]
        assert client.patch(f"/api/notify/outputs/{oid}", json={"url": back.url}).status_code == 200
        time.sleep(0.3)
        assert back.got == []
        store_of(app).add(event(99))
        assert wait_for(lambda: back.got) and back.got[0]["id"] == "n099"
    finally:
        back.close()
    assert out["last_error"] is None or "://" not in out["last_error"]


def test_an_output_that_is_down_does_not_hold_up_the_others(served):
    app, client, new_receiver = served
    good = new_receiver()
    real = notify.send_once

    def slow_for_the_dead_one(url, body, send_type, delivery):
        if ":9/" in url:
            time.sleep(1.0)                                   # a target that takes its time to refuse
            return False, "timeout"
        return real(url, body, send_type, delivery)

    app.state.notifier._send = slow_for_the_dead_one
    add_output(client, "http://127.0.0.1:9/hook", "dead")
    add_output(client, good.url, "good")
    for i in range(3):
        store_of(app).add(event(i))
    assert wait_for(lambda: len(good.got) == 3, 2.0), "the healthy output waited for the dead one"


def test_a_retry_keeps_the_delivery_id_and_a_2xx_stops_it(served, monkeypatch):
    app, client, _ = served
    calls = []

    def flaky(url, body, send_type, delivery):
        calls.append(delivery)
        return (len(calls) >= 3, None if len(calls) >= 3 else "timeout")

    app.state.notifier._send = flaky
    add_output(client, "http://127.0.0.1:9/hook")
    store_of(app).add(event(1))
    assert wait_for(lambda: len(calls) == 3)
    time.sleep(0.2)
    assert len(calls) == 3 and len(set(calls)) == 1              # the same id on every try, and no more after a success
    assert client.get("/api/notify").json()["outputs"][0]["last_result"] == "ok"


def test_the_fourth_failure_gives_up(served):
    app, client, _ = served
    calls = []
    app.state.notifier._send = lambda *a: calls.append(1) or (False, "timeout")
    add_output(client, "http://127.0.0.1:9/hook")
    store_of(app).add(event(1))
    assert wait_for(lambda: client.get("/api/notify").json()["outputs"][0]["last_result"] == "failed")
    time.sleep(0.2)
    assert len(calls) == 1 + len(notify.BACKOFF_S)


# ---- the double-check of hard-hat alerts (INTERFACES section 11, "When to send") ----

def test_hard_hat_alerts_wait_for_the_verdict(served):
    app, client, new_receiver = served
    rx = new_receiver()
    add_output(client, rx.url)
    store = store_of(app)
    store.add(event(1, rule_type="no_helmet"))
    store.add(event(2, rule_type="no_helmet"))
    store.add(event(3, rule_type="no_helmet"))
    time.sleep(0.4)
    assert rx.got == []                                          # nothing goes out before the verdicts
    store.set_verified("n001", True, "wears none")
    store.set_verified("n002", False, "false alarm")
    store.set_verified("n003", None, "could not decide")
    assert wait_for(lambda: len(rx.got) == 2)
    by_id = {g["id"]: g for g in rx.got}
    assert set(by_id) == {"n001", "n003"} and by_id["n001"]["verified"] is True and by_id["n003"]["verified"] is None
    time.sleep(0.3)
    assert len(rx.got) == 2                                      # n002, a false alarm, was never sent


def test_no_verdict_in_time_sends_with_null_and_a_late_verdict_sends_again(served, monkeypatch):
    app, client, new_receiver = served
    monkeypatch.setattr(notify, "VERDICT_WAIT_S", 0.3)
    rx = new_receiver()
    add_output(client, rx.url)
    store_of(app).add(event(1, rule_type="no_helmet"))
    assert wait_for(lambda: rx.got, 4.0) and rx.got[0]["verified"] is None
    store_of(app).set_verified("n001", True, "late")
    assert wait_for(lambda: len(rx.got) == 2) and rx.got[1]["id"] == "n001" and rx.got[1]["verified"] is True
    d = [h.get("X-SayGuard-Delivery") or h.get("x-sayguard-delivery") for h in rx.headers]
    assert d[0] != d[1]                                          # a new send: a new delivery id, the same event id


def test_system_events_are_sent_with_type_system(served):
    app, client, new_receiver = served
    rx = new_receiver()
    add_output(client, rx.url)
    store_of(app).add(Event(id="s001", ts=time.time(), cam_id="cam01", cam_name="Gate", zone="gate", rule_id=CAMERA_OFFLINE,
                            rule_name="Camera offline", rule_type="camera_offline", severity="high", message="offline",
                            verified=None, extra={"reason": "lost"}))
    assert wait_for(lambda: rx.got)
    assert rx.got[0]["type"] == "system" and rx.got[0]["kind"] == "system" and rx.got[0]["extra"] == {"reason": "lost"}


# ---- acceptance 2 and the API ----

def test_the_test_button_sends_a_test_body_and_reports_what_the_receiver_said(served):
    app, client, new_receiver = served
    ok, bad = new_receiver(200), new_receiver(500)
    good_out, bad_out = add_output(client, ok.url, "good"), add_output(client, bad.url, "bad")
    r = client.post("/api/notify/test", json={"output": good_out["id"]})
    assert r.status_code == 200 and r.json() == {"ok": True, "error": None}
    assert ok.got[0]["type"] == "test" and ok.got[0]["id"].startswith("test_")
    assert {k.lower(): v for k, v in ok.headers[0].items()}["x-sayguard-event"] == "test"
    r2 = client.post("/api/notify/test", json={"output": bad_out["id"]})
    assert r2.json() == {"ok": False, "error": "HTTP 500"}
    assert client.post("/api/notify/test", json={"output": "nope"}).status_code == 404
    st = {o["id"]: o for o in client.get("/api/notify").json()["outputs"]}
    assert st[good_out["id"]]["last_result"] == "ok" and st[bad_out["id"]]["last_result"] == "failed"


def test_the_api_never_shows_the_url_and_refuses_bad_ones(served, env):
    app, client, new_receiver = served
    rx = new_receiver()
    secret_url = rx.url + "?token=S3cretToken"
    out = add_output(client, secret_url)
    text = json.dumps(client.get("/api/notify").json())
    assert "S3cretToken" not in text and "hook" not in text and out["url_origin"] == rx.url.split("/hook")[0]
    assert "S3cretToken" not in local_file(env, "t").read_text(encoding="utf-8")     # stored protected, not in clear
    for bad in ("file:///etc/passwd", "ftp://host/x", "javascript:alert(1)", "http://", "//host/x", "", "http://h\n/x"):
        r = client.post("/api/notify/outputs", json={"name": "x", "url": bad})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_output", bad
    assert client.post("/api/notify/outputs", json={"name": "x", "url": rx.url, "zones": ["nowhere"]}).status_code == 422
    assert client.post("/api/notify/outputs", json={"name": "", "url": rx.url}).status_code == 422
    assert client.post("/api/notify/outputs", json={"name": "x", "url": rx.url, "bogus": 1}).status_code == 422


def test_changing_and_deleting_an_output(served):
    app, client, new_receiver = served
    a, b = new_receiver(), new_receiver()
    out = add_output(client, a.url, "first", ["gate"])
    r = client.patch(f"/api/notify/outputs/{out['id']}", json={"name": "renamed", "zones": ["yard"]})
    assert r.status_code == 200 and r.json()["name"] == "renamed" and r.json()["zones"] == ["yard"]
    assert r.json()["url_origin"] == a.url.split("/hook")[0]            # no url in the PATCH: the stored one stays
    store_of(app).add(event(1, zone="gate"))
    time.sleep(0.3)
    assert a.got == []                                                    # the zone changed
    assert client.delete(f"/api/notify/outputs/{out['id']}").status_code == 204
    assert client.get("/api/notify").json()["outputs"] == []
    assert client.patch(f"/api/notify/outputs/{out['id']}", json={"name": "x"}).status_code == 404


def test_writes_need_the_login_but_reading_the_state_does_not(served):
    from fastapi.testclient import TestClient
    app, client, new_receiver = served
    rx = new_receiver()
    anonymous = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))      # the PC itself, not logged in
    assert anonymous.post("/api/notify/outputs", json={"name": "x", "url": rx.url}).status_code == 401
    assert anonymous.post("/api/notify/test", json={"output": "x"}).status_code == 401
    assert anonymous.get("/api/notify").status_code == 200


def test_a_failed_output_shows_on_the_plain_status_page_and_in_the_state(served):
    app, client, new_receiver = served
    rx = new_receiver(500)
    out = add_output(client, rx.url, "Control room")
    client.post("/api/notify/test", json={"output": out["id"]})
    s = client.get("/api/state").json()
    assert s["notify"][0]["last_result"] == "failed" and s["notify"][0]["last_error"] == "HTTP 500"
    d = client.get("/api/status/plain?lang=en").json()
    item = [i for i in d["items"] if i["component"] == "notify"]
    assert item and item[0]["level"] == "warning" and "Control room" in item[0]["text"] and rx.url not in json.dumps(d)
    assert "收不到" not in json.dumps(d) and client.get("/api/status/plain?lang=zh").json()["issues"]


def test_the_panel_is_wired_into_the_dashboard():
    from pathlib import Path
    web = Path(__file__).resolve().parent.parent / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "integrations.js").read_text(encoding="utf-8")
    assert html.index("/static/integrations.js") < html.index("/static/app.js") and 'id="btnIntegrations"' in html
    for path in ("/api/notify", "/api/notify/outputs", "/api/notify/test"):
        assert path in js
    assert "innerHTML" not in js


def test_the_webhook_token_never_reaches_the_log(served, caplog):
    import logging
    app, client, new_receiver = served
    rx = new_receiver()
    out = add_output(client, rx.url + "?token=S3cretToken")
    with caplog.at_level(logging.INFO):
        store_of(app).add(event(1))
        assert wait_for(lambda: rx.got, 2.0)
        assert client.post("/api/notify/test", json={"output": out["id"]}).json()["ok"] is True
    assert len(rx.got) >= 2
    assert "S3cretToken" not in caplog.text and "token=" not in caplog.text

"""B15 (#43): ONVIF cameras found with WS-Discovery, and a picked device's lowest-resolution stream.

Nothing here probes the real network.  Every discovery goes unicast to a fake responder on loopback
(SAYGUARD_ONVIF_PROBE_TARGET, set for every test by the autouse fixture), and every device is a fake ONVIF device
service on 127.0.0.1 (FakeOnvifDevice) that counts the requests carrying credentials.  Addresses inside answers are
127.0.0.x or from the documentation ranges (RFC 5737).  The end-to-end test reads a picture for real from B2's fake
cameras (skipped where mediamtx and FFmpeg are not installed, as on CI).
"""
from __future__ import annotations

import base64
import hashlib
import re
import socket
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sayguard import cameras, cctv, onvif
from sayguard.server import create_app
from tests.test_camera_api import FakePipe
from tests.test_camera_probe import fake_cameras, needs_binaries
from tests.test_cameras import env, local_file, make_app, served, write_config  # noqa: F401 (fixtures)

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
USER, PASSWORD = "admin", "Onvif-pa55:w@rd<&>"
REALM, NONCE = "IP Camera(FAKE)", "4f6e766966"
PROFILES = [("Profile_1", "mainStream", 1920, 1080), ("Profile_2", "subStream", 640, 360),
            ("Profile_3", "thirdStream", 1280, 720)]


@pytest.fixture(autouse=True)
def nowhere(monkeypatch):
    """No test here may reach the multicast group: by default a discovery goes to a loopback port nothing listens on."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv(onvif.PROBE_TARGET_ENV, f"127.0.0.1:{port}")
    monkeypatch.setattr(onvif, "MULTICAST", ("127.0.0.1", port))     # even a slip would stay on this PC


# ---------------------------------------------------------------------------- a fake ONVIF device on 127.0.0.1
def soap(inner: str) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?><env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:ter="http://www.onvif.org/ver10/error">'
            f"<env:Body>{inner}</env:Body></env:Envelope>").encode("utf-8")


def fault(sub: str) -> bytes:
    return soap("<env:Fault><env:Code><env:Value>env:Sender</env:Value><env:Subcode>"
                f"<env:Value>{sub}</env:Value></env:Subcode></env:Code>"
                "<env:Reason><env:Text xml:lang=\"en\">refused</env:Text></env:Reason></env:Fault>")


NOT_AUTHORIZED = fault("ter:NotAuthorized")


class FakeOnvifDevice:
    """An ONVIF device service (and media service) on 127.0.0.1.  login: "wsse" (WS-Security UsernameToken digest, a
    NotAuthorized fault otherwise, as Hikvision answers), "digest" (HTTP Digest, 401 with a challenge otherwise) or
    "none".  GetSystemDateAndTime never needs a login (ONVIF's PRE_AUTH).  The device's clock runs skew_s ahead, and a
    UsernameToken whose Created is more than 5 minutes off it is refused.  stream(token, port) gives each profile's
    stream URL; media_xaddr, if set, is the media service address GetCapabilities gives.  Records every request."""

    def __init__(self, login="wsse", profiles=PROFILES, stream=None, media_xaddr=None, skew_s=0.0,
                 profiles_xml=None, user=USER, password=PASSWORD):
        self.login, self.profiles, self.skew_s = login, profiles, skew_s
        self.user, self.password = user, password
        self.stream = stream or (lambda token, port: f"rtsp://127.0.0.1:8554/Streaming/Channels/{token[-1]}02")
        self.media_xaddr, self.profiles_xml = media_xaddr, profiles_xml
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.handle(self, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.xaddr = f"http://127.0.0.1:{self.port}/onvif/device_service"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    @property
    def with_credentials(self) -> list[dict]:
        return [r for r in self.requests if r["wsse"] or r["http_auth"]]

    @property
    def ops(self) -> list[str]:
        return [r["op"] for r in self.requests]

    # -------------------------------------------------------------- authentication
    def _wsse_ok(self, root: ET.Element) -> bool:
        tok = next((e for e in root.iter() if e.tag.endswith("}UsernameToken")), None)
        if tok is None:
            return False
        get = {e.tag.rsplit("}", 1)[-1]: (e.text or "") for e in tok}
        created = get.get("Created", "")
        try:
            when = time.mktime(time.strptime(created, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        except ValueError:
            return False
        if abs(when - (time.time() + self.skew_s)) > 300:
            return False
        want = base64.b64encode(hashlib.sha1(base64.b64decode(get.get("Nonce", "")) + created.encode()
                                             + self.password.encode()).digest()).decode()
        return get.get("Username") == self.user and get.get("Password") == want

    def _digest_ok(self, header: str, path: str) -> bool:
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', header or ""))
        if not header.startswith("Digest ") or p.get("username") != self.user:
            return False
        ha1 = hashlib.md5(f"{self.user}:{REALM}:{self.password}".encode()).hexdigest()
        ha2 = hashlib.md5(f"POST:{path}".encode()).hexdigest()
        want = hashlib.md5(f"{ha1}:{NONCE}:{p.get('nc')}:{p.get('cnonce')}:auth:{ha2}".encode()).hexdigest()
        return p.get("response") == want

    # -------------------------------------------------------------- answers
    def handle(self, h: BaseHTTPRequestHandler, body: bytes):
        root = ET.fromstring(body)
        payload = next(e for e in root.iter() if e.tag.endswith("}Body"))
        op = payload[0].tag.rsplit("}", 1)[-1]
        wsse = b"UsernameToken" in body
        auth = h.headers.get("Authorization") or ""
        self.requests.append({"op": op, "path": h.path, "wsse": wsse, "http_auth": bool(auth), "body": body,
                              "authorization": auth})

        def send(status: int, data: bytes, headers=()):
            h.send_response(status)
            h.send_header("Content-Type", "application/soap+xml; charset=utf-8")
            for k, v in headers:
                h.send_header(k, v)
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)

        if op != "GetSystemDateAndTime":
            if self.login == "wsse" and not self._wsse_ok(root):
                return send(400, NOT_AUTHORIZED)
            if self.login == "digest" and not self._digest_ok(auth, h.path):
                return send(401, b"", [("WWW-Authenticate", f'Digest realm="{REALM}", qop="auth", nonce="{NONCE}"')])
        if op == "GetSystemDateAndTime":
            t = time.gmtime(time.time() + self.skew_s)
            return send(200, soap(
                "<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:UTCDateTime>"
                f"<tt:Time><tt:Hour>{t.tm_hour}</tt:Hour><tt:Minute>{t.tm_min}</tt:Minute>"
                f"<tt:Second>{t.tm_sec}</tt:Second></tt:Time><tt:Date><tt:Year>{t.tm_year}</tt:Year>"
                f"<tt:Month>{t.tm_mon}</tt:Month><tt:Day>{t.tm_mday}</tt:Day></tt:Date>"
                "</tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>"))
        if op == "GetCapabilities":
            media = self.media_xaddr or f"http://127.0.0.1:{self.port}/onvif/Media"
            return send(200, soap(f"<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Media><tt:XAddr>{media}"
                                  "</tt:XAddr></tt:Media></tds:Capabilities></tds:GetCapabilitiesResponse>"))
        if op == "GetProfiles":
            if self.profiles_xml is not None:
                return send(200, self.profiles_xml)
            return send(200, soap("<trt:GetProfilesResponse>" + "".join(
                f'<trt:Profiles token="{tok}" fixed="true"><tt:Name>{name}</tt:Name>'
                f'<tt:VideoEncoderConfiguration token="V{tok}"><tt:Name>enc</tt:Name><tt:Encoding>H264</tt:Encoding>'
                f"<tt:Resolution><tt:Width>{w}</tt:Width><tt:Height>{hh}</tt:Height></tt:Resolution>"
                "</tt:VideoEncoderConfiguration></trt:Profiles>" for tok, name, w, hh in self.profiles)
                + "</trt:GetProfilesResponse>"))
        if op == "GetStreamUri":
            token = next(e for e in payload.iter() if e.tag.endswith("}ProfileToken")).text
            uri = self.stream(token, self.port).replace("&", "&amp;")
            return send(200, soap(f"<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>{uri}</tt:Uri>"
                                  "<tt:Timeout>PT60S</tt:Timeout></trt:MediaUri></trt:GetStreamUriResponse>"))
        return send(400, fault("ter:ActionNotSupported"))


@pytest.fixture
def device():
    made = []

    def make(**kw) -> FakeOnvifDevice:
        made.append(FakeOnvifDevice(**kw))
        return made[-1]
    yield make
    for d in made:
        d.close()


# ---------------------------------------------------------------------------- a fake WS-Discovery responder
def probe_matches(relates: str, scopes: str, xaddrs: str) -> bytes:
    """A ProbeMatches answer in the shape ONVIF cameras send (written for these tests)."""
    return ('<?xml version="1.0" encoding="UTF-8"?><SOAP-ENV:Envelope '
            'xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
            'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
            'xmlns:dn="http://www.onvif.org/ver10/network/wsdl" xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
            f"<SOAP-ENV:Header><wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID>"
            f"<wsa:RelatesTo>{relates}</wsa:RelatesTo>"
            "<wsa:To>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:To>"
            "<wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatches</wsa:Action></SOAP-ENV:Header>"
            "<SOAP-ENV:Body><d:ProbeMatches><d:ProbeMatch><wsa:EndpointReference>"
            f"<wsa:Address>urn:uuid:{uuid.uuid4()}</wsa:Address></wsa:EndpointReference>"
            "<d:Types>dn:NetworkVideoTransmitter tds:Device</d:Types>"
            f"<d:Scopes>{scopes}</d:Scopes><d:XAddrs>{xaddrs}</d:XAddrs>"
            "<d:MetadataVersion>10</d:MetadataVersion></d:ProbeMatch></d:ProbeMatches></SOAP-ENV:Body>"
            "</SOAP-ENV:Envelope>").encode("utf-8")


HIK_SCOPES = ("onvif://www.onvif.org/type/video_encoder onvif://www.onvif.org/Profile/Streaming "
              "onvif://www.onvif.org/name/HIKVISION%20DS-2CD2143G0-I onvif://www.onvif.org/hardware/DS-2CD2143G0-I "
              "onvif://www.onvif.org/location/city/hangzhou")
DAHUA_SCOPES = ("onvif://www.onvif.org/type/Network_Video_Transmitter onvif://www.onvif.org/name/Dahua "
                "onvif://www.onvif.org/hardware/IPC-HFW2431S-S-S2")
PLAIN_SCOPES = "onvif://www.onvif.org/name/IPC onvif://www.onvif.org/hardware/50H20L"


class FakeDiscovery:
    """Answers WS-Discovery Probes sent unicast to 127.0.0.1:<port>.  Each device answers from its own loopback address
    (devices: [(ip, scopes, xaddrs)]; "{port}" in xaddrs is replaced by device_port); raw answers go out as given.
    Records every Probe it got."""

    def __init__(self, devices=(), raw=(), port=0, device_port=80):
        self.devices, self.raw, self.device_port = list(devices), list(raw), device_port
        self.probes: list[bytes] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", port))
        self.port = self.sock.getsockname()[1]
        self.senders = {}
        for ip, _, _ in self.devices:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((ip, 0))         # 127.0.0.2 and up: Windows and Linux route all of 127/8 to loopback
            self.senders[ip] = s
        self.stop = False
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        self.sock.settimeout(0.2)
        while not self.stop:
            try:
                data, peer = self.sock.recvfrom(65535)
            except OSError:
                continue
            self.probes.append(data)
            mid = re.search(rb"<a:MessageID>([^<]+)</a:MessageID>", data)
            relates = mid.group(1).decode() if mid else ""
            for ip, scopes, xaddrs in self.devices:
                self.senders[ip].sendto(probe_matches(relates, scopes, xaddrs.replace("{port}", str(self.device_port))),
                                        peer)
            for r in self.raw:
                self.sock.sendto(r(relates) if callable(r) else r, peer)

    def close(self):
        self.stop = True
        self.sock.close()
        for s in self.senders.values():
            s.close()


@pytest.fixture
def responder(monkeypatch):
    made = []

    def make(*a, **kw) -> FakeDiscovery:
        try:
            made.append(FakeDiscovery(*a, **kw))
        except OSError as e:          # a system without 127.0.0.2 (macOS)
            pytest.skip(f"cannot bind a second loopback address: {e}")
        monkeypatch.setenv(onvif.PROBE_TARGET_ENV, f"127.0.0.1:{made[-1].port}")
        return made[-1]
    yield make
    for r in made:
        r.close()


# ---------------------------------------------------------------------------- acceptance 1: parsing a ProbeMatch
def test_a_probe_match_gives_the_ip_the_likely_brand_and_the_device_service():
    """#43 acceptance 1: a sample ProbeMatch.  The XAddr on another host (and the IPv6 one) is never used: the device
    is reached on the address that answered."""
    data = probe_matches("urn:uuid:1", HIK_SCOPES,
                         "http://192.0.2.99/onvif/device_service http://198.51.100.64:8080/onvif/device_service "
                         "http://[fe80::1]/onvif/device_service")
    assert onvif.device_from_reply(data, "198.51.100.64", "urn:uuid:1") == {
        "ip": "198.51.100.64", "brand": "hikvision", "name": "HIKVISION DS-2CD2143G0-I", "model": "DS-2CD2143G0-I",
        "xaddr": "http://198.51.100.64:8080/onvif/device_service"}
    only_other = probe_matches("urn:uuid:1", DAHUA_SCOPES, "http://192.0.2.99/onvif/device_service")
    dev = onvif.device_from_reply(only_other, "198.51.100.65", "urn:uuid:1")
    assert (dev["brand"], dev["model"]) == ("dahua", "IPC-HFW2431S-S-S2")
    assert dev["xaddr"] == "http://198.51.100.65/onvif/device_service"          # the default address, same host


@pytest.mark.parametrize("scopes, brand", [
    (HIK_SCOPES, "hikvision"), (DAHUA_SCOPES, "dahua"), (PLAIN_SCOPES, ""),
    ("onvif://www.onvif.org/name/UNV onvif://www.onvif.org/hardware/IPC322LB", "uniview"),
    ("onvif://www.onvif.org/mfr/Hanwha%20Vision onvif://www.onvif.org/hardware/XNO-6080R", "hanwha"),
    ("onvif://www.onvif.org/name/VIVOTEK onvif://www.onvif.org/hardware/FD9189", "vivotek"),
])
def test_the_brand_is_guessed_from_the_scopes(scopes, brand):
    assert onvif.likely_brand(onvif._scopes(scopes)) == brand


def test_an_answer_to_another_probe_is_ignored():
    data = probe_matches("urn:uuid:other", HIK_SCOPES, "http://192.0.2.64/onvif/device_service")
    assert onvif.device_from_reply(data, "192.0.2.64", "urn:uuid:mine") is None


@pytest.mark.parametrize("doc", [
    b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><l>&b;</l>',
    b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///C:/Windows/win.ini">]><x>&e;</x>',
    b'<?xml version="1.0"?><!DOCTYPE x SYSTEM "http://192.0.2.1/evil.dtd"><x/>',
    "<?xml version='1.0' encoding='UTF-16'?><!DOCTYPE x [<!ENTITY a 'b'>]><x>&a;</x>".encode("utf-16"),
    b"<x><unclosed></x>",
    b'<?xml version="1.0" encoding="x-unknown"?><x/>',      # review r1: a LookupError, which was a 500
])
def test_xml_with_a_doctype_or_broken_xml_is_refused(doc):
    with pytest.raises(ValueError):
        onvif.parse_xml(doc)


def test_oversized_answers_and_long_names_are_cut():
    big = probe_matches("urn:uuid:1", HIK_SCOPES + " " + "x" * onvif.REPLY_MAX, "http://192.0.2.64/onvif/device_service")
    assert onvif.device_from_reply(big, "192.0.2.64", "urn:uuid:1") is None
    long_name = "onvif://www.onvif.org/name/" + "A%0D%0Ab" * 50
    dev = onvif.device_from_reply(probe_matches("urn:uuid:1", long_name, ""), "192.0.2.64", "urn:uuid:1")
    assert len(dev["name"]) == onvif.TEXT_MAX and "\r" not in dev["name"] and "\n" not in dev["name"]


# ---------------------------------------------------------------------------- discovery against a fake responder
def test_discovery_lists_each_device_once_in_ip_order(responder):
    r = responder([("127.0.0.3", PLAIN_SCOPES, ""), ("127.0.0.2", HIK_SCOPES,
                   "http://127.0.0.2:{port}/onvif/device_service http://192.0.2.99/onvif/device_service")],
                  device_port=8899)
    t0 = time.monotonic()
    res = onvif.discover(wait_s=1.0)
    assert time.monotonic() - t0 < 2.0
    assert res == {"more": False, "devices": [
        {"ip": "127.0.0.2", "brand": "hikvision", "name": "HIKVISION DS-2CD2143G0-I", "model": "DS-2CD2143G0-I",
         "xaddr": "http://127.0.0.2:8899/onvif/device_service"},
        {"ip": "127.0.0.3", "brand": "", "name": "IPC", "model": "50H20L",
         "xaddr": "http://127.0.0.3/onvif/device_service"}]}
    # the Probe was sent twice (UDP may lose one), asks for ONVIF video devices, and carries no credentials
    assert len(r.probes) == 2 and r.probes[0] == r.probes[1]
    assert b"dn:NetworkVideoTransmitter" in r.probes[0] and b"Password" not in r.probes[0]


def test_garbage_and_hostile_answers_are_skipped(responder):
    r = responder([("127.0.0.2", HIK_SCOPES, "")], raw=[
        b"not xml at all",
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>',
        lambda relates: b"x" * 40000])
    res = onvif.discover(wait_s=0.8)
    assert [d["ip"] for d in res["devices"]] == ["127.0.0.2"] and r.probes


def test_no_answer_finds_nothing_within_the_wait():
    t0 = time.monotonic()
    assert onvif.discover(wait_s=0.5) == {"devices": [], "more": False}
    assert time.monotonic() - t0 < 1.5


def test_the_device_count_is_capped(responder):
    responder([(f"127.0.0.{i}", PLAIN_SCOPES, "") for i in range(2, 6)])
    res = onvif.discover(wait_s=0.8, max_devices=2)
    assert [d["ip"] for d in res["devices"]] == ["127.0.0.2", "127.0.0.3"] or len(res["devices"]) == 2
    assert res["more"] is True


def test_a_bad_probe_target_sends_nothing(monkeypatch):
    monkeypatch.setenv(onvif.PROBE_TARGET_ENV, "camera.example:3702")
    monkeypatch.setattr(onvif, "_sockets", lambda target: pytest.fail("a socket was opened"))
    assert onvif.discover(wait_s=0.2) == {"devices": [], "more": False}


def test_the_probe_goes_out_only_on_private_interfaces(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_DGRAM, 0, "", (a, 0)) for a in
        ("192.168.1.20", "8.8.8.8", "127.0.0.1", "169.254.3.4", "10.1.2.3", "192.168.1.20", "192.0.2.11")])
    got = onvif.lan_interfaces()
    assert "192.168.1.20" in got and "10.1.2.3" in got and got.count("192.168.1.20") == 1
    assert "192.0.2.11" in got          # the demo laptops' cable (lead, #43): a documentation range, not public
    assert not {"8.8.8.8", "127.0.0.1", "169.254.3.4"} & set(got)


# ---------------------------------------------------------------------------- the stream of a picked device
def test_the_lowest_resolution_profile_is_the_sub_stream(device):
    d = device(login="wsse", skew_s=7200)          # its clock two hours ahead: Created follows the device's clock
    res = onvif.stream_uri(d.xaddr, USER, PASSWORD)
    assert res == {"ok": True, "ip": "127.0.0.1", "uri": "rtsp://127.0.0.1:8554/Streaming/Channels/202",
                   "width": 640, "height": 360, "profile": "subStream", "profiles": 3, "rewritten": False}
    assert d.ops == ["GetSystemDateAndTime", "GetCapabilities", "GetCapabilities", "GetProfiles", "GetStreamUri"]
    assert [r["path"] for r in d.requests][-2:] == ["/onvif/Media", "/onvif/Media"]       # the media service
    sent = b"".join(r["body"] for r in d.requests)
    assert PASSWORD.encode() not in sent and b"PasswordText" not in sent and b"#PasswordDigest" in sent


def test_a_wrong_password_is_sent_once_and_stops_everything(device):
    d = device(login="wsse")
    res = onvif.stream_uri(d.xaddr, USER, "wrong-pass")
    assert res == {"ok": False, "code": "bad_credentials", "ip": "127.0.0.1"}
    assert len(d.with_credentials) == 1 and d.ops[-1] == "GetCapabilities"


def test_no_password_for_a_device_that_asks_for_one_sends_nothing(device):
    d = device(login="wsse")
    assert onvif.stream_uri(d.xaddr, "", "")["code"] == "needs_login" and d.with_credentials == []


def test_http_digest_is_answered_once(device):
    d = device(login="digest")
    res = onvif.stream_uri(d.xaddr, USER, PASSWORD)
    assert res["ok"] and res["uri"].endswith("/Streaming/Channels/202")
    answered = [r["authorization"] for r in d.requests if r["authorization"]]
    assert answered and all(a.startswith("Digest ") and PASSWORD not in a for a in answered)
    d2 = device(login="digest")
    assert onvif.stream_uri(d2.xaddr, USER, "wrong")["code"] == "bad_credentials" and len(d2.with_credentials) == 1


def test_a_device_without_a_login_never_gets_the_credentials(device):
    d = device(login="none")
    assert onvif.stream_uri(d.xaddr, USER, PASSWORD)["ok"] and d.with_credentials == []


def test_other_hosts_in_the_answers_are_replaced_by_the_device(device):
    """A media service or stream on another host would take the credentials there: both are moved to the device."""
    d = device(login="wsse", media_xaddr="http://192.0.2.10:{}/onvif/Media",
               stream=lambda token, port: f"rtsp://192.0.2.10:554/Streaming/Channels/{token[-1]}02?transportmode=unicast")
    d.media_xaddr = d.media_xaddr.format(d.port)
    res = onvif.stream_uri(d.xaddr, USER, PASSWORD, budget_s=10)
    assert res["ok"] and res["rewritten"]
    assert res["uri"] == "rtsp://127.0.0.1:554/Streaming/Channels/202?transportmode=unicast"
    assert d.ops[-2:] == ["GetProfiles", "GetStreamUri"]                 # asked here, not at 192.0.2.10


def test_a_stream_url_with_credentials_is_not_taken(device):
    d = device(login="none", stream=lambda token, port: "rtsp://127.0.0.1:554/user=admin&password=x&channel=1&stream=1.sdp")
    assert onvif.stream_uri(d.xaddr, USER, PASSWORD)["code"] == "uri_has_credentials"
    d = device(login="none", stream=lambda token, port: "file:///C:/Windows/win.ini")
    assert onvif.stream_uri(d.xaddr)["code"] == "no_profile"


def test_hostile_or_empty_profiles(device):
    d = device(login="none", profiles_xml=b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    assert onvif.stream_uri(d.xaddr)["code"] == "not_onvif"
    d = device(login="none", profiles=[])
    assert onvif.stream_uri(d.xaddr)["code"] == "no_profile"


def test_nothing_at_the_address_is_unreachable_and_a_web_page_is_not_onvif():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))           # held, not listening: the connect is refused, and no other test gets the port
        res = onvif.stream_uri(f"http://127.0.0.1:{s.getsockname()[1]}/onvif/device_service")
    assert res["code"] == "unreachable", res

    class Page(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            # read the request first: Windows resets a socket closed with unread data, and the answer could be lost
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(404)
            self.send_header("Content-Length", "9")
            self.end_headers()
            self.wfile.write(b"not found")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert onvif.stream_uri(f"http://127.0.0.1:{srv.server_address[1]}/onvif/device_service")["code"] == "not_onvif"
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_device_that_answers_a_byte_at_a_time_is_cut_off_at_the_budget():
    """Review r1: the read timeout is per read, so a device sending a byte every 0.5 s would hold the probe lock for
    ever; the connection is cut when the budget runs out."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    stop = threading.Event()

    def drip():
        conn, _ = srv.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/soap+xml\r\nContent-Length: 1000\r\n\r\n")
            while not stop.is_set():
                try:
                    conn.sendall(b" ")
                except OSError:
                    return
                time.sleep(0.5)
    threading.Thread(target=drip, daemon=True).start()
    try:
        t0 = time.monotonic()
        res = onvif.stream_uri(f"http://127.0.0.1:{srv.getsockname()[1]}/onvif/device_service", budget_s=2.0)
        took = time.monotonic() - t0
    finally:
        stop.set()
        srv.close()
    assert res["code"] == "no_answer" and took < 3.5, (res, took)


# ---------------------------------------------------------------------------- through the API
@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    # a browser on the SayGuard PC: this config (no local_file) has no login and answers loopback peers only
    return TestClient(create_app(FakePipe()), base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


def test_the_api_finds_the_devices_and_gets_the_stream(api, responder, device):
    d = device(login="wsse")
    responder([("127.0.0.1", HIK_SCOPES, "http://127.0.0.1:{port}/onvif/device_service")], device_port=d.port)
    found = api.post("/api/cameras/onvif-discover", json={})
    assert found.status_code == 200, found.text
    (dev,) = found.json()["devices"]
    assert (dev["ip"], dev["brand"], dev["xaddr"]) == ("127.0.0.1", "hikvision", d.xaddr)
    res = api.post("/api/cameras/onvif-stream", json={"xaddr": dev["xaddr"], "user": USER, "password": PASSWORD})
    assert res.status_code == 200 and res.json()["ok"] and res.json()["width"] == 640
    assert "pa55" not in res.text and not cameras._probe_lock.locked()


@pytest.mark.parametrize("body, code", [
    ({"xaddr": "http://camera.example/onvif/device_service"}, "invalid_xaddr"),
    ({"xaddr": "http://admin:x@127.0.0.1/onvif/device_service"}, "invalid_xaddr"),
    ({"xaddr": "file:///C:/Windows/win.ini"}, "invalid_xaddr"),
    ({"xaddr": "http://127.0.0.1/onvif", "user": "admin\r\nX-Evil: 1"}, "invalid_credentials"),
    ({"xaddr": "http://127.0.0.1/" + "a" * 3000}, "field_too_long"),
])
def test_the_api_refuses_addresses_and_fields_it_cannot_use(api, body, code):
    res = api.post("/api/cameras/onvif-stream", json=body)
    assert res.status_code == 422 and res.json()["detail"]["code"] == code


@pytest.mark.parametrize("path, body", [("/api/cameras/onvif-discover", {}),
                                        ("/api/cameras/onvif-stream", {"xaddr": "http://127.0.0.1/onvif"})])
def test_the_onvif_requests_hold_the_probe_lock(api, responder, path, body):
    r = responder([("127.0.0.2", HIK_SCOPES, "")])
    assert cameras._probe_lock.acquire(blocking=False)
    try:
        res = api.post(path, json=body)
        assert res.status_code == 409 and res.json()["detail"]["code"] == "probe_busy" and r.probes == []
    finally:
        cameras._probe_lock.release()


def test_the_onvif_requests_need_a_login_and_hold_no_write_gate(served):
    app, _ = served
    for path in ("/api/cameras/onvif-discover", "/api/cameras/onvif-stream"):
        assert not cameras.takes_shared_hold("POST", path)
        stranger = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))   # not logged in
        assert stranger.post(path, json={"xaddr": "http://127.0.0.1/onvif"}).status_code == 401


# ---------------------------------------------------------------------------- the dashboard
FORM = APP[APP.index("function cameraForm("):APP.index("async function openAddCamera(")]


def test_the_dialog_finds_devices_and_fills_in_the_one_picked():
    assert 'api("/api/cameras/onvif-discover"' in FORM and 'api("/api/cameras/onvif-stream"' in FORM
    use = FORM[FORM.index("function useOnvifDevice("):]
    use = use[:use.index("\n    }\n")]
    assert "inpIp.value" in use and "selBrand.value" in use and "clearResult()" in use
    # the browser run showed an earlier pick's button and wrong-password line under "nothing found": a search clears them
    find = FORM[FORM.index("btnOnvif.addEventListener("):]
    find = find[:find.index('api("/api/cameras/onvif-discover"')]
    assert "onvifDevice = null" in find and "btnOnvifStream.hidden = true" in find and "clearResult()" in find


def test_the_hikvision_note_and_the_way_back_to_the_brand_presets():
    """#43: the screen says Hikvision turns ONVIF off from v5.5.0, and when nothing is found it leads back to the
    brand presets (a button that puts the brand list in front)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_i18n
    EN, ZH = (check_i18n.lang_keys(APP, lang, check_i18n.table_span(APP, "I18N")) for lang in ("en", "zh"))
    for table in (EN, ZH):
        assert "v5.5.0" in table["cam_onvif_note"] and "v5.5.0" in table["cam_onvif_none"]
    assert "品牌範本" in ZH["cam_onvif_none"] and "brand preset" in EN["cam_onvif_none"]
    back = FORM[FORM.index('t("cam_onvif_to_brand")'):]
    assert "selBrand.focus(" in back[:back.index("})")]


def test_every_code_a_stream_request_answers_is_translated():
    from tests.test_camera_dialog import EN, ZH
    src = (ROOT / "sayguard" / "onvif.py").read_text(encoding="utf-8")
    assert set(re.findall(r'OnvifError\("([a-z_]+)"\)', src)) == set(onvif.STREAM_CODES)
    for code in onvif.STREAM_CODES:
        assert f"cam_onvif_err_{code}" in EN and f"cam_onvif_err_{code}" in ZH, code
    assert "cam_err_invalid_xaddr" in EN and "cam_err_invalid_xaddr" in ZH


# ---------------------------------------------------------------------------- end to end: B2's fake camera
@needs_binaries
def test_the_onvif_stream_of_a_fake_device_plays_from_b2s_fake_camera(tmp_path, device):
    """#43 acceptance 2, the server's half, without a real camera: a fake ONVIF device whose sub-stream is B2's fake
    Hikvision camera (mediamtx); the URL GetStreamUri gave, tested as the dialog tests a custom URL, shows a picture."""
    with fake_cameras(tmp_path, "hikvision", "h264") as port:
        d = device(login="wsse", stream=lambda token, _: f"rtsp://127.0.0.1:{port}/Streaming/Channels/10{token[-1]}")
        d.profiles = [("Profile_1", "mainStream", 1920, 1080), ("Profile_2", "subStream", 320, 180)]
        res = onvif.stream_uri(d.xaddr, USER, PASSWORD)
        assert res["ok"] and res["uri"] == f"rtsp://127.0.0.1:{port}/Streaming/Channels/102"   # B2's sub-stream
        url = cameras._probe_url(cameras.CameraTestIn(brand="custom", ip=res["uri"], user="admin", password="pa-ss"))
        probe = cctv.probe_camera_connection(url, 8.0, blur=False)
    assert probe["ok"] and (probe["width"], probe["height"]) == (320, 180)


# ---------------------------------------------------------------------------- run the fakes by hand
def main(argv: list[str] | None = None) -> int:
    """A fake ONVIF camera on 127.0.0.1 until Ctrl+C, for a manual run or a demo without an ONVIF camera (B15):

        python -m tests.test_camera_onvif --probe-port 37020 --rtsp rtsp://127.0.0.1:8554

    and SayGuard started with SAYGUARD_ONVIF_PROBE_TARGET=127.0.0.1:37020, so its Probe comes here, not onto the
    network.  Its streams are B2's fake Hikvision camera's (scripts/fake_cameras.py --brand hikvision): profile 2 (the
    lowest resolution, 640x360) is /Streaming/Channels/102."""
    import argparse
    p = argparse.ArgumentParser(prog="python -m tests.test_camera_onvif", description=main.__doc__.split("\n")[0])
    p.add_argument("--probe-port", type=int, default=37020, help="UDP port on 127.0.0.1 the Probe goes to")
    p.add_argument("--rtsp", default="rtsp://127.0.0.1:8554", help="where B2's fake Hikvision camera serves")
    p.add_argument("--login", choices=("wsse", "digest", "none"), default="wsse")
    p.add_argument("--user", default="admin")
    p.add_argument("--password", default="")
    a = p.parse_args(argv)
    dev = FakeOnvifDevice(login=a.login, user=a.user, password=a.password,
                          stream=lambda token, _: f"{a.rtsp.rstrip('/')}/Streaming/Channels/10{token[-1]}")
    scopes = "onvif://www.onvif.org/name/SayGuard%20fake%20Hikvision onvif://www.onvif.org/hardware/FAKE-ONVIF"
    disc = FakeDiscovery([("127.0.0.1", scopes, "http://127.0.0.1:{port}/onvif/device_service")],
                         port=a.probe_port, device_port=dev.port)
    print(f"fake ONVIF camera: Probe to 127.0.0.1:{disc.port}, device service {dev.xaddr}; Ctrl+C stops", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        disc.close()
        dev.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

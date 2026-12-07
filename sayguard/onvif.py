"""ONVIF: find cameras on the LAN and ask one for its lower-resolution stream (B15, #43).

discover()     a WS-Discovery Probe for ONVIF video devices (UDP multicast 239.255.255.250:3702), answers
               collected for DISCOVERY_WAIT_S: each device's IP address, likely brand, name and model, and the
               address of its ONVIF device service.
stream_uri()   GetSystemDateAndTime, GetCapabilities, GetProfiles and GetStreamUri on the device the owner picked:
               the stream of its lowest-resolution profile, as the sub-stream.

Only reads.  The Probe and these four calls change nothing on a device.  Everything a device sends is untrusted:
- answers are capped in size (REPLY_MAX, SOAP_MAX) and in number (MAX_DEVICES, MAX_PROFILES);
- XML with a DOCTYPE is refused, so no entity (internal or external) is ever expanded;
- a device's service and stream addresses are used only on the host that answered (another host is replaced by it);
- credentials go only to the device the owner picked: each call is first sent without them, and only a call the
  device refuses without a login is sent again with them, once.  A refusal of that one try stops everything
  (bad_credentials), so a wrong password counts as one failed login on the device, as in B9's NVR scan.
Passwords never travel in clear text here: WS-Security UsernameToken with PasswordDigest, plus HTTP Digest (or Basic,
when that is all the device offers, as the RTSP check does) when the device asks for it.

Tests and the manual run never probe the real network: SAYGUARD_ONVIF_PROBE_TARGET=127.0.0.1:<port> sends the Probe
unicast to that address (a fake responder) instead of the multicast group.  A value that is not an IP address and a
port sends nothing at all.  Interfaces only: docs/INTERFACES.md section 3.
"""
from __future__ import annotations

import base64
import calendar
import hashlib
import http.client
import ipaddress
import logging
import os
import re
import select
import socket
import ssl
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from xml.parsers import expat
from xml.sax.saxutils import escape
from urllib.parse import unquote, urlsplit, urlunsplit

from .cctv import CAMERA_TEMPLATES, CONTROL_CHARS, FieldError, _authorization, _challenges, check_stream_url
from .sources import redact

log = logging.getLogger("sayguard.onvif")

MULTICAST = ("239.255.255.250", 3702)
PROBE_TARGET_ENV = "SAYGUARD_ONVIF_PROBE_TARGET"
DISCOVERY_WAIT_S = 3.0      # how long answers are collected (Windows lets unicast answers to a multicast in for 3 s)
PROBE_AGAIN_S = 0.25        # the Probe is sent a second time after this (UDP may lose one; same MessageID)
MAX_DEVICES = 64            # devices one discovery lists (as many as one POST /api/cameras/batch adds)
MAX_INTERFACES = 8          # network interfaces a Probe goes out on
REPLY_MAX = 32768           # bytes of one ProbeMatches datagram; a bigger one is dropped
SOAP_MAX = 262144           # bytes of one SOAP answer; a bigger one counts as not ONVIF
MAX_PROFILES = 32           # media profiles read from one GetProfiles answer
TEXT_MAX = 80               # characters of a name, model or profile name passed on to the dashboard
XADDR_MAX = 512             # characters of one service address
CONNECT_TIMEOUT_S = 4.0
READ_TIMEOUT_S = 6.0        # each read; the whole answer is bounded by the budget
STREAM_BUDGET_S = 20.0      # stream_uri() ends within this: no request starts after it, a running one is cut off

NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"
NS_WSA = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
NS_WSD = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
NS_DN = "http://www.onvif.org/ver10/network/wsdl"
NS_TDS = "http://www.onvif.org/ver10/device/wsdl"
NS_TRT = "http://www.onvif.org/ver10/media/wsdl"
NS_TT = "http://www.onvif.org/ver10/schema"
NS_WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
NS_WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PASSWORD_DIGEST = ("http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
                   "#PasswordDigest")
BASE64_BINARY = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"
DEFAULT_SERVICE_PATH = "/onvif/device_service"      # where ONVIF puts the device service

# SOAP fault codes that mean "log in" or "wrong login" (ONVIF's ter:NotAuthorized, WS-Security's own)
AUTH_FAULTS = ("notauthorized", "unauthorized", "failedauthentication", "invalidsecurity")

# The likely brand, from a device's name, hardware and manufacturer scopes; first match wins.  Only a guess, shown
# as one: the owner can change the brand before testing.
BRAND_HINTS = (
    ("hikvision", re.compile(r"hikvision|\bds-\d", re.I)),
    ("dahua", re.compile(r"dahua|\bdh-|\bipc-h[a-z]*\d", re.I)),
    ("uniview", re.compile(r"uniview|\bunv\b", re.I)),
    ("hanwha", re.compile(r"hanwha|wisenet|samsung", re.I)),
    ("vivotek", re.compile(r"vivotek", re.I)),
    ("xmeye", re.compile(r"xiongmai|xmeye", re.I)),
)
assert all(b in CAMERA_TEMPLATES for b, _ in BRAND_HINTS)


STREAM_CODES = ("unreachable", "no_answer", "not_onvif", "needs_login", "bad_credentials", "login_unknown",
                "no_profile", "uri_has_credentials")


class OnvifError(Exception):
    """A stream_uri() that stopped: `code` is one of STREAM_CODES."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------- untrusted XML
class _Refused(ValueError):
    pass


def _no_doctype(*_args):
    raise _Refused("a DOCTYPE is not accepted")


def parse_xml(data: bytes) -> ET.Element:
    """The root of an XML answer from the network.  ValueError for anything over SOAP_MAX bytes, anything that is not
    well-formed, and any document with a DOCTYPE: a first pass with expat refuses the declaration itself, so no entity,
    internal (a "billion laughs") or external (a file or URL), is ever defined, let alone expanded."""
    if len(data) > SOAP_MAX:
        raise ValueError("too large")
    check = expat.ParserCreate()
    check.StartDoctypeDeclHandler = _no_doctype
    check.EntityDeclHandler = _no_doctype
    check.ExternalEntityRefHandler = _no_doctype
    try:
        check.Parse(data, True)
        return ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError, LookupError) as e:     # LookupError: an encoding Python does not know
        raise ValueError(f"not well-formed XML: {e}") from None


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _find(el: ET.Element | None, *names: str) -> ET.Element | None:
    """The first descendant (at any depth) named names[0], then inside it names[1], and so on (namespaces ignored)."""
    for name in names:
        if el is None:
            return None
        el = next((e for e in el.iter() if e is not el and _local(e.tag) == name), None)
    return el


def _text(el: ET.Element | None, *names: str) -> str:
    found = _find(el, *names) if names else el
    return (found.text or "").strip() if found is not None else ""


def clean_text(value: str) -> str:
    """A device's name, model or profile name as the dashboard may show it: no control characters, spaces collapsed,
    at most TEXT_MAX characters."""
    return " ".join(CONTROL_CHARS.sub(" ", value).split())[:TEXT_MAX]


# ---------------------------------------------------------------------------- addresses
def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _ip(host: str) -> str | None:
    """host as an IP address literal, or None when it is not one (a host name is never accepted: what it resolves to
    is not what the owner picked)."""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def _service_on(raw: str, host: str, rewrite: bool) -> tuple[str, str, int, str] | None:
    """(scheme, host, port, path) of a service address a device gave, on `host`: None when it is not http(s) with a
    path, holds user info, or (without `rewrite`) names another host.  With `rewrite`, another host is replaced by
    `host` (a camera behind NAT, or with a second address, reports one SayGuard did not talk to)."""
    if not raw or len(raw) > XADDR_MAX or CONTROL_CHARS.search(raw) or " " in raw:
        return None
    try:
        p = urlsplit(raw)
        port = p.port
    except ValueError:
        return None
    scheme = p.scheme.lower()
    if scheme not in ("http", "https") or p.username is not None or p.password is not None or not p.hostname:
        return None
    if not rewrite and _ip(p.hostname) != host:
        return None
    path = p.path or DEFAULT_SERVICE_PATH
    if not path.startswith("/"):
        return None
    return scheme, host, port or (443 if scheme == "https" else 80), path


def service_url(scheme: str, host: str, port: int, path: str) -> str:
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{_url_host(host)}{'' if port == default else f':{port}'}{path}"


def check_xaddr(xaddr: str) -> tuple[str, str, int, str]:
    """(scheme, host, port, path) of the device service address the owner picked: http(s)://IP[:port]/path, without
    user info.  FieldError invalid_xaddr otherwise (a host name among them: the address discovery lists is the IP
    address that answered)."""
    raw = xaddr.strip()
    try:
        p = urlsplit(raw)
        host = _ip(p.hostname or "")
    except ValueError:
        host = None
    found = _service_on(raw, host, rewrite=False) if host else None
    if not found:
        raise FieldError("invalid_xaddr", "裝置的 ONVIF 位址必須是 http:// 或 https:// 加上 IP 位址。",
                         "The device's ONVIF address must be http:// or https:// with an IP address.")
    return found


# ---------------------------------------------------------------------------- discovery
def probe_message(message_id: str) -> bytes:
    """A WS-Discovery Probe for ONVIF video devices (dn:NetworkVideoTransmitter)."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:a="{NS_WSA}" xmlns:d="{NS_WSD}" xmlns:dn="{NS_DN}">'
        '<s:Header>'
        f'<a:Action s:mustUnderstand="1">{NS_WSD}/Probe</a:Action>'
        f'<a:MessageID>{message_id}</a:MessageID>'
        f'<a:ReplyTo><a:Address>{NS_WSA}/role/anonymous</a:Address></a:ReplyTo>'
        '<a:To s:mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>'
        '</s:Header>'
        '<s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body>'
        '</s:Envelope>').encode("utf-8")


def _scopes(text: str) -> dict[str, list[str]]:
    """{'name': [...], 'hardware': [...], ...} from ONVIF scopes (onvif://www.onvif.org/<key>/<value>)."""
    out: dict[str, list[str]] = {}
    for scope in text.split()[:64]:
        if len(scope) > XADDR_MAX or not scope.lower().startswith("onvif://www.onvif.org/"):
            continue
        key, _, value = scope[len("onvif://www.onvif.org/"):].partition("/")
        if value:
            out.setdefault(key.lower(), []).append(clean_text(unquote(value)))
    return out


def likely_brand(scopes: dict[str, list[str]]) -> str:
    """The brand id the device's name, hardware or manufacturer scopes suggest, or "" when none does."""
    words = " ".join(v for k in ("name", "hardware", "mfr", "manufacturer") for v in scopes.get(k, []))
    return next((brand for brand, hint in BRAND_HINTS if hint.search(words)), "")


def device_from_reply(data: bytes, source_ip: str, message_id: str | None = None) -> dict | None:
    """The device in a ProbeMatches datagram from source_ip, or None (not a ProbeMatch, or an answer to another
    Probe).  ValueError for XML that parse_xml refuses.  Its xaddr is the first service address on source_ip itself,
    else the default ONVIF address on source_ip: never another host."""
    if len(data) > REPLY_MAX:
        return None
    root = parse_xml(data)
    relates = _text(root, "RelatesTo")
    if message_id and relates and relates != message_id:
        return None
    match = _find(root, "ProbeMatch")
    if match is None:
        return None
    scopes = _scopes(_text(match, "Scopes"))
    found = next((s for s in (_service_on(raw, source_ip, rewrite=False) for raw in _text(match, "XAddrs").split()[:8])
                  if s), None)
    xaddr = service_url(*found) if found else service_url("http", source_ip, 80, DEFAULT_SERVICE_PATH)
    return {"ip": source_ip, "brand": likely_brand(scopes), "name": (scopes.get("name") or [""])[0],
            "model": (scopes.get("hardware") or [""])[0], "xaddr": xaddr}


def probe_target() -> tuple[str, int] | None:
    """SAYGUARD_ONVIF_PROBE_TARGET as (IP address, port), or None when it is not set (then the Probe goes to the
    multicast group).  ValueError when it is set but not an IP address and a port."""
    raw = os.environ.get(PROBE_TARGET_ENV, "").strip()
    if not raw:
        return None
    host, sep, port = raw.rpartition(":")
    ip = _ip(host.strip("[]")) if sep else None
    if ip is None or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f"{PROBE_TARGET_ENV} must be an IP address and a port, e.g. 127.0.0.1:3702")
    return ip, int(port)


def lan_interfaces() -> list[str]:
    """This PC's IPv4 addresses that are not globally reachable (ipaddress's is_private: 10/8, 172.16/12, 192.168/16,
    and the documentation ranges such as 192.0.2.0/24, which the demo laptops' cable uses): the interfaces a Probe goes
    out on.  Not loopback, link-local or a public address (a campus or office network with public addresses gets no
    Probe)."""
    found: list[str] = []
    try:
        found += [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM)]
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(MULTICAST)            # sends nothing: only picks the interface the group is routed through
            found.append(s.getsockname()[0])
    except OSError:
        pass
    out: list[str] = []
    for a in found:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified) and a not in out:
            out.append(a)
    return out[:MAX_INTERFACES]


def _sockets(target: tuple[str, int] | None) -> list[tuple[socket.socket, tuple[str, int]]]:
    if target is not None:
        return [(socket.socket(socket.AF_INET6 if ":" in target[0] else socket.AF_INET, socket.SOCK_DGRAM), target)]
    out = []
    for addr in lan_interfaces():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind((addr, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(addr))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)     # this network only, never routed on
        except OSError:
            s.close()
            continue
        out.append((s, MULTICAST))
    return out


def _send(socks, message: bytes) -> None:
    for s, dest in socks:
        try:
            s.sendto(message, dest)
        except OSError:
            pass


def discover(wait_s: float = DISCOVERY_WAIT_S, max_devices: int = MAX_DEVICES) -> dict:
    """{"devices": [{ip, brand, name, model, xaddr}, ...] in IP order, "more": bool}: the ONVIF devices that answered
    one Probe within wait_s, one per IP address; "more" when answers from more than max_devices addresses came."""
    try:
        target = probe_target()
    except ValueError as e:
        log.error("ONVIF discovery not sent: %s", e)
        return {"devices": [], "more": False}
    message_id = f"urn:uuid:{uuid.uuid4()}"
    message = probe_message(message_id)
    socks = _sockets(target)
    devices: dict[str, dict] = {}
    more = False
    try:
        if not socks:
            log.warning("ONVIF discovery: no private network interface to send the Probe on")
            return {"devices": [], "more": False}
        _send(socks, message)
        start = time.monotonic()
        again = start + PROBE_AGAIN_S
        deadline = start + wait_s
        while True:
            now = time.monotonic()
            if again and now >= again:
                _send(socks, message)
                again = 0.0
            if now >= deadline:
                break
            wait = min(deadline, again) - now if again else deadline - now
            ready, _, _ = select.select([s for s, _ in socks], [], [], max(0.0, wait))
            for s in ready:
                try:
                    data, addr = s.recvfrom(65535)
                except OSError:     # Windows: an ICMP "port unreachable" for a Probe sent unicast to a closed port
                    continue
                ip = _ip(str(addr[0]).split("%", 1)[0])
                if ip is None or ip in devices:
                    continue
                if len(devices) >= max_devices:
                    more = True
                    continue
                try:
                    dev = device_from_reply(data, ip, message_id)
                except ValueError:
                    continue
                if dev:
                    devices[ip] = dev
    finally:
        for s, _ in socks:
            s.close()
    log.info("ONVIF discovery: %d device(s)%s", len(devices), " (more not listed)" if more else "")
    return {"devices": sorted(devices.values(), key=lambda d: ipaddress.ip_address(d["ip"])), "more": more}


# ---------------------------------------------------------------------------- one device's stream
def _envelope(inner: str, security: str = "") -> bytes:
    header = f"<s:Header>{security}</s:Header>" if security else ""
    return (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS_SOAP}" xmlns:tds="{NS_TDS}" '
            f'xmlns:trt="{NS_TRT}" xmlns:tt="{NS_TT}">{header}<s:Body>{inner}</s:Body></s:Envelope>').encode("utf-8")


def username_token(user: str, password: str, now: float) -> str:
    """WS-Security UsernameToken with PasswordDigest = Base64(SHA-1(nonce + created + password)): the password itself
    is never sent.  `now` is the device's clock (Created must be close to it)."""
    nonce = os.urandom(16)
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode("ascii") + password.encode("utf-8")).digest())
    return (f'<wsse:Security s:mustUnderstand="1" xmlns:wsse="{NS_WSSE}" xmlns:wsu="{NS_WSU}"><wsse:UsernameToken>'
            f'<wsse:Username>{escape(user)}</wsse:Username>'
            f'<wsse:Password Type="{PASSWORD_DIGEST}">{digest.decode("ascii")}</wsse:Password>'
            f'<wsse:Nonce EncodingType="{BASE64_BINARY}">{base64.b64encode(nonce).decode("ascii")}</wsse:Nonce>'
            f'<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>')


class _Answer:
    """One HTTP answer: kind "ok" (a SOAP Body without a Fault), "auth" (401, 403, or an authorisation fault),
    "fault" (another SOAP fault) or "bad" (not SOAP)."""

    def __init__(self, status: int, headers: list[tuple[str, str]], data: bytes):
        self.challenges = _challenges([(k.lower(), v) for k, v in headers])
        self.body = None
        try:
            root = parse_xml(data) if data else None
        except ValueError:
            root = None
        fault = _find(root, "Fault") if root is not None else None
        codes = " ".join((e.text or "") for e in fault.iter()).lower() if fault is not None else ""
        if status in (401, 403) or any(k in codes for k in AUTH_FAULTS):
            self.kind = "auth"
        elif root is not None and _local(root.tag) == "Envelope" and fault is not None:
            self.kind = "fault"
        elif status == 200 and root is not None and _local(root.tag) == "Envelope" and _find(root, "Body") is not None:
            self.kind, self.body = "ok", _find(root, "Body")
        else:
            self.kind = "bad"


class _Device:
    """SOAP calls to the one device the owner picked.  self.login: None until a call needed a login, then True (the
    credentials were accepted once, so later calls carry them at once)."""

    def __init__(self, host: str, user: str, password: str, deadline: float):
        self.host, self.user, self.password, self.deadline = host, user, password, deadline
        self.offset = 0.0           # the device's clock minus this PC's
        self.login = None
        self.requests = 0

    def _post(self, scheme: str, port: int, path: str, action: str, payload: bytes,
              authorization: str | None = None) -> _Answer:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise OnvifError("no_answer")
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        kw = {"context": ssl._create_unverified_context()} if scheme == "https" else {}   # cameras' own certificates
        conn = cls(_url_host(self.host), port, timeout=min(CONNECT_TIMEOUT_S, left), **kw)
        headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{action}"', "Connection": "close"}
        if authorization:
            headers["Authorization"] = authorization
        self.requests += 1
        cut = threading.Event()
        timer = None
        try:
            try:
                conn.connect()
            except OSError:
                raise OnvifError("unreachable") from None
            conn.sock.settimeout(max(0.1, min(READ_TIMEOUT_S, self.deadline - time.monotonic())))
            # READ_TIMEOUT_S bounds each read; a device that keeps sending a byte now and then would hold the probe
            # lock for ever, so the connection is cut when the budget runs out
            timer = threading.Timer(max(0.0, self.deadline - time.monotonic()), self._cut, (conn.sock, cut))
            timer.daemon = True
            timer.start()
            try:
                conn.request("POST", path, body=payload, headers=headers)
                resp = conn.getresponse()
                data = resp.read(SOAP_MAX + 1)
            except (OSError, http.client.HTTPException):
                raise OnvifError("no_answer") from None
            if cut.is_set():
                raise OnvifError("no_answer")
            return _Answer(resp.status, resp.getheaders(), data[:0] if len(data) > SOAP_MAX else data)
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

    @staticmethod
    def _cut(sock: socket.socket, cut: threading.Event) -> None:
        cut.set()
        try:
            sock.shutdown(socket.SHUT_RDWR)     # a blocked recv returns at once (close alone does not wake it)
        except OSError:
            pass

    def _with_login(self, scheme, port, path, action, inner, first: _Answer) -> _Answer:
        """The call again with the credentials: WS-Security, plus HTTP Digest or Basic when the device asked for it."""
        authorization = None
        if first.challenges:
            authorization, _ = _authorization("POST", path, self.user, self.password, first.challenges)
            if authorization is None:   # a challenge SayGuard cannot answer: do not spend the one try on it
                raise OnvifError("login_unknown")
        token = username_token(self.user, self.password, time.time() + self.offset)
        return self._post(scheme, port, path, action, _envelope(inner, token), authorization)

    def call(self, scheme: str, port: int, path: str, action: str, inner: str, may_login: bool = True) -> _Answer:
        if self.login:
            res = self._post(scheme, port, path, action, _envelope(inner, username_token(
                self.user, self.password, time.time() + self.offset)))
            if res.kind == "auth" and res.challenges:
                res = self._with_login(scheme, port, path, action, inner, res)
            if res.kind == "auth":
                raise OnvifError("bad_credentials")
            return res
        res = self._post(scheme, port, path, action, _envelope(inner))
        if res.kind != "auth" or not may_login:
            return res
        if not (self.user or self.password):
            raise OnvifError("needs_login")
        res = self._with_login(scheme, port, path, action, inner, res)      # the one try before they are known
        if res.kind == "auth":
            raise OnvifError("bad_credentials")
        self.login = True
        return res


def _clock_offset(body: ET.Element) -> float:
    """The device's UTC clock minus this PC's, from a GetSystemDateAndTime answer (0 when it has none)."""
    utc = _find(body, "UTCDateTime")
    try:
        parts = [int(_text(utc, "Date", n)) for n in ("Year", "Month", "Day")]
        parts += [int(_text(utc, "Time", n)) for n in ("Hour", "Minute", "Second")]
        offset = calendar.timegm(time.struct_time((*parts, 0, 0, 0))) - time.time()
    except (ValueError, TypeError, OverflowError):
        return 0.0
    return offset if abs(offset) < 10 * 365 * 86400 else 0.0


def _profiles(body: ET.Element) -> list[dict]:
    out = []
    for prof in (e for e in body.iter() if _local(e.tag) == "Profiles"):
        token = prof.get("token", "")
        if not token or len(token) > 64 or CONTROL_CHARS.search(token):
            continue
        vec = _find(prof, "VideoEncoderConfiguration")
        try:
            w, h = int(_text(vec, "Resolution", "Width")), int(_text(vec, "Resolution", "Height"))
        except ValueError:
            w = h = 0
        out.append({"token": token, "name": clean_text(_text(_find(prof, "Name"))) or token[:TEXT_MAX],
                    "width": w if w > 0 and h > 0 else None, "height": h if w > 0 and h > 0 else None})
        if len(out) >= MAX_PROFILES:
            break
    return out


def _lowest(profiles: list[dict]) -> dict:
    sized = [p for p in profiles if p["width"]]
    return min(sized, key=lambda p: p["width"] * p["height"]) if sized else profiles[0]


def _stream_on_host(uri: str, host: str) -> tuple[str, bool]:
    """(the stream URL on `host`, whether its host was replaced).  OnvifError for a URL FFmpeg must not open, or
    one that carries a user name or password."""
    try:
        check_stream_url(uri)
        p = urlsplit(uri)
        port = p.port
    except ValueError:
        raise OnvifError("no_profile") from None
    if redact(uri) != uri or p.username is not None:
        raise OnvifError("uri_has_credentials")
    if _ip(p.hostname or "") == host:
        return uri, False
    netloc = _url_host(host) + (f":{port}" if port else "")
    return urlunsplit((p.scheme, netloc, p.path, p.query, "")), True


def stream_uri(xaddr: str, user: str = "", password: str = "", budget_s: float = STREAM_BUDGET_S) -> dict:
    """The stream of the device's lowest-resolution media profile (the sub-stream):
    {"ok": true, ip, uri, width, height, profile, profiles, rewritten} or {"ok": false, code, ip}.
    FieldError invalid_xaddr for an address check_xaddr refuses."""
    scheme, host, port, path = check_xaddr(xaddr)
    dev = _Device(host, user, password, time.monotonic() + budget_s)
    try:
        # the device's clock, for WS-Security's Created (PRE_AUTH in ONVIF, so never with credentials)
        res = dev.call(scheme, port, path, f"{NS_TDS}/GetSystemDateAndTime", "<tds:GetSystemDateAndTime/>",
                       may_login=False)
        if res.kind == "bad":
            raise OnvifError("not_onvif")
        if res.kind == "ok":
            dev.offset = _clock_offset(res.body)
        # where the media service is: on the same host only
        media = (scheme, port, path)
        res = dev.call(scheme, port, path, f"{NS_TDS}/GetCapabilities",
                       "<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>")
        if res.kind == "ok":
            found = _service_on(_text(res.body, "Media", "XAddr"), host, rewrite=True)
            if found:
                media = found[0], found[2], found[3]
        res = dev.call(*media, f"{NS_TRT}/GetProfiles", "<trt:GetProfiles/>")
        if res.kind != "ok":
            raise OnvifError("not_onvif")
        profiles = _profiles(res.body)
        if not profiles:
            raise OnvifError("no_profile")
        pick = _lowest(profiles)
        res = dev.call(*media, f"{NS_TRT}/GetStreamUri",
                       "<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                       "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
                       f"<trt:ProfileToken>{escape(pick['token'])}</trt:ProfileToken></trt:GetStreamUri>")
        uri = _text(res.body, "MediaUri", "Uri") if res.kind == "ok" else ""
        if not uri:
            raise OnvifError("no_profile")
        uri, rewritten = _stream_on_host(uri, host)
    except OnvifError as e:
        log.info("ONVIF stream: %s after %d request(s)", e.code, dev.requests)
        return {"ok": False, "code": e.code, "ip": host}
    return {"ok": True, "ip": host, "uri": uri, "width": pick["width"], "height": pick["height"],
            "profile": pick["name"], "profiles": len(profiles), "rewritten": rewritten}

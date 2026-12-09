"""CCTV Integration & RTSP Management for SayGuard.

Provides brand presets, RTSP URL generation (defaulting to sub-stream),
live connection testing with snapshot capture, and NVR channel scanning.
Supported brands: Hikvision, Dahua, Uniview, Hanwha, VIVOTEK, XMEye/Generic.

A connection test tells the owner which of three things went wrong (B6, #33): the address does not
answer (a TCP connect, before FFmpeg is involved), the camera refuses the user name or password (an
RTSP DESCRIBE, or an HTTP GET, answered 401 with the credentials sent), or the camera answers but no
picture comes out of FFmpeg (a codec it cannot decode, a channel that does not exist).
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import select
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import cv2
import numpy as np

from .sources import redact

log = logging.getLogger("sayguard.cctv")


class FieldError(ValueError):
    """Camera fields that make no URL.  str() is the Chinese text shown before B6 (kept for callers that
    still show it); `code` names the problem for the dashboard, which translates it, and `english` is the
    API's message (docs/INTERFACES.md section 4: {"code", "message"})."""

    def __init__(self, code: str, zh: str, en: str):
        super().__init__(zh)
        self.code, self.english = code, en

# Hikvision and Dahua were checked against the vendors' own documents (B11, #38; the links are in docs/CAMERA_SIMULATOR.md
# section 12), with the fake cameras, not with a real device:
# - Hikvision: /Streaming/Channels/<ID>, ID = channel x 100 + stream type (1 main, 2 sub); on a recorder with analog
#   inputs the IP channels are numbered after the last analog one.
# - Dahua: /cam/realmonitor?channel=N&subtype=S, N from 1 (on a recorder, the camera's channel there), S 0 main, 1 sub.
# The other brands' templates were not checked.
CAMERA_TEMPLATES: dict[str, dict[str, Any]] = {
    "hikvision": {
        "id": "hikvision",
        "name": "Hikvision 海康威視",
        "default_port": 554,
        "default_user": "admin",
        "sub_stream_path": "/Streaming/Channels/{channel}02",
        "main_stream_path": "/Streaming/Channels/{channel}01",
        "notes": "預設子碼流（02 通道）；Hikvision v5.5.0+ 預設關閉 ONVIF，建議使用 RTSP 範本。"
    },
    "dahua": {
        "id": "dahua",
        "name": "Dahua 大華",
        "default_port": 554,
        "default_user": "admin",
        "sub_stream_path": "/cam/realmonitor?channel={channel}&subtype=1",
        "main_stream_path": "/cam/realmonitor?channel={channel}&subtype=0",
        "notes": "預設子碼流（subtype=1）。"
    },
    "uniview": {
        "id": "uniview",
        "name": "Uniview 宇視",
        "default_port": 554,
        "default_user": "admin",
        "sub_stream_path": "/unicast/c{channel}/s1/live",
        "main_stream_path": "/unicast/c{channel}/s0/live",
        "notes": "預設子碼流（s1 通道）。"
    },
    "hanwha": {
        "id": "hanwha",
        "name": "Hanwha 韓華",
        "default_port": 554,
        "default_user": "admin",
        # Which profile number is the main and which the sub stream is not verified, on a real camera
        # or in Hanwha's documentation (#38 checked Hikvision and Dahua only).
        "sub_stream_path": "/profile2/media.smp",
        "main_stream_path": "/profile1/media.smp",
        "notes": "子碼流用 profile2、主碼流用 profile1，profile 編號未經實機驗證：畫面或解析度不對時請改用「自訂 RTSP」。"
                 "只支援單機攝影機（通道 1）；尚未依官方文件確認 NVR 多通道的路徑，NVR 請改用「自訂 RTSP」。"
    },
    "vivotek": {
        "id": "vivotek",
        "name": "VIVOTEK 晶睿",
        "default_port": 554,
        "default_user": "root",
        "sub_stream_path": "/live2.sdp",
        "main_stream_path": "/live.sdp",
        "notes": "預設子碼流（live2.sdp）。只支援單機攝影機（通道 1），NVR 請改用「自訂 RTSP」。"
    },
    "xmeye": {
        "id": "xmeye",
        "name": "XMEye 雄邁 / 白牌 IPC",
        "default_port": 554,
        "default_user": "admin",
        "sub_stream_path": "/user={user}&password={password}&channel={channel}&stream=1.sdp",
        "main_stream_path": "/user={user}&password={password}&channel={channel}&stream=0.sdp",
        "notes": "工廠常見白牌或雄邁方案攝影機，預設子碼流（stream=1）。"
    },
    "custom": {
        "id": "custom",
        "name": "自訂 RTSP / 網路串流",
        "default_port": 554,
        "default_user": "",
        "sub_stream_path": "",
        "main_stream_path": "",
        "notes": "在位址欄輸入完整的 rtsp:// 或 http:// 串流網址（沒有通道可選）。帳號密碼可填在各自的欄位，會自動編碼後加進網址。"
    }
}


def build_rtsp_url(
    brand: str,
    ip: str,
    port: int = 554,
    user: str = "",
    password: str = "",
    channel: int = 1,
    stream: str = "sub"
) -> str:
    """Build RTSP URL from brand preset, credentials, and channel.
    
    Always defaults to sub-stream to minimize NVR load and host CPU.
    Credentials are percent-encoded with nothing kept safe, so '@ / : # & =' in a user name or
    password cannot change the URL's structure.

    Custom: `ip` is the whole stream URL (rtsp(s)/http(s) only; `port` and `stream` are not
    used, the URL has its own).  A user name or password typed in their own fields is put into
    the URL, percent-encoded like the presets; when the URL already has an '@' that would be a
    second set of credentials, so it is refused rather than one set silently dropped.

    Raises ValueError (message in Chinese, shown to the user) for an unknown brand, a channel
    below 1, an unknown stream, an address field that is not just host[:port], a custom URL
    that is not rtsp(s)/http(s) (a bare address included: there is no path to guess), or a
    channel other than 1 where the URL has no channel (Hanwha, VIVOTEK and custom: single
    cameras only; silently ignoring the channel would make every NVR channel the same stream).
    """
    if stream not in ("sub", "main"):
        raise FieldError("invalid_stream", f"不支援的碼流：{stream}（只能是 sub 或 main）",
                         "stream must be sub or main.")
    if channel < 1:
        raise FieldError("invalid_channel", f"通道號必須從 1 開始（收到 {channel}）", "The channel starts at 1.")
    brand_key = brand.strip().lower()
    tmpl = CAMERA_TEMPLATES.get(brand_key)
    if not tmpl:
        raise FieldError("unknown_brand", f"不支援的廠牌：{brand}（請從清單選擇，或選「自訂 RTSP」）",
                         "Unknown brand: choose one from the list, or the custom URL.")
    if brand_key == "custom":
        if channel != 1:
            raise FieldError("single_channel",
                             "「自訂 RTSP」是單一串流網址，沒有通道可選；NVR 的每個通道請各自輸入完整網址。",
                             "A custom URL is a single stream with no channel to choose; enter each NVR "
                             "channel's own URL.")
        url = check_stream_url(ip)
        if user or password:
            scheme, rest = url.split("://", 1)
            if "@" in rest:
                raise FieldError("credentials_twice",
                                 "網址裡已經有帳號密碼（含 @）；帳號和密碼欄位請留空，或把帳密從網址拿掉、改填在欄位裡。",
                                 "The URL already holds a user name or password: leave the user and password "
                                 "fields empty, or take them out of the URL.")
            url = f"{scheme}://{_userinfo(user, password)}{rest}"
        return url

    host, port = host_port(ip, port)
    path_template = tmpl["sub_stream_path"] if stream == "sub" else tmpl["main_stream_path"]
    if "{channel}" not in path_template and channel != 1:
        raise FieldError("single_channel",
                         f"{tmpl['name']} 範本只支援單機攝影機（通道 1），不支援 NVR 多通道；"
                         "NVR 請改用「自訂 RTSP」輸入完整網址。",
                         f"The {tmpl['name'].split()[0]} preset addresses a single camera (channel 1), not NVR "
                         "channels; for an NVR use the custom URL.")

    if brand_key == "xmeye":
        path = path_template.format(user=quote(user, safe=""), password=quote(password, safe=""),
                                    channel=channel)
        return f"rtsp://{host}:{port}{path}"

    path = path_template.format(channel=channel)
    return f"rtsp://{_userinfo(user, password)}{host}:{port}{path}"


STREAM_SCHEMES = ("rtsp", "rtsps", "http", "https")

# C0 and C1 control characters (line breaks and Tab included), DEL, and the Unicode line and
# paragraph separators: none belongs in a stream URL, a user name or a password
_CONTROL_CHARS = CONTROL_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")

# host[:port] typed in the address field: a name or IPv4 address (starting and ending with a letter or digit), or
# [IPv6].  The same pattern as sayguard/cameras.py's, so what a test accepts a save accepts too.
_HOST_PORT = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(?::([0-9]{1,5}))?")


def host_port(field: str, port: int) -> tuple[str, int]:
    """(host, port) from the address field: a host name or IP address, or [IPv6], and an optional ':port' that
    wins over `port`.  Nothing else (docs/INTERFACES.md section 3): no scheme, path or user info.  'user:pass@'
    pasted with the address would otherwise become the host name, and the typed user name and password would go
    to whatever that name resolves to; a whole URL belongs in the custom URL.  The connection test and saving a
    camera (POST / PATCH /api/cameras) both read the field here, so a test that works is a save that works."""
    s = field.strip()
    m = _HOST_PORT.fullmatch(s)
    if not m:
        raise FieldError("invalid_ip",
                         "IP 欄位只填攝影機或 NVR 的位址（可加「:通訊埠」）；帳號和密碼請填在各自的欄位，"
                         "完整網址請改用「自訂 RTSP」。",
                         "The address field takes only the camera's or NVR's address (a port may follow after "
                         "':'); type the user name and password in their own fields, and a whole URL as a "
                         "custom URL.")
    if m.group(2):
        port = int(m.group(2))
    if not 1 <= port <= 65535:
        raise FieldError("invalid_port", f"通訊埠必須介於 1 到 65535（收到 {port}）",
                         "The port must be between 1 and 65535.")
    return m.group(1), port


def check_stream_url(url: str) -> str:
    """A stream URL typed by the user, stripped; ValueError unless it is rtsp://, rtsps://,
    http:// or https:// with a host.  FFmpeg also opens local paths and schemes such as file:
    and concat:, which would hand any caller a picture of files the service can read."""
    u = url.strip()
    if _CONTROL_CHARS.search(u):    # a line break would also reach FFmpeg's request lines
        raise FieldError("invalid_url", "串流網址裡不能有換行、Tab 或其他控制字元；密碼含特殊字元時請填在密碼欄位。",
                         "A stream URL cannot hold line breaks, tabs or other control characters; type a "
                         "password with special characters in the password field.")
    try:
        parts = urlsplit(u)
        ok = parts.scheme.lower() in STREAM_SCHEMES and bool(parts.hostname)
    except ValueError:              # e.g. an unclosed [IPv6 bracket
        ok = False
    if not ok:
        raise FieldError("invalid_url", "串流網址必須以 rtsp://、rtsps://、http:// 或 https:// 開頭，並包含攝影機的位址。",
                         "A stream URL must start with rtsp://, rtsps://, http:// or https:// and hold the "
                         "camera's address.")
    return u


def _userinfo(user: str, password: str) -> str:
    """'user:pass@' for the URL authority, both percent-encoded with nothing kept safe."""
    if not (user or password):
        return ""
    return f"{quote(user, safe='')}:{quote(password, safe='')}@"


# ---------------------------------------------------------------------------- connection test
# TCP connect: a wrong address fails here, before FFmpeg's process-wide open lock.  4 s leaves time for Windows to
# resend a lost SYN (with its default initial RTO of 1 s, after 1 s and again at 3 s), so one or two lost packets (a
# 4G router, a VPN) do not read as "unreachable"
CONNECT_TIMEOUT_S = 4.0
# the answer to DESCRIBE / GET: mediamtx holds back a wrong password's 401 for 1-4 s, and an on-demand restream
# (an NVR, mediamtx's sourceOnDemand) may take up to 10 s to start its source before it answers
ASK_TIMEOUT_S = 10.0
# the whole check (up to three requests, each maybe on a new connection) ends by then; what it has not decided by
# then FFmpeg decides.  With FFmpeg's own worst case (PROBE_TIMEOUT_S to open and per read, KEYFRAME_WAIT_S) a test
# takes about a minute at most, plus the DNS lookups (docs/INTERFACES.md section 3)
PRECHECK_BUDGET_S = 30.0
KEYFRAME_WAIT_S = 5.0     # after the first frame, how long to read on for a whole one (one GOP is 1-2 s on most)
GREY_SHARE = 0.25         # a frame with this share of flat mid-grey blocks is decoded from missing references
THUMB_W = 480             # thumbnail width in the dialog
# blur_faces: the thumbnail is shown as this many blocks across, 30 px each: enough to see where the camera points.
# A face as wide as a third of the picture (someone close to a doorway camera) is about 5 blocks across, coarser than
# the 6 that privacy.pixelate gives every face on the live tile; one wider than 40 % of the picture (someone right in
# front of the lens, as an installer may be) gets more than 6 blocks.
MOSAIC_COLS = 16
NVR_OPEN_TIMEOUT_S = 6.0  # FFmpeg's open (and read) timeout for an NVR channel's thumbnail
NVR_SCAN_BUDGET_S = 60.0  # a whole NVR scan starts nothing after this; it holds the probe lock the dialog's test needs
NVR_MAX_CHANNELS = 32     # channels an NVR scan asks by default (the API takes up to 64)
NVR_PARALLEL = 8          # channels an NVR scan asks (and reads a thumbnail of) at once
DEFAULT_PORTS = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}
HEAD_MAX = 16384          # bytes of an answer's status line and headers read at most
BODY_MAX = 262144         # an answer's body read (and dropped) to keep the connection; a larger one closes it

# What a failed test says, by code; the dashboard shows its own translation of the code (web/app.js).
FAIL_TEXT = {
    "unreachable": "The camera's address does not answer: check the IP address, the port and the network.",
    "bad_credentials": "The camera refused the user name or password.",
    "no_video": "Connected, but no picture came out: the camera may send a codec SayGuard cannot decode, or "
                "the channel or stream does not exist.",
}


def _fail(code: str, t0: float, detail: str = "", hint: str | None = None) -> dict[str, Any]:
    return {"ok": False, "code": code, "hint": hint, "latency_ms": int((time.perf_counter() - t0) * 1000),
            "message": FAIL_TEXT[code], "error": detail or FAIL_TEXT[code]}


def _endpoint(url: str) -> dict[str, Any] | None:
    """Where a stream URL connects and what to ask there; None for anything that is not a network URL."""
    try:
        p = urlsplit(url)
        scheme, host = p.scheme.lower(), p.hostname
        port = p.port if p.port is not None else DEFAULT_PORTS.get(scheme)      # ':0' is no port, not the default
    except ValueError:
        return None
    if scheme not in DEFAULT_PORTS or not host or not port:
        return None
    netloc = f"[{host}]" if ":" in host else host
    if p.port:
        netloc += f":{p.port}"
    target = p.path or "/"
    if p.query:
        target += "?" + p.query
    return {"scheme": scheme, "host": host, "port": port, "netloc": netloc,
            "user": unquote(p.username) if p.username is not None else None,
            "password": unquote(p.password) if p.password is not None else "",
            # RTSP asks for the absolute URL without the user info; HTTP for the path
            "uri": f"{scheme}://{netloc}{target}" if scheme.startswith("rtsp") else target}


class _Unreachable(Exception):
    """The TCP connect failed: refused, timed out, or the name does not resolve.  A typo such as 192.168..10, or a
    label longer than 63 characters, cannot even be encoded as a name: a UnicodeError (ValueError), not OSError."""


class _NoAnswer(Exception):
    """Connected, but no camera answer: not a byte came back in ASK_TIMEOUT_S, the connection closed at once, or a
    web server answered an RTSP request (a wrong port).  FFmpeg would only wait or fail the same way, holding its
    open lock while it waits."""


class _Garbled(Exception):
    """Something answered, but not as this check reads RTSP or HTTP (another protocol on that port, or a dialect):
    FFmpeg decides, and an answer of another protocol fails it at once."""


_HEAD_END = re.compile(rb"\r?\n\r?\n")


def _tcp(ep: dict, timeout: float, deadline: float | None = None) -> socket.socket:
    """A TCP connection to the endpoint: each address the name resolves to (IPv6 and IPv4 of a dual-stack name) is
    tried in turn for `timeout`, but never past `deadline` (time.monotonic()), which socket.create_connection would
    pass by a whole timeout per address.  The name lookup itself has no limit of its own (the system resolver's).
    _Unreachable when no address connects, or the deadline comes first."""
    try:
        infos = socket.getaddrinfo(ep["host"], ep["port"], type=socket.SOCK_STREAM)
    except (OSError, ValueError) as e:      # a typo such as 192.168..10 is a UnicodeError (ValueError) of the codec
        raise _Unreachable(str(e)) from None
    last: Exception | None = None
    for family, kind, proto, _, addr in infos:
        wait = timeout if deadline is None else min(timeout, deadline - time.monotonic())
        if wait <= 0:
            break
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(wait)
            sock.connect(addr)
            return sock
        except OSError as e:
            last = e
            sock.close()
    raise _Unreachable(str(last) if last else "no address to connect to in time")


def _connect(ep: dict, timeout: float, deadline: float | None = None) -> socket.socket:
    """A connection to the camera, TLS for rtsps / https.  _Unreachable when the TCP connect fails; ssl.SSLError
    (an OSError) when TLS does: Python's TLS may refuse what FFmpeg's accepts, so that is left to FFmpeg."""
    sock = _tcp(ep, timeout, deadline)
    if deadline is not None:        # what the connect left of the deadline is the handshake's
        sock.settimeout(max(0.05, min(timeout, deadline - time.monotonic())))
    if ep["scheme"] in ("rtsps", "https"):
        # like FFmpeg (tls_verify 0): cameras use certificates of their own making
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            sock = ctx.wrap_socket(sock, server_hostname=ep["host"])
        except BaseException:
            sock.close()
            raise
    return sock


_AUTH_PARAM = re.compile(r'([\w-]+)[ \t]*=[ \t]*("((?:[^"\\]|\\.)*)"|[^,\s]*)')
_AUTH_SCHEME = re.compile(r"([\w-]+)")


def _challenges(headers: list[tuple[str, str]]) -> list[tuple[str, dict[str, str]]]:
    """[(scheme, params)] of every challenge in the WWW-Authenticate headers, e.g. ('digest', {'realm': ..,
    'nonce': ..}).  One header line may hold several challenges (RFC 7235: 'Digest realm="a", nonce="n", Basic
    realm="b"'): a name not followed by '=' starts the next one."""
    out: list[tuple[str, dict[str, str]]] = []
    for name, value in headers:
        if name != "www-authenticate":
            continue
        i, current = 0, None
        while i < len(value):
            while i < len(value) and value[i] in ", \t":
                i += 1
            if i >= len(value):
                break
            m = _AUTH_PARAM.match(value, i)
            if m and current is not None:
                # a quoted value is kept unescaped (realm="a\"b" is a"b): the hash takes it so, _quoted escapes it again
                current[1][m.group(1).lower()] = (re.sub(r"\\(.)", r"\1", m.group(3)) if m.group(3) is not None
                                                  else m.group(2))
                i = m.end()
                continue
            s = _AUTH_SCHEME.match(value, i)
            if not s:
                break
            current = (s.group(1).lower(), {})
            out.append(current)
            i = s.end()
    return out


def _quoted(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _authorization(method: str, uri: str, user: str, password: str,
                   challenges: list[tuple[str, dict[str, str]]]) -> tuple[str | None, bool]:
    """(Authorization header answering the camera's challenge, sure).  Digest (MD5 or SHA-256, qop "auth" or
    none) when offered; Basic only when no Digest is offered; (None, False) when nothing can be answered (then
    FFmpeg decides).  sure is False when the answer may be refused for a reason other than the password (only
    qop auth-int offered): a 401 to it is then left to FFmpeg.  A user name or password with a control character
    is never put into a header (a line break would start one of the caller's choosing).
    A Digest challenge whose realm, nonce or opaque holds a byte above 0x7F (a realm named in Chinese) is not
    answered either: the head is read as Latin-1 and this answer is sent as UTF-8, so the hash would not be the
    one the camera computes, and the right password would read as a wrong one."""
    if CONTROL_CHARS.search(user) or CONTROL_CHARS.search(password):
        return None, False
    for scheme, p in challenges:
        algo = p.get("algorithm", "MD5").upper()
        if scheme == "digest" and not all(p.get(k, "").isascii() for k in ("realm", "nonce", "opaque")):
            return None, False
        if scheme == "digest" and "realm" in p and "nonce" in p and algo in ("MD5", "SHA-256"):
            def H(s: str) -> str:
                return hashlib.new("md5" if algo == "MD5" else "sha256", s.encode("utf-8")).hexdigest()
            realm, nonce = p["realm"], p["nonce"]
            ha1, ha2 = H(f"{user}:{realm}:{password}"), H(f"{method}:{uri}")
            fields = [f'username="{_quoted(user)}"', f'realm="{_quoted(realm)}"',
                      f'nonce="{_quoted(nonce)}"', f'uri="{_quoted(uri)}"']
            qops = [q.strip().lower() for q in p.get("qop", "").split(",") if q.strip()]
            if "auth" in qops:
                cnonce, nc = os.urandom(8).hex(), "00000001"
                response = H(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
                fields += [f'response="{response}"', "qop=auth", f"nc={nc}", f'cnonce="{cnonce}"']
            else:
                fields.append(f'response="{H(f"{ha1}:{nonce}:{ha2}")}"')
            if "algorithm" in p:
                fields.append(f"algorithm={p['algorithm']}")
            if "opaque" in p:
                fields.append(f'opaque="{_quoted(p["opaque"])}"')
            return "Digest " + ", ".join(fields), not qops or "auth" in qops
    if any(scheme == "digest" for scheme, _ in challenges):
        # Digest this check cannot answer (MD5-sess, SHA-512-256): never fall back to Basic, which would send the
        # password in clear text where FFmpeg answers the Digest
        return None, False
    if any(scheme == "basic" for scheme, _ in challenges):
        return "Basic " + base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii"), True
    return None, False


class _Asker:
    """DESCRIBE (RTSP) or GET (HTTP) requests to one camera, on one connection for as long as the camera keeps it
    open.  The request that answers a Digest challenge must go on the connection the challenge came on: live555,
    which many cameras and NVRs run, keeps the nonce per connection (FFmpeg resends there too).  A connection the
    camera closed after its answer is opened again, once.  Nothing it does runs past `deadline` (time.monotonic()):
    the connects (each address of the name in turn), the TLS handshake, the head and the body of every answer.  Only
    the name lookup has no limit of its own."""

    def __init__(self, ep: dict, deadline: float):
        self.ep = ep
        self.deadline = deadline
        self.sock: socket.socket | None = None
        self.buf = b""
        self.last_fresh = True
        self.said_close = False     # the last answer said Connection: close

    def _left(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise _Garbled("the check ran out of time")
        return left

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock, self.buf = None, b""

    def ask(self, auth: str | None, cseq: int, again: bool = True) -> tuple[int, list[tuple[str, str]]]:
        """(status, [(header name, value)]).  _Unreachable when the TCP connect fails; _NoAnswer when nothing comes
        back; _Garbled for an answer that is not readable RTSP / HTTP, or when the check's time is up; OSError for
        TLS failing.  again=False: a kept connection that closed before the answer is not asked again on a new one
        (_NoAnswer instead), so a request with credentials reaches the camera at most once."""
        for _ in range(2 if again else 1):
            fresh = self.sock is None
            if fresh:
                self.sock = _connect(self.ep, min(CONNECT_TIMEOUT_S, self._left()), self.deadline)
            try:
                answer = self._ask(auth, cseq)
                self.last_fresh = fresh     # asked on a new connection, not the one before
                return answer
            except ConnectionError:         # closed before an answer
                self.close()
                if fresh:
                    raise _NoAnswer("the connection closed without an answer") from None
        raise _NoAnswer("the connection closed without an answer")

    def _ask(self, auth: str | None, cseq: int) -> tuple[int, list[tuple[str, str]]]:
        ep = self.ep
        if ep["scheme"].startswith("rtsp"):
            req = (f"DESCRIBE {ep['uri']} RTSP/1.0\r\nCSeq: {cseq}\r\nAccept: application/sdp\r\n"
                   "User-Agent: SayGuard\r\n")
        else:
            req = f"GET {ep['uri']} HTTP/1.1\r\nHost: {ep['netloc']}\r\nAccept: */*\r\nUser-Agent: SayGuard\r\n"
        if auth:
            req += f"Authorization: {auth}\r\n"
        deadline = min(time.monotonic() + ASK_TIMEOUT_S, self.deadline)
        data = self.buf
        try:
            self.sock.settimeout(max(0.05, deadline - time.monotonic()))
            self.sock.sendall((req + "\r\n").encode("utf-8"))
            while not _HEAD_END.search(data):
                if len(data) > HEAD_MAX:
                    raise _Garbled("no answer head")
                # checked on every read: a head sent a byte at a time, never ending, must not outlast the deadline
                left = deadline - time.monotonic()
                if left <= 0:
                    raise socket.timeout("the answer's head did not end in time")
                self.sock.settimeout(left)
                chunk = self.sock.recv(4096)
                if not chunk:
                    if data:
                        raise _Garbled("the answer was cut off")
                    raise ConnectionError("closed")
                data += chunk
        except (socket.timeout, TimeoutError):
            if data:
                raise _Garbled("an answer that never ended") from None
            raise _NoAnswer("no answer in time") from None
        except ssl.SSLError:
            raise
        except ConnectionError:
            raise
        except OSError as e:            # reset by the camera
            raise ConnectionError(str(e)) from None
        end = _HEAD_END.search(data)
        head, rest = data[:end.start()], data[end.end():]
        lines = re.split(r"\r?\n", head.decode("latin-1"))     # some cheap firmware ends its lines with LF only
        m = re.match(r"(?:RTSP|HTTP)/\d(?:\.\d)?\s+(\d{3})\b", lines[0])
        if not m:
            raise _Garbled("not an RTSP or HTTP answer")
        if ep["scheme"].startswith("rtsp") and lines[0].startswith("HTTP/"):
            raise _NoAnswer("a web server answered an RTSP request")       # a wrong port, FFmpeg would fail too
        headers = [(k.strip().lower(), v.strip()) for k, _, v in (ln.partition(":") for ln in lines[1:]) if k]
        self._skip_body(headers, rest, deadline)
        return int(m.group(1)), headers

    def _skip_body(self, headers: list[tuple[str, str]], rest: bytes, deadline: float) -> None:
        """Read the answer's body, within the same deadline as its head, so the next request can use this connection;
        or close it when that cannot be done (no Content-Length on HTTP, a large or endless body, a body that trickles
        in, or the camera says it closes).  A closed connection only costs the next request a new one."""
        h = dict(headers)
        try:
            length = int(h.get("content-length", "0" if self.ep["scheme"].startswith("rtsp") else "-1"))
        except ValueError:
            length = -1
        self.said_close = "close" in h.get("connection", "").lower()
        if not 0 <= length <= BODY_MAX or self.said_close:
            self.close()
            return
        try:
            while len(rest) < length:
                left = deadline - time.monotonic()
                if left <= 0:
                    self.close()
                    return
                self.sock.settimeout(left)
                chunk = self.sock.recv(4096)
                if not chunk:
                    self.close()
                    return
                rest += chunk
        except OSError:
            self.close()
            return
        self.buf = rest[length:]


def check_access(url: str, deadline: float | None = None) -> tuple[str, int | None]:
    """Ask the camera before FFmpeg opens anything: ("unreachable" | "silent" | "unauthorized" | "not_found" |
    "ok" | "unknown", status).
    - unreachable: the TCP connect failed.
    - silent: connected, but not a byte came back, or a web server answered an RTSP request (a wrong port).
    - unauthorized: a 401 to a request that sent the URL's user name and password, answered as the camera asked
      (Basic, or Digest; not called stale); or a 401 when the URL has none (XMEye carries its credentials in the
      path, which the camera checks).  RTSP only: a Digest answer counts when it went on the connection its challenge
      came on, or on a new one after the camera said Connection: close (live555 keeps a nonce per connection).  HTTP
      (S): an answer on a new connection counts too, as FFmpeg's HTTP client itself answers a 401 on a new one.
    - unknown (an answer this check cannot read, TLS failed, another status, a challenge it can answer only in
      part, Digest it does not answer (MD5-sess, SHA-512-256, a realm, nonce or opaque that is not ASCII), or the
      check's PRECHECK_BUDGET_S ran out): FFmpeg decides.
    deadline (time.monotonic()): an earlier end than PRECHECK_BUDGET_S from now (the NVR scan's own limit).
    Nothing goes to any host other than the URL's own."""
    ep = _endpoint(url)
    if ep is None:
        return "unknown", None
    end = time.monotonic() + PRECHECK_BUDGET_S
    asker = _Asker(ep, end if deadline is None else min(end, deadline))
    try:
        try:
            status, headers = asker.ask(None, 1)
        except _Unreachable:
            return "unreachable", None
        except _NoAnswer:
            return "silent", None
        except (_Garbled, OSError):         # another dialect, or TLS (Python's may refuse what FFmpeg's accepts)
            return "unknown", None
        if status == 401 and ep["user"] is not None:
            # A Digest nonce may belong to the connection it came on (live555): the answer goes on that connection.  A
            # camera that itself closes it (Connection: close) must take its nonce on a new one, or no client could log
            # in, so an answer there is checked as surely as on the same one.
            rtsp = ep["scheme"].startswith("rtsp")
            challenges = _challenges(headers)
            said_close = asker.said_close
            try:
                if status == 401:
                    auth, sure = _authorization("DESCRIBE" if rtsp else "GET", ep["uri"], ep["user"], ep["password"],
                                                challenges)
                    if auth is None:
                        return "unknown", status
                    status, headers = asker.ask(auth, 3)
                    if (status == 401 and rtsp and auth.startswith("Digest ") and asker.last_fresh and not said_close
                            and asker.sock is not None):
                        # it went on a new connection after all (the camera had closed the old one without a word):
                        # this 401 carries the new connection's own challenge, so answer that, there, once
                        auth, sure = _authorization("DESCRIBE", ep["uri"], ep["user"], ep["password"],
                                                    _challenges(headers))
                        if auth is None:
                            return "unknown", status
                        said_close = asker.said_close
                        status, headers = asker.ask(auth, 4)
                    if status == 401:
                        # only a refusal of an answer the camera surely could check is a wrong password; else FFmpeg
                        stale = any(s == "digest" and p.get("stale", "").lower() == "true"
                                    for s, p in _challenges(headers))
                        # an RTSP Digest answer on another connection than its challenge's, unasked by the camera
                        moved = rtsp and auth.startswith("Digest ") and asker.last_fresh and not said_close
                        if not sure or stale or moved:
                            return "unknown", status
            except (_Unreachable, _NoAnswer, _Garbled, OSError):
                return "unknown", None
        if status == 401:
            return "unauthorized", status
        if status == 404:
            return "not_found", status
        if 200 <= status < 300:
            return "ok", status
        return "unknown", status
    finally:
        asker.close()


HANGUP_WAIT_S = 0.2       # how long the NVR login check watches a connection for the camera closing it after a 401


def _hung_up(sock: socket.socket) -> bool:
    """Whether the camera closed this connection (an end of stream waiting on it within HANGUP_WAIT_S).  A camera that
    closes after each answer without saying so would never read a request sent on it.  TLS: not looked at (False)."""
    if isinstance(sock, ssl.SSLSocket):
        return False
    try:
        ready, _, _ = select.select([sock], [], [], HANGUP_WAIT_S)
        return bool(ready) and sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def check_login(url: str, deadline: float, in_path: bool = False) -> tuple[str, int | None]:
    """The NVR scan's login check (B9, #36): at most ONE request carries the user name and password, so a wrong
    password costs the NVR account one failed login, not one per channel (some NVRs lock the account after a few).
    A DESCRIBE without them first, for the challenge; then, only when it answers 401, the one DESCRIBE with them, on
    the connection the challenge came on (live555 keeps a Digest nonce per connection).  A camera that closed that
    connection after its challenge without saying so (seen within HANGUP_WAIT_S) is asked for its challenge again,
    still without credentials, on a new one; one that closes that one too gets the answer on a third.  in_path: the URL's path carries the credentials (XMEye), so the first DESCRIBE is that one request.
    Returns (result, status):
    - "accepted": the request with the credentials was not refused (any status but 401: 2xx, 404 for a channel with
      no camera, 503 ...);
    - "open": the DESCRIBE without credentials was answered 2xx: this channel asks for no login;
    - "no_login": the DESCRIBE without credentials was answered neither 401 nor 2xx (404: no camera on this channel;
      403, 503 ...): nothing was checked here;
    - "bad_credentials": 401 to the one request with the credentials (answered as the camera asked: Basic, or Digest
      with MD5 or SHA-256 not called stale), to XMEye's, or to the first DESCRIBE when no user name was typed;
    - "unreachable" (the TCP connect failed), "no_answer" (connected, but no camera answer: as check_access's
      "silent"), "unknown" (a challenge it cannot answer, or answer for sure; an answer it cannot read; TLS; a
      connection closed twice after the challenge without a word; its time ran out).
    Nothing runs past `deadline` (time.monotonic()) but the name lookup."""
    ep = _endpoint(url)
    if ep is None:
        return "unknown", None
    rtsp = ep["scheme"].startswith("rtsp")
    asker = _Asker(ep, deadline)
    try:
        try:
            status, headers = asker.ask(None, 1, again=not in_path)
        except _Unreachable:
            return "unreachable", None
        except _NoAnswer:
            return "no_answer", None
        except (_Garbled, OSError):
            return "unknown", None
        if status == 401 and (in_path or ep["user"] is None):
            return "bad_credentials", status
        if in_path:
            return "accepted", status
        if 200 <= status < 300:
            return "open", status
        if status != 401:
            return "no_login", status
        try:
            if asker.sock is not None and _hung_up(asker.sock):
                asker.close()
            if asker.sock is None and not asker.said_close:
                status, headers = asker.ask(None, 2)
                if status != 401:       # a challenge, then none on the next connection: not a camera to guess at
                    return "unknown", status
                if asker.sock is not None and _hung_up(asker.sock):
                    asker.close()       # again: the answer goes on a new connection (a 401 there is "unknown")
            said_close = asker.said_close
            auth, sure = _authorization("DESCRIBE" if rtsp else "GET", ep["uri"], ep["user"], ep["password"],
                                        _challenges(headers))
            if auth is None:
                return "unknown", status
            status, headers = asker.ask(auth, 3, again=False)       # the one request with the credentials
        except (_Unreachable, _NoAnswer, _Garbled, OSError):
            return "unknown", None
        if status != 401:
            return "accepted", status
        stale = any(s == "digest" and p.get("stale", "").lower() == "true" for s, p in _challenges(headers))
        # an RTSP Digest answer that went on another connection than its challenge's, unasked by the camera
        moved = rtsp and auth.startswith("Digest ") and asker.last_fresh and not said_close
        if not sure or stale or moved:
            return "unknown", status
        return "bad_credentials", status
    finally:
        asker.close()


def _reachable(ep: dict, deadline: float | None = None) -> bool:
    try:
        _tcp(ep, CONNECT_TIMEOUT_S, deadline).close()
        return True
    except _Unreachable:
        return False


def grey_share(frame: np.ndarray) -> float:
    """Share of the picture that is FFmpeg's grey fill: what its H.265 decoder puts in for the reference frames
    it never received, when a reader joins a stream between two key frames.  The fill is Y=U=V=128, which
    comes out as exactly RGB (130, 130, 130) (or 128 for a full-range stream), so an 8x8 block counts when it
    is flat (no channel varies by more than 2), neutral (R, G and B means within 1.5) and 126-132 bright.
    A real scene can fill that test too: a neutral mid-grey floor or wall (concrete, grey paint) under auto white
    balance and exposure, in a low-bitrate sub-stream whose 8x8 blocks come out flat, over a quarter of the picture.
    Its test then waits KEYFRAME_WAIT_S and says the picture may be incomplete (probe_camera_connection,
    "complete").  Seen on synthetic frames (review round 9), not checked on a real camera."""
    h, w = frame.shape[:2]
    if w > 320:     # every n-th pixel: exact values, unlike an averaging resize, which mixes block edges
        frame = cv2.resize(frame, (320, max(8, round(h * 320 / w))), interpolation=cv2.INTER_NEAREST)
    if frame.ndim == 2:
        frame = np.repeat(frame[..., None], 3, axis=2)
    h8, w8 = frame.shape[0] // 8 * 8, frame.shape[1] // 8 * 8
    if not h8 or not w8:
        return 0.0
    blocks = frame[:h8, :w8, :3].reshape(h8 // 8, 8, w8 // 8, 8, 3).swapaxes(1, 2).reshape(-1, 64, 3).astype(np.int16)
    flat = (blocks.max(axis=1) - blocks.min(axis=1)).max(axis=1) <= 2
    mean = blocks.mean(axis=1)
    neutral = mean.max(axis=1) - mean.min(axis=1) <= 1.5
    mid = np.abs(mean.mean(axis=1) - 129.0) <= 3.0
    return float((flat & neutral & mid).mean())


def mosaic(img: np.ndarray, cols: int = MOSAIC_COLS) -> np.ndarray:
    """The whole picture as cols blocks across: the camera's view stays recognisable, faces do not.  Used for
    the dialog's thumbnail while blur_faces is on (the default), which runs no detector to find the faces."""
    h, w = img.shape[:2]
    cols = max(1, min(cols, w))
    rows = max(1, min(h, round(h * cols / w)))
    small = cv2.resize(img, (cols, rows), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)


def _open(source_url: str, timeout_s: float):
    api = cv2.CAP_FFMPEG if cv2.videoio_registry.hasBackend(cv2.CAP_FFMPEG) else cv2.CAP_ANY
    params: list[int] = []
    for prop in ("CAP_PROP_OPEN_TIMEOUT_MSEC", "CAP_PROP_READ_TIMEOUT_MSEC"):
        if hasattr(cv2, prop):
            params += [getattr(cv2, prop), int(timeout_s * 1000)]
    if params:
        try:
            return cv2.VideoCapture(source_url, api, params)
        except Exception:
            pass
    return cv2.VideoCapture(source_url)


def _whole_frame(cap, first: np.ndarray, wait_s: float) -> tuple[np.ndarray, bool]:
    """(frame, complete): the first frame unless it is mostly grey (H.265 joined between key frames); then the
    frames that follow, until the key frame arrives (the grey share drops at once, to under half of the frame
    before and under GREY_SHARE) or wait_s runs out (the least grey frame read)."""
    share = grey_share(first)
    if share < GREY_SHARE:
        return first, True
    best, best_share, prev = first, share, share
    deadline = time.perf_counter() + wait_s
    while time.perf_counter() < deadline:
        ret, frame = cap.read()
        if not ret or frame is None or frame.size == 0:
            break
        share = grey_share(frame)
        if share < best_share:
            best, best_share = frame, share
        if share < GREY_SHARE and share <= 0.5 * prev:
            return frame, True
        prev = share
    return best, best_share < GREY_SHARE


def probe_camera_connection(source_url: str, timeout_s: float = 3.5, *, picture: bool = True,
                            blur: bool = True, precheck: bool = True) -> dict[str, Any]:
    """Test one stream: {"ok": True, latency_ms, width, height, snapshot_jpeg_b64, snapshot_blurred, complete,
    message} or {"ok": False, "code": "unreachable" | "bad_credentials" | "no_video", hint, latency_ms,
    message, error}.  Blocks for up to the checks' timeouts, timeout_s for FFmpeg to open (and per read) and,
    with picture, KEYFRAME_WAIT_S: run it in a worker thread.

    precheck: a TCP connect and a DESCRIBE / GET first (check_access), so most wrong addresses, wrong passwords and
    ports where nothing answers as a camera never wait in FFmpeg's open, which OpenCV runs one at a time for the
    whole process.  What the check leaves to FFmpeg does wait there: a Digest challenge it answers only in part or
    not at all, one called stale, an RTSP camera that closed the connection after its challenge without saying so
    twice (the new connection's own challenge is answered once), another status (403, 454, 503), an answer it
    cannot read, TLS it cannot speak, or its time budget running out.
    picture: a thumbnail of the first whole frame (no grey H.265 frame), pixelated as a whole while blur is on.
    The wait for that frame is checked between reads: a stream that stalls adds up to one read timeout (timeout_s).
    latency_ms is the time to the first decoded frame.  The text of an exception is redacted: it may quote the URL."""
    t0 = time.perf_counter()
    if precheck:
        try:
            access, _ = check_access(source_url)
        except Exception as e:      # a fault of this check must not hide the camera: FFmpeg decides
            log.warning("connection check failed: %s", redact(e))
            access = "unknown"
        if access == "unreachable":
            return _fail("unreachable", t0)
        if access == "unauthorized":
            return _fail("bad_credentials", t0)
        if access == "not_found":
            return _fail("no_video", t0, "The camera answered that this stream does not exist (404): check the "
                                         "channel and the brand.", hint="not_found")
        if access == "silent":
            return _fail("no_video", t0, "Connected, but nothing there answered as a camera stream: check the "
                                         "port.", hint="no_answer")
    cap = None
    try:
        cap = _open(source_url, timeout_s)
        if not cap.isOpened():
            return _fail("no_video", t0, "The stream did not open.")
        ret, frame = cap.read()
        latency_ms = int((time.perf_counter() - t0) * 1000)
        if not ret or frame is None or frame.size == 0:
            return _fail("no_video", t0, "The stream opened, but no frame could be decoded.")
        h, w = frame.shape[:2]
        res: dict[str, Any] = {"ok": True, "code": None, "latency_ms": latency_ms, "width": w, "height": h,
                               "message": f"Connected ({w}x{h}, {latency_ms} ms)"}
        if not picture:
            return res
        frame, complete = _whole_frame(cap, frame, KEYFRAME_WAIT_S)
        thumb_w = min(THUMB_W, w)
        thumb = cv2.resize(frame, (thumb_w, max(1, int(h * thumb_w / w))), interpolation=cv2.INTER_AREA)
        if blur:
            thumb = mosaic(thumb)
        ok, buf = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 75])
        res.update(snapshot_jpeg_b64=base64.b64encode(buf.tobytes()).decode("ascii") if ok else "",
                   snapshot_blurred=bool(blur), complete=complete)
        return res
    except Exception as e:
        return _fail("no_video", t0, f"The test failed: {redact(e)}")
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


# What a failed NVR scan says, by code (the dashboard shows its own translation of the code)
NVR_FAIL_TEXT = {
    "unreachable": FAIL_TEXT["unreachable"],
    "bad_credentials": "The NVR refused the user name or password. This scan tried them once and asked no channel; "
                       "check them before scanning again (each scan with a wrong password is one failed login).",
    "no_answer": "Connected, but nothing there answered as an NVR: check the port (RTSP, 554 by default).",
    "login_unknown": "SayGuard could not tell whether the NVR accepted the user name and password, so it asked no "
                     "channel (a wrong password tried on every channel could lock the account). Test the channels "
                     "one at a time instead.",
}
# what check_access found on a channel that has no picture to read -> its "code"; "ok" and "unknown" are read
_CHANNEL_CODE = {"not_found": "not_found", "silent": "no_answer", "unreachable": "unreachable",
                 "unauthorized": "bad_credentials"}


def scan_nvr(brand: str, ip: str, port: int = 554, user: str = "", password: str = "",
             max_channels: int = NVR_MAX_CHANNELS, *, blur: bool = True) -> dict[str, Any]:
    """List an NVR's channels for the owner to pick from (B9, #36).  Blocks for up to about a minute and a half: run
    it in a worker thread.  Every URL is built first, so a brand without channels (FieldError) fails before anything
    is sent.  Nothing on the NVR is changed: SayGuard itself sends only RTSP DESCRIBE, and FFmpeg reads one picture of
    each channel that answered (OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN), as the dashboard's camera test does.

    1. A TCP connect to the address.
    2. The login, once (check_login), before anything else is asked: channels 1, 2, ... in turn until one asks for a
       login or answers 2xx (usually channel 1).  A refused password stops the scan there: no channel is asked with it.
    3. The other channels, NVR_PARALLEL at a time: check_access, with the credentials just checked.
    4. A thumbnail of each channel that answered 200 (or that the check could not read), NVR_PARALLEL at a time
       (OpenCV still opens one FFmpeg stream at a time), pixelated as a whole while `blur` is on.
    Steps 2-4 start nothing after NVR_SCAN_BUDGET_S from the start; what is running then still finishes.

    {"ok": False, "code": "unreachable" | "bad_credentials" | "no_answer" | "login_unknown", "message", "brand",
    "ip", "port", "channels": []}, or {"ok": True, "login": "checked" | "not_needed" | "not_checked", "brand", "ip",
    "port", "channels": [{"channel", "online", "code", "url" (redacted), and for a picture read: "width", "height",
    "latency_ms", "snapshot_jpeg_b64", "snapshot_blurred", "complete"}]}.  "ip" and "port" are the address as
    POST /api/cameras saves it.  A channel's "online" is true when a picture came, or when it answered 200 but the
    time ran out before its picture was read ("code": "not_scanned"); else "code" says why: "not_found" (404: no
    camera there), "no_video" (FFmpeg read no picture), "no_answer", "unreachable", "bad_credentials", "unknown" (an
    answer the check could not read, and no picture either) or "not_scanned" (the time ran out first)."""
    brand_key = brand.strip().lower()
    urls = [build_rtsp_url(brand, ip, port, user, password, channel=ch, stream="sub")
            for ch in range(1, max_channels + 1)]
    host, port = host_port(ip, port)
    head = {"brand": brand_key, "ip": host, "port": port}
    deadline = time.monotonic() + NVR_SCAN_BUDGET_S

    def failed(code: str) -> dict[str, Any]:
        return {"ok": False, "code": code, "message": NVR_FAIL_TEXT[code], **head, "channels": []}

    ep = _endpoint(urls[0])
    if ep is None or not _reachable(ep, deadline):
        return failed("unreachable")
    # 2. the login, once
    access: dict[int, str] = {}         # channel -> what check_access would say of it
    login = "not_checked"
    for ch, url in enumerate(urls, start=1):
        if time.monotonic() >= deadline:
            break
        try:
            result, status = check_login(url, deadline, in_path=brand_key == "xmeye")
        except Exception as e:      # a fault of this check: nothing more is sent with credentials it did not check
            log.warning("NVR login check failed: %s", redact(e))
            result, status = "unknown", None
        if result in ("bad_credentials", "unreachable", "no_answer"):
            return failed(result)
        if result == "unknown":
            return failed("login_unknown")
        access[ch] = "not_found" if status == 404 else "ok" if status and 200 <= status < 300 else "unknown"
        if result == "no_login":
            continue
        login = "checked" if result == "accepted" else "not_needed"
        break
    # 3. the other channels, with the credentials just checked
    rest = [ch for ch in range(1, max_channels + 1) if ch not in access]

    def ask(ch: int) -> str | None:
        if login == "not_checked" or time.monotonic() >= deadline:
            return None
        try:
            return check_access(urls[ch - 1], deadline)[0]
        except Exception as e:      # a fault of this check: FFmpeg decides, as for the dialog's test
            log.warning("NVR channel check failed: %s", redact(e))
            return "unknown"

    with ThreadPoolExecutor(NVR_PARALLEL) as pool:
        for ch, found in zip(rest, pool.map(ask, rest)):
            if found is not None:
                access[ch] = found
    channels: dict[int, dict[str, Any]] = {}
    to_read: list[int] = []
    for ch, url in enumerate(urls, start=1):
        channels[ch] = {"channel": ch, "online": False, "code": "not_scanned", "url": redact(url)}
        found = access.get(ch)
        # a channel that answered 200, or whose answer the check could not read once the login was checked (FFmpeg
        # would send the credentials it had not checked otherwise), gets its picture read
        if found == "ok" or (found == "unknown" and login != "not_checked"):
            to_read.append(ch)
        elif found is not None:
            channels[ch]["code"] = _CHANNEL_CODE.get(found, "unknown")
    # 4. a thumbnail of each channel that answered (or could not be read)

    def read(ch: int) -> dict[str, Any] | None:
        if time.monotonic() >= deadline:
            return None
        return probe_camera_connection(urls[ch - 1], NVR_OPEN_TIMEOUT_S, blur=blur, precheck=False)

    with ThreadPoolExecutor(NVR_PARALLEL) as pool:
        for ch, test in zip(to_read, pool.map(read, to_read)):
            c = channels[ch]
            if test is None:        # no time left: a channel that answered 200 is there, without its picture
                c.update(online=access[ch] == "ok", code="not_scanned")
            elif test.get("ok"):
                c.update(online=True, code=None, **{k: test.get(k) for k in (
                    "width", "height", "latency_ms", "snapshot_jpeg_b64", "snapshot_blurred", "complete")})
            else:
                c.update(online=False, code="no_video" if access[ch] == "ok" else "unknown")
    return {"ok": True, "login": login, **head, "channels": [channels[ch] for ch in sorted(channels)]}

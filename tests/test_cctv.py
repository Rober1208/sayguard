"""CCTV brand presets: exact RTSP URLs, credential escaping, channel limits and redaction.

No network: every probe is faked.  Addresses are from the documentation range (RFC 5737)."""
from __future__ import annotations

import time
from urllib.parse import unquote, urlsplit

import pytest

pytest.importorskip("cv2")

from sayguard import cctv
from sayguard.cctv import CAMERA_TEMPLATES, build_rtsp_url, probe_camera_connection, scan_nvr
from sayguard.sources import redact

IP = "192.0.2.10"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """The NVR scan's TCP check, login check and channel checks would wait for a documentation-range address; every
    one is faked here (tests/test_camera_nvr.py asks a real server on 127.0.0.1)."""
    monkeypatch.setattr(cctv, "_reachable", lambda ep, deadline=None: True)
    monkeypatch.setattr(cctv, "check_login", lambda url, deadline, in_path=False: ("accepted", 200))
    monkeypatch.setattr(cctv, "check_access", lambda url, deadline=None: ("ok", 200))

# brand -> (sub stream, main stream) for channel 1, user "admin", password "pw", port 554
EXPECTED = {
    "hikvision": ("rtsp://admin:pw@192.0.2.10:554/Streaming/Channels/102",
                  "rtsp://admin:pw@192.0.2.10:554/Streaming/Channels/101"),
    "dahua": ("rtsp://admin:pw@192.0.2.10:554/cam/realmonitor?channel=1&subtype=1",
              "rtsp://admin:pw@192.0.2.10:554/cam/realmonitor?channel=1&subtype=0"),
    "uniview": ("rtsp://admin:pw@192.0.2.10:554/unicast/c1/s1/live",
                "rtsp://admin:pw@192.0.2.10:554/unicast/c1/s0/live"),
    "hanwha": ("rtsp://admin:pw@192.0.2.10:554/profile2/media.smp",
               "rtsp://admin:pw@192.0.2.10:554/profile1/media.smp"),
    "vivotek": ("rtsp://admin:pw@192.0.2.10:554/live2.sdp",
                "rtsp://admin:pw@192.0.2.10:554/live.sdp"),
    "xmeye": ("rtsp://192.0.2.10:554/user=admin&password=pw&channel=1&stream=1.sdp",
              "rtsp://192.0.2.10:554/user=admin&password=pw&channel=1&stream=0.sdp"),
}

# characters that change a URL's structure when left raw
TRICKY_USER = "op@site:1"
TRICKY_PASS = "p@ss/w:rd#1&x=y"
TRICKY_USER_ENC = "op%40site%3A1"
TRICKY_PASS_ENC = "p%40ss%2Fw%3Ard%231%26x%3Dy"


def test_the_six_brands_are_covered():
    assert set(EXPECTED) == set(CAMERA_TEMPLATES) - {"custom"}


@pytest.mark.parametrize("brand", sorted(EXPECTED))
def test_sub_stream_url(brand):
    assert build_rtsp_url(brand, IP, 554, "admin", "pw", channel=1, stream="sub") == EXPECTED[brand][0]


@pytest.mark.parametrize("brand", sorted(EXPECTED))
def test_main_stream_url(brand):
    assert build_rtsp_url(brand, IP, 554, "admin", "pw", channel=1, stream="main") == EXPECTED[brand][1]


def test_sub_stream_is_the_default():
    assert build_rtsp_url("hikvision", IP, 554, "admin", "pw") == EXPECTED["hikvision"][0]


@pytest.mark.parametrize("brand,sub_url", [
    ("hikvision", "rtsp://admin:pw@192.0.2.10:554/Streaming/Channels/302"),
    ("dahua", "rtsp://admin:pw@192.0.2.10:554/cam/realmonitor?channel=3&subtype=1"),
    ("uniview", "rtsp://admin:pw@192.0.2.10:554/unicast/c3/s1/live"),
    ("xmeye", "rtsp://192.0.2.10:554/user=admin&password=pw&channel=3&stream=1.sdp"),
])
def test_nvr_channel_number_is_used(brand, sub_url):
    assert build_rtsp_url(brand, IP, 554, "admin", "pw", channel=3) == sub_url


@pytest.mark.parametrize("channel", [1, 2, 9, 10, 16, 17, 32, 64])
def test_hikvision_stream_id_is_channel_times_100_plus_stream_type(channel):
    """Hikvision's ISAPI guide: ID = channel No. x 100 + stream type (1 main, 2 sub), so channel 16's main stream is
    1601; on a recorder with 16 analog inputs the IP channels are 17-32 (docs/CAMERA_SIMULATOR.md section 11)."""
    for stream, kind in (("sub", 2), ("main", 1)):
        url = build_rtsp_url("hikvision", IP, 554, "admin", "pw", channel=channel, stream=stream)
        assert urlsplit(url).path == f"/Streaming/Channels/{channel * 100 + kind}"


@pytest.mark.parametrize("channel", [1, 2, 16, 32, 64])
def test_dahua_channel_and_subtype_follow_the_manual(channel):
    """Dahua's manuals: channel=N from 1 (on an NVR, the camera's channel there), subtype 0 main and 1 sub."""
    for stream, subtype in (("sub", 1), ("main", 0)):
        url = build_rtsp_url("dahua", IP, 554, "admin", "pw", channel=channel, stream=stream)
        assert url.endswith(f":554/cam/realmonitor?channel={channel}&subtype={subtype}")


@pytest.mark.parametrize("brand", ["hikvision", "dahua"])
def test_checked_brands_default_to_rtsp_port_554_and_user_admin(brand):
    """Both vendors' documents give RTSP port 554 and the user admin."""
    assert (CAMERA_TEMPLATES[brand]["default_port"], CAMERA_TEMPLATES[brand]["default_user"]) == (554, "admin")


@pytest.mark.parametrize("brand,password", [
    ("hikvision", 'Hk:p@ss/w#rd%&?"9'),           # any ASCII special character (Hikvision lists no exceptions)
    ("dahua", "Dh@/#%?!=+,(1)"),                  # Dahua's passwords exclude ' " ; : &
])
def test_vendor_style_passwords_survive_the_url(brand, password):
    url = build_rtsp_url(brand, IP, 554, "admin", password, channel=2)
    parts = urlsplit(url)
    assert (parts.hostname, parts.port, unquote(parts.password)) == (IP, 554, password)
    assert "#" not in url and "?" not in url.split("@")[0] and "/" not in parts.netloc


def test_port_given_with_the_address_wins():
    assert build_rtsp_url("hikvision", "192.0.2.10:8554", 554, "admin", "pw") == \
        "rtsp://admin:pw@192.0.2.10:8554/Streaming/Channels/102"


def test_no_credentials_no_userinfo():
    assert build_rtsp_url("hikvision", IP, 554) == "rtsp://192.0.2.10:554/Streaming/Channels/102"


@pytest.mark.parametrize("brand", ["hikvision", "dahua", "uniview", "hanwha", "vivotek"])
def test_credentials_with_url_characters_are_escaped_in_userinfo(brand):
    url = build_rtsp_url(brand, IP, 554, TRICKY_USER, TRICKY_PASS)
    assert url.startswith(f"rtsp://{TRICKY_USER_ENC}:{TRICKY_PASS_ENC}@{IP}:554/")
    parts = urlsplit(url)                      # the structure survives: host, port, credentials
    assert parts.hostname == IP and parts.port == 554
    assert unquote(parts.username) == TRICKY_USER
    assert unquote(parts.password) == TRICKY_PASS


def test_credentials_with_url_characters_are_escaped_in_xmeye_path():
    url = build_rtsp_url("xmeye", IP, 554, TRICKY_USER, TRICKY_PASS, channel=2)
    assert url == (f"rtsp://{IP}:554/user={TRICKY_USER_ENC}&password={TRICKY_PASS_ENC}"
                   "&channel=2&stream=1.sdp")
    parts = urlsplit(url)
    assert parts.hostname == IP and parts.port == 554 and parts.username is None
    assert not parts.fragment                  # a raw '#' would cut the URL here


CUSTOM = "rtsp://198.51.100.7:554/stream1"


def test_custom_brand_keeps_the_whole_url():
    assert build_rtsp_url("custom", CUSTOM) == CUSTOM
    assert build_rtsp_url("custom", f" {CUSTOM} ", 8554) == CUSTOM     # the URL's own port; no guessing


def test_custom_brand_puts_typed_credentials_into_the_url_escaped():
    """Before: the endpoint dropped the user name and password fields for a custom URL."""
    url = build_rtsp_url("custom", CUSTOM, 554, TRICKY_USER, TRICKY_PASS)
    assert url == f"rtsp://{TRICKY_USER_ENC}:{TRICKY_PASS_ENC}@198.51.100.7:554/stream1"
    parts = urlsplit(url)
    assert parts.hostname == "198.51.100.7" and parts.port == 554 and parts.path == "/stream1"
    assert unquote(parts.username) == TRICKY_USER and unquote(parts.password) == TRICKY_PASS
    assert build_rtsp_url("custom", "http://198.51.100.7/video.mjpg", 554, "op", "pw") == \
        "http://op:pw@198.51.100.7/video.mjpg"


def test_custom_url_with_credentials_in_it_and_in_the_fields_is_refused():
    with_creds = "rtsp://admin:pw@198.51.100.7:554/stream1"
    assert build_rtsp_url("custom", with_creds) == with_creds          # fields empty: kept as typed
    with pytest.raises(ValueError, match="帳號密碼"):
        build_rtsp_url("custom", with_creds, 554, "op", "pw2")


@pytest.mark.parametrize("address", [IP, "192.0.2.10:554", "cam01.site.example"])
def test_custom_brand_needs_a_whole_url_not_a_bare_address(address):
    """There is no path to guess for an unknown camera ('/live' was made up)."""
    with pytest.raises(ValueError, match="rtsp://"):
        build_rtsp_url("custom", address, 554, "admin", "pw")


@pytest.mark.parametrize("brand", ["hanwha", "vivotek"])
def test_templates_without_a_channel_field_are_single_camera_only(brand):
    assert "單機" in CAMERA_TEMPLATES[brand]["notes"]
    assert build_rtsp_url(brand, IP, 554, "admin", "pw", channel=1)      # channel 1 is fine
    with pytest.raises(ValueError, match="單機"):
        build_rtsp_url(brand, IP, 554, "admin", "pw", channel=2)


def test_hanwha_error_names_the_brand():
    with pytest.raises(ValueError, match="Hanwha"):
        build_rtsp_url("hanwha", IP, 554, "admin", "pw", channel=4, stream="main")


def test_hanwha_notes_do_not_present_the_profiles_as_verified():
    """Which profile is the main and which the sub stream was not checked (#38 checked Hikvision and Dahua only)."""
    assert "未經實機驗證" in CAMERA_TEMPLATES["hanwha"]["notes"]


@pytest.mark.parametrize("kwargs", [{"channel": 0}, {"channel": -1}, {"stream": "third"}])
def test_bad_channel_or_stream_is_rejected(kwargs):
    with pytest.raises(ValueError):
        build_rtsp_url("hikvision", IP, 554, "admin", "pw", **kwargs)


@pytest.mark.parametrize("brand", ["hikvison", "axis", ""])     # a typo, an unlisted brand, nothing
def test_unknown_brand_is_rejected_not_treated_as_custom(brand):
    with pytest.raises(ValueError, match="廠牌"):
        build_rtsp_url(brand, IP, 554, "admin", "pw")


@pytest.mark.parametrize("ip", [CUSTOM, "http://198.51.100.7/video.mjpg"])
def test_custom_url_has_no_channel_so_channel_2_is_rejected(ip):
    assert build_rtsp_url("custom", ip, 554, "admin", "pw", channel=1)
    with pytest.raises(ValueError, match="通道"):
        build_rtsp_url("custom", ip, 554, "admin", "pw", channel=2)


@pytest.mark.parametrize("brand", ["custom", "nosuchbrand"])
def test_nvr_scan_of_custom_or_unknown_brand_fails_before_probing(monkeypatch, brand):
    """Before: every 'channel' was the same URL, so a scan reported N identical online channels."""
    calls: list[str] = []
    monkeypatch.setattr(cctv, "probe_camera_connection", _fake_probe(calls))
    logins: list[str] = []
    monkeypatch.setattr(cctv, "check_login", lambda url, deadline, in_path=False: logins.append(url))
    with pytest.raises(ValueError):
        scan_nvr(brand, IP, 554, "admin", "pw", max_channels=4)
    assert calls == [] and logins == []


@pytest.mark.parametrize("field,expected", [
    ("192.0.2.10", "rtsp://admin:pw@192.0.2.10:554/Streaming/Channels/102"),
    (" 192.0.2.10 ", "rtsp://admin:pw@192.0.2.10:554/Streaming/Channels/102"),
    ("192.0.2.10:8554", "rtsp://admin:pw@192.0.2.10:8554/Streaming/Channels/102"),
    ("nvr-01.site.example", "rtsp://admin:pw@nvr-01.site.example:554/Streaming/Channels/102"),
    ("[2001:db8::10]:8554", "rtsp://admin:pw@[2001:db8::10]:8554/Streaming/Channels/102"),
])
def test_address_field_accepts_host_and_optional_port(field, expected):
    assert build_rtsp_url("hikvision", field, 554, "admin", "pw") == expected


@pytest.mark.parametrize("field", [
    "rtsp://admin:Zq7secretpw@192.0.2.10",       # a whole URL pasted with its credentials
    "admin:Zq7secretpw@192.0.2.10",
    "192.0.2.10/Streaming/Channels/101",
    "192.0.2.10:notaport",
    "192.0.2.10:70000",
    "",
    # B6, review round 4: the test used to drop a scheme and a trailing '/', which saving a camera refuses (no
    # scheme, no path: docs/INTERFACES.md section 3), so a test passed that could not be saved
    " rtsp://192.0.2.10/ ", "http://192.0.2.10:8554", "192.0.2.10/", "cam-", "-cam", "cam.",
])
def test_address_field_with_anything_else_is_rejected(field):
    """Before: 'rtsp://admin:pw@host' became host 'admin', and the typed user name and password
    went to whatever 'admin' resolves to on the LAN."""
    with pytest.raises(ValueError):
        build_rtsp_url("hikvision", field, 554, "u", "p")


@pytest.mark.parametrize("url", [
    "rtsp://198.51.100.7:554/stream1", "RTSP://198.51.100.7/s", "rtsps://198.51.100.7/s",
    "http://198.51.100.7/video.mjpg", "https://198.51.100.7/video.mjpg",
    "rtsp://admin:my pa#ss@198.51.100.7/live",
])
def test_check_stream_url_accepts_network_streams(url):
    assert cctv.check_stream_url(f"  {url} ") == url


@pytest.mark.parametrize("url", [
    "C:/Windows/Web/Wallpaper/img0.jpg", "/etc/passwd", "file:///C:/Users/x/photo.jpg",
    "concat:a.mp4|b.mp4", "subfile,,start,0,end,0,,:x.mp4", "rtsp:///no-host", "ftp://198.51.100.7/x",
    "rtsp://[::1", "", "0",
])
def test_check_stream_url_rejects_files_and_other_schemes(url):
    with pytest.raises(ValueError, match="rtsp://"):
        cctv.check_stream_url(url)


@pytest.mark.parametrize("ch", ["\n", "\r", "\t", "\x0b", "\x00", "\x7f", "\x85", "\u2028"])
def test_check_stream_url_rejects_control_characters(ch):
    with pytest.raises(ValueError, match="控制字元"):
        cctv.check_stream_url(f"rtsp://admin:S3c{ch}r3t@198.51.100.7/live")


@pytest.mark.parametrize("url", ["file:///C:/Users/x/photo.jpg", "ftp://198.51.100.7/x", "rtsp:///no-host"])
def test_custom_brand_full_url_is_checked_too(url):
    with pytest.raises(ValueError):
        build_rtsp_url("custom", url)


# ---- redaction (sayguard.sources.redact is the single place that masks credentials) ----

@pytest.mark.parametrize("raw,masked", [
    ("rtsp://admin:pw@192.0.2.10:554/Streaming/Channels/102",
     "rtsp://***@192.0.2.10:554/Streaming/Channels/102"),
    ("rtsp://192.0.2.10:554/user=admin&password=pw&channel=1&stream=1.sdp",
     "rtsp://192.0.2.10:554/user=***&password=***&channel=1&stream=1.sdp"),
    ("http://198.51.100.7/cgi?usr=op&pwd=pw&x=1", "http://198.51.100.7/cgi?usr=***&pwd=***&x=1"),
    ("rtsp://admin:p@ss@192.0.2.10/live", "rtsp://***@192.0.2.10/live"),   # raw '@' in a password
    ("rtsp://admin:my pa#ss@192.0.2.10/live", "rtsp://***@192.0.2.10/live"),   # raw ' ' and '#'
    ("rtsp://192.0.2.10/user=op&password=my pa#ss;x&channel=1",
     "rtsp://192.0.2.10/user=***&password=***&channel=1"),
    ("cannot open rtsp://admin:pw@192.0.2.10/live now", "cannot open rtsp://***@192.0.2.10/live now"),
    ("rtsp://192.0.2.10:554/live", "rtsp://192.0.2.10:554/live"),
    ("cam01", "cam01"),
    (0, "0"),
    # raw '/' in a userinfo password: FFmpeg ends the host there, so it never connects and is logged
    ("rtsp://admin:Zq7/secret@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("rtsp://admin:a/b@c@198.51.100.7:554/live?x=1", "rtsp://***@198.51.100.7:554/live?x=1"),
    # raw '@' before the raw '/', and raw '/' together with '#', '?' or a space
    ("rtsp://admin:p@ss/w0rd@192.0.2.1/live", "rtsp://***@192.0.2.1/live"),
    ("rtsp://admin:Zq7@secret/x@192.0.2.1/live", "rtsp://***@192.0.2.1/live"),
    ("rtsp://admin:a/b#c@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("rtsp://admin:a/b?c@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("rtsp://admin:pa ss/x@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("cannot open rtsp://admin:Zq7 se/cret@198.51.100.7/live", "cannot open rtsp://***@198.51.100.7/live"),
    # each line on its own: a second line keeps its host
    ("a rtsp://op:Zq7@192.0.2.10/x\nb rtsp://192.0.2.11/y", "a rtsp://***@192.0.2.10/x\nb rtsp://192.0.2.11/y"),
    # tokens and keys in snapshot/MJPEG URLs
    ("http://198.51.100.7/snapshot.cgi?token=Zq7secret", "http://198.51.100.7/snapshot.cgi?token=***"),
    ("http://198.51.100.7/snap.cgi?auth=YWRtaW46WnE3", "http://198.51.100.7/snap.cgi?auth=***"),
    ("http://198.51.100.7/v?key=Zq7&w=640", "http://198.51.100.7/v?key=***&w=640"),
    ("http://198.51.100.7/v?apikey=Zq7", "http://198.51.100.7/v?apikey=***"),
    ("http://198.51.100.7/v?API_KEY=Zq7", "http://198.51.100.7/v?API_KEY=***"),
    ("http://198.51.100.7/v?access_token=Zq7&x=1", "http://198.51.100.7/v?access_token=***&x=1"),
    # user:pass@host without a scheme, at the start or inside a message
    ("admin:Zq7secret@198.51.100.7:554/live", "***@198.51.100.7:554/live"),
    ("cannot open admin:Zq7secret@198.51.100.7", "cannot open ***@198.51.100.7"),
    # parameter names some IPCs use
    ("http://198.51.100.7/videostream.cgi?loginuse=admin&loginpas=Zq7secret",
     "http://198.51.100.7/videostream.cgi?loginuse=***&loginpas=***"),
    ("http://198.51.100.7/snap.jpg?pw=Zq7secret", "http://198.51.100.7/snap.jpg?pw=***"),
    ("http://198.51.100.7/cgi?PSW=Zq7secret&x=1", "http://198.51.100.7/cgi?PSW=***&x=1"),
    # 'login' (in the credential parameter list of docs/INTERFACES.md, PR #61)
    ("http://198.51.100.7/snapshot.cgi?login=admin&password=Zq7secret&w=640",
     "http://198.51.100.7/snapshot.cgi?login=***&password=***&w=640"),
    ("rtsp://198.51.100.7:554/login=admin&password=Zq7secret&channel=1",
     "rtsp://198.51.100.7:554/login=***&password=***&channel=1"),
    # HiSilicon / INSTAR CGIs: the parameter name starts with '-'
    ("http://198.51.100.7/cgi-bin/hi3510/snap.cgi?&-getstream&-chn=2&-usr=admin&-pwd=Zq7secret",
     "http://198.51.100.7/cgi-bin/hi3510/snap.cgi?&-getstream&-chn=2&-usr=***&-pwd=***"),
    ("http://198.51.100.7/tmpfs/snap.jpg?-usr=admin&-pwd=Zq7secret&-w=640",
     "http://198.51.100.7/tmpfs/snap.jpg?-usr=***&-pwd=***&-w=640"),
    ("http://198.51.100.7/cgi?-LOGIN=admin&-Pwd=Zq7&secret&x=1", "http://198.51.100.7/cgi?-LOGIN=***&-Pwd=***&x=1"),
    # a raw '&' inside a parameter password: masked up to the next real parameter
    ("http://198.51.100.7/cgi?user=op&pwd=Zq7&secret", "http://198.51.100.7/cgi?user=***&pwd=***"),
    ("http://198.51.100.7/cgi?pwd=Zq7&secret&x=1", "http://198.51.100.7/cgi?pwd=***&x=1"),
    # a raw '@' inside a typed XMEye parameter password: masked with everything before it
    # (the built URL encodes it as %40, so this only happens with a typed custom URL)
    ("rtsp://192.0.2.10:554/user=admin&password=Zq7@secret&channel=1&stream=1.sdp",
     "rtsp://***&channel=1&stream=1.sdp"),
    # a parameter-like 'name=' inside a typed user:pass password does not hide the '@'
    ("rtsp://admin:Zq7?pw=cret@198.51.100.7/live", "rtsp://***"),
    ("rtsp://admin:Zq7/key=cret@198.51.100.7/live", "rtsp://***"),
    ("rtsp://admin:Zq7;sig=cr&token=et@198.51.100.7/live", "rtsp://***"),
    # characters str.splitlines() would take for a line end, inside a password
    ("rtsp://admin:S3c\x0br3t@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("rtsp://admin:S3c\x85r3t@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("rtsp://admin:S3c\u2028r3t@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    ("rtsp://admin:S3c\x1er3t@198.51.100.7/live", "rtsp://***@198.51.100.7/live"),
    # not credentials: left alone
    ("D:/videos/demo@2x.mp4", "D:/videos/demo@2x.mp4"),
    ("http://198.51.100.7/snap.jpg?width=640&height=360", "http://198.51.100.7/snap.jpg?width=640&height=360"),
    ("http://198.51.100.7/live?keyframe=1&monkey=2", "http://198.51.100.7/live?keyframe=1&monkey=2"),
    ("http://198.51.100.7/cgi?-chn=1&-loginx=2&-users=3", "http://198.51.100.7/cgi?-chn=1&-loginx=2&-users=3"),
    ("連線發生例外異常: timeout", "連線發生例外異常: timeout"),
])
def test_redact(raw, masked):
    assert redact(raw) == masked
    assert redact(redact(raw)) == masked       # idempotent


# Short ids: pytest puts the test id into the PYTEST_CURRENT_TEST environment variable, and an id
# made from these strings is longer than Windows allows for one (32767 characters), which made
# setup and teardown of every case fail there (Linux has no such limit, so CI did not see it).
# pytest before 9.2 builds the id from the whole string; 9.2 shortens long ones by default, but
# still does it with parametrize_long_str_id_strategy=legacy.
@pytest.mark.parametrize("hostile", [
    "rtsp://198.51.100.7/" + "://x" * 200_000,          # many '://' and no '@'
    "a:b" + " a:b@" * 200_000,                           # many user:pass@ without a scheme
    "?pwd=" + "&a" * 200_000,                            # many '&' inside a parameter value
    "rtsp://" + "x" * 800_000 + "@" + "/y" * 100_000,
    "?-pwd=" + "&-a" * 200_000,                          # the same with '-' names
], ids=["many-schemes", "many-bare-userinfo", "many-amps-in-a-value", "long-userinfo",
        "many-dash-names"])
def test_redact_takes_linear_time(hostile):
    """redact() also runs on text from the browser.  Before: one regex rescanned the rest of
    the string at every '://', so 64 KB took about 2 s and this 800 KB would take minutes."""
    t0 = time.perf_counter()
    redact(hostile)
    assert time.perf_counter() - t0 < 5.0


@pytest.mark.parametrize("brand", sorted(EXPECTED))
def test_redact_hides_the_password_of_every_brand(brand):
    for user, password in (("admin", "Zq7secretpw"), (TRICKY_USER, TRICKY_PASS)):
        url = build_rtsp_url(brand, IP, 554, user, password)
        masked = redact(url)
        # check what is left, in any encoding, not only the encoding build_rtsp_url uses today
        for text in (masked, unquote(masked)):
            assert "Zq7secretpw" not in text
            assert "ss/w" not in text and "w:rd" not in text and "rd#1" not in text
            assert "ss%2Fw" not in text and "w%3Ard" not in text
        if brand == "xmeye":
            assert "user=***&password=***&channel=1" in masked
        else:
            assert masked.startswith(f"rtsp://***@{IP}:554/")


def test_probe_exception_text_is_redacted(monkeypatch):
    url = build_rtsp_url("xmeye", IP, 554, "admin", "Zq7secretpw")

    def boom(*args, **kwargs):
        raise RuntimeError(f"could not open {args[0]}")

    monkeypatch.setattr(cctv.cv2, "VideoCapture", boom)
    res = probe_camera_connection(url, timeout_s=0.1, precheck=False)     # straight to FFmpeg's open
    assert res["ok"] is False
    assert "Zq7secretpw" not in res["error"]
    assert "password=***" in res["error"]


def _fake_probe(calls):
    def probe(url, timeout_s=3.5, **kwargs):
        calls.append(url)
        # a thumbnail (pixelated while the dashboard blurs faces), and no second check: the scan checked already
        assert kwargs == {"blur": True, "precheck": False}
        return {"ok": True, "latency_ms": 5, "width": 640, "height": 360, "message": "ok",
                "snapshot_jpeg_b64": "AAAA", "snapshot_blurred": True, "complete": True}
    return probe


def test_nvr_scan_of_an_address_that_does_not_answer_opens_no_stream(monkeypatch):
    """One TCP connect for the whole scan: a dead address no longer holds FFmpeg's open for 1.5 s per channel."""
    calls: list[str] = []
    monkeypatch.setattr(cctv, "probe_camera_connection", _fake_probe(calls))
    monkeypatch.setattr(cctv, "_reachable", lambda ep, deadline=None: False)
    res = scan_nvr("hikvision", IP, 554, "admin", "Zq7secretpw", max_channels=4)
    assert calls == []
    assert res["ok"] is False and res["code"] == "unreachable" and res["channels"] == []
    assert "Zq7secretpw" not in str(res)


@pytest.mark.parametrize("brand", ["hikvision", "dahua", "uniview", "xmeye"])
def test_nvr_scan_returns_redacted_urls(monkeypatch, brand):
    calls: list[str] = []
    monkeypatch.setattr(cctv, "probe_camera_connection", _fake_probe(calls))
    res = scan_nvr(brand, IP, 554, "admin", "Zq7secretpw", max_channels=3)
    chans = res["channels"]
    assert res["ok"] is True and (res["ip"], res["port"], res["brand"]) == (IP, 554, brand)
    assert [c["channel"] for c in chans] == [1, 2, 3]
    assert all(c["online"] and c["snapshot_jpeg_b64"] == "AAAA" for c in chans)
    assert len(set(calls)) == 3                         # three distinct streams were read
    assert all("Zq7secretpw" in u for u in calls)       # the probe itself gets the real URL
    for c in chans:
        assert "Zq7secretpw" not in c["url"] and "***" in c["url"]
    assert "Zq7secretpw" not in str(res)


@pytest.mark.parametrize("brand", ["hanwha", "vivotek"])
def test_nvr_scan_of_single_camera_template_fails_before_probing(monkeypatch, brand):
    calls: list[str] = []
    monkeypatch.setattr(cctv, "probe_camera_connection", _fake_probe(calls))
    with pytest.raises(ValueError):
        scan_nvr(brand, IP, 554, "admin", "pw", max_channels=4)
    assert calls == []
    assert len(scan_nvr(brand, IP, 554, "admin", "pw", max_channels=1)["channels"]) == 1

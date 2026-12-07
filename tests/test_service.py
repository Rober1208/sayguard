"""C2 (#49): the Windows service side of `python -m sayguard serve`, and the service files.

serve ends with exit code 3 after a requested restart (docs/INTERFACES.md section 5), with its uvicorn.Server
on app.state.server.  These run the real serve code with the detector and the camera reader stood in (as in
test_cameras.py) and a fake uvicorn module, since CI installs no uvicorn.

The service files (installer/sayguard-service.xml, scripts/service.cmd) are checked against the table in
INTERFACES section 1, "Service (C2)", so the two do not drift apart.  That the service really starts at boot,
stops in time and uninstalls is shown in a clean VM, not here (the PR report says how).
"""
from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sayguard import auth, cameras, pipeline
from sayguard.runtime import current, request_restart
from tests import fake_uvicorn
from tests.test_cameras import FakeDetector, env, write_config  # noqa: F401  (env: fixture)

ROOT = Path(__file__).resolve().parent.parent
XML_PATH = ROOT / "installer" / "sayguard-service.xml"
CMD_PATH = ROOT / "scripts" / "service.cmd"


def _serve(monkeypatch, env, on_run, *extra):
    from sayguard import __main__ as main_mod
    monkeypatch.setattr(pipeline, "make_detector", lambda cfg: FakeDetector())
    mod = fake_uvicorn.make(on_run)
    monkeypatch.setitem(sys.modules, "uvicorn", mod)
    monkeypatch.setattr(sys, "argv", ["sayguard", "serve", "--config", str(write_config(env)), *extra])
    try:
        main_mod.main()
    finally:
        for s in mod.runs:
            cameras.stop_current(s.config.app, wait_s=1)
    return mod


def test_serve_keeps_its_server_on_the_app(env, monkeypatch):
    seen = {}

    def on_run(app, server):
        seen["same"] = app.state.server is server
        seen["has_runtime"] = current(app) is not None

    mod = _serve(monkeypatch, env, on_run)               # no restart asked: serve returns, exit code 0
    assert seen == {"same": True, "has_runtime": True}
    assert mod.runs[0].config.kw["proxy_headers"] is False


def test_a_requested_restart_exits_3_after_the_normal_shutdown(env, monkeypatch):
    seen = {}

    def on_run(app, server):
        seen["returned"] = request_restart(app)
        seen["should_exit"] = server.should_exit

    with pytest.raises(SystemExit) as e:
        _serve(monkeypatch, env, on_run)
    assert e.value.code == 3 and seen == {"returned": True, "should_exit": True}
    # serve released the state folder (serve.lock), so the restarted serve can take it again
    from sayguard.config import local_path, read_base
    state_dir = local_path(read_base({"_path": str(write_config(env))})).parent
    lock = auth.take_serve_lock(state_dir, what="test")
    assert lock is not None
    auth.release_serve_lock(lock)


def test_exit_3_is_only_for_a_requested_restart(env, monkeypatch):
    def on_run(app, server):
        server.should_exit = True                        # a plain stop (Ctrl+C or the service stop)

    _serve(monkeypatch, env, on_run)                     # returns normally, no SystemExit


# ---- the service files against INTERFACES section 1 ----

def _service():
    root = ET.parse(XML_PATH).getroot()
    assert root.tag == "service"
    return root


def _text(root, tag):
    el = root.find(tag)
    assert el is not None, f"<{tag}> is missing in sayguard-service.xml"
    return (el.text or "").strip()


def test_service_xml_runs_serve_the_way_interfaces_says():
    root = _service()
    assert _text(root, "id") == "sayguard"
    assert _text(root, "executable") == r"%BASE%\python\python.exe"
    args = _text(root, "arguments")
    assert args.startswith("-m sayguard serve ")         # the draft left out "serve": argparse requires it
    assert '--config "%BASE%\\configs\\product.yaml"' in args
    assert "--host auto" in args and "--port 8000" in args
    env = {e.get("name"): e.get("value") for e in root.findall("env")}
    assert env["SAYGUARD_WORK"] == r"%ProgramData%\SayGuard"
    assert env["SAYGUARD_CHIP_LOCK"] == r"%ProgramData%\SayGuard\chip.lock"
    assert env["SAYGUARD_SERVICE"] == "1"
    # nothing is written under Program Files, which is read-only while SayGuard runs
    for name, value in env.items():
        if name != "PATH":                              # PATH only reads the installer's ffmpeg.exe
            assert "%BASE%" not in (value or ""), name
    assert env["PATH"] == r"%BASE%\ffmpeg;%PATH%"
    assert _text(root, "logpath") == r"%ProgramData%\SayGuard\logs"


def test_service_xml_start_restart_and_stop_settings():
    root = _service()
    assert _text(root, "startmode") == "Automatic" and _text(root, "delayedAutoStart") == "true"
    assert root.find("depend") is None                   # no dependency on the Hailo USB service (INTERFACES)
    assert root.find("serviceaccount") is None           # WinSW's default account is LocalSystem
    fails = [(e.get("action"), e.get("delay")) for e in root.findall("onfailure")]
    assert fails == [("restart", "5 sec"), ("restart", "5 sec"), ("restart", "30 sec"), ("restart", "60 sec")]
    assert _text(root, "resetfailure") == "1 hour"
    assert _text(root, "stoptimeout") == "90 sec"        # a chip run must finish; killing resets the device
    log = root.find("log")
    assert log is not None and log.get("mode") == "roll-by-size"
    assert int(_text(log, "keepFiles")) >= 2 and int(_text(log, "sizeThreshold")) > 0


def test_service_cmd_registers_only_through_winsw():
    text = CMD_PATH.read_text(encoding="utf-8")
    text.encode("ascii")                                  # cmd reads it in the OEM code page
    low = text.lower()
    assert "sc.exe create" not in low and "sc create" not in low        # python.exe is not a service program
    assert 'set "winsw=%cd%\\sayguard-service.exe"' in low
    assert "sc.exe sidtype %service_name% unrestricted" in low           # the firewall rule needs it
    for word in ("install", "uninstall", "start", "stop", "restart", "status"):
        assert re.search(rf'^if /i "%~1"=="{word}" goto', low, re.M), word
    # start: 1053 (no answer in 30 s, as while Windows scans freshly installed files) is tried again, not an error at once
    assert ':start_slow' in low and 'if "%rc%"=="1053" goto start_slow' in low and 'if "%rc%"=="1056" exit /b 0' in low
    # stop waits for the process to end, and reads the state by number (sc.exe's words are translated)
    assert ':stop_wait' in low and 'findstr /r /c:"state *: 1 "' in low


def test_winsw_is_downloaded_at_build_time_and_not_kept_in_git():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "installer/winsw/" in ignore
    script = (ROOT / "installer" / "fetch_winsw.ps1").read_text(encoding="utf-8")
    assert re.search(r"\$Sha256\s*=\s*'[0-9A-F]{64}'", script)           # pinned: the check cannot be empty
    assert "Get-FileHash" in script and "https://github.com/winsw/winsw/releases/download/v" in script

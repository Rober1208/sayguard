"""C3 (#54): installer/test_service.ps1, the check of SayGuard as a Windows service (LocalSystem, Session 0).

It needs the real service, an administrator and the chip, so what it does is shown in the PR report (run in a Windows 11 VM; the
chip and camera checks come from the captain's run on a PC with the UGen300).  Here: it parses, its plan prints without touching
anything, and the checks the issue asks for are all in it.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "installer" / "test_service.ps1"
TEXT = SCRIPT.read_text(encoding="utf-8")
SHELL = shutil.which("pwsh") or shutil.which("powershell")

needs_shell = pytest.mark.skipif(not SHELL, reason="no PowerShell on this machine")


@needs_shell
def test_dry_run_prints_the_plan_and_changes_nothing():
    p = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-DryRun"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "plan:" in p.stdout and "hailortcli scan" in p.stdout


@needs_shell
def test_it_refuses_to_run_without_administrator_rights_or_an_install(tmp_path):
    p = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-AppDir", str(tmp_path)],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 1 and "FAIL" in p.stdout     # not an administrator, or no service.cmd in the folder


def test_it_has_every_check_the_issue_asks_for():
    for needle in (
        "service.cmd",                      # installs, starts, stops and removes through the product's own script
        "StartName",                        # LocalSystem
        "SessionId",                        # Session 0
        "detector_state",                   # code is ok
        "cameras",                          # at least one online
        "events.db",                        # the events were written to ProgramData
        "hailortcli",                       # the chip is free again after the stop
        "Get-Service",                      # sc query no longer knows it
    ):
        assert needle in TEXT, needle


def _dry_run(app, data):
    p = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-DryRun",
                        "-AppDir", str(app), "-DataDir", str(data)], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout


@needs_shell
@pytest.mark.parametrize("config, folder", [("product.yaml", "state-product"), ("demo.yaml", "state-demo"),
                                            ("demo_warehouse.yaml", "state-demo_warehouse")])
def test_the_events_database_follows_the_configuration_the_service_runs(tmp_path, config, folder):
    # #60: after -Mode demo the events go to state-demo, so a fixed state-product would fail on laptop 2
    app, data = tmp_path / "app", tmp_path / "data"
    (app / "configs").mkdir(parents=True)
    xml = (ROOT / "installer" / "sayguard-service.xml").read_text(encoding="utf-8").replace("product.yaml", config)
    (app / "sayguard-service.xml").write_text(xml, encoding="utf-8")
    (app / "configs" / config).write_text(f'site_name: "x"\nevents_db: "@work/{folder}/events.db"   # comment\n', encoding="utf-8")
    out = _dry_run(app, data)
    assert f"events database: {data / folder / 'events.db'} (from configs\\{config})" in out


@needs_shell
def test_without_the_service_xml_it_falls_back_to_state_product(tmp_path):
    out = _dry_run(tmp_path / "nothing", tmp_path / "data")
    assert f"events database: {tmp_path / 'data' / 'state-product' / 'events.db'} (from default state-product)" in out


def test_the_shipped_configs_all_name_their_events_database():
    for name in ("product.yaml", "demo_helmet.yaml", "demo_warehouse.yaml"):
        text = (ROOT / "configs" / name).read_text(encoding="utf-8")
        assert any(line.startswith("events_db:") for line in text.splitlines()), name


def test_it_removes_only_a_service_it_installed_itself():
    assert "$installedHere" in TEXT and "-Remove" in TEXT


def test_it_prints_no_address_account_or_password():
    assert "192.0.2" not in TEXT and "Credential" not in TEXT and "ConvertTo-SecureString" not in TEXT
    assert "127.0.0.1" in TEXT                     # only the local answer it asks

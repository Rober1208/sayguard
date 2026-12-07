"""C8 (#55): the pre-install check, installer/precheck.ps1 (it runs before Python is installed, so it is PowerShell).

The script is run for real (PowerShell 7 on CI, Windows PowerShell on a dev PC) with the facts of a made-up PC in a JSON file,
so the result does not depend on the machine the tests run on.  What the real PC answers (the CIM and PnP calls) is shown in the
PR report from a Windows 11 VM; the installer page is checked there too.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "installer" / "precheck.ps1"
ISS = (ROOT / "installer" / "sayguard.iss").read_text(encoding="utf-8")
SHELL = shutil.which("pwsh") or shutil.which("powershell")

GOOD = dict(BuildNumber=26100, Is64Bit=True, RamGb=16.0, SystemDrive="C", AppDrive="C", FreeGbSystem=200.0, FreeGbApp=200.0,
            HailoRt=[], Usb=["UGen300 USB AI Accelerator"])


def run(tmp_path, **changes):
    facts = {**GOOD, **changes}
    f = tmp_path / "facts.json"
    f.write_text(json.dumps(facts), encoding="ascii")
    out = tmp_path / "out.txt"
    p = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-FactsFile", str(f), "-Out", str(out)],
                       capture_output=True, text=True, timeout=120)
    lines = out.read_text(encoding="ascii").splitlines()
    by = {k: [ln[2:] for ln in lines if ln.startswith(k + "|")] for k in "FWN"}
    return p.returncode, by


needs_shell = pytest.mark.skipif(not SHELL, reason="no PowerShell on this machine")


@needs_shell
def test_a_good_pc_has_no_fatal_and_no_warning_but_the_usb_reminder(tmp_path):
    code, by = run(tmp_path)
    assert code == 0 and by["F"] == [] and by["W"] == []
    assert len(by["N"]) == 1 and "USB-C" in by["N"][0] and "hub" in by["N"][0]


@needs_shell
def test_windows_10_is_stopped_with_words(tmp_path):
    code, by = run(tmp_path, BuildNumber=19045)
    assert code == 1 and len(by["F"]) == 1
    assert "Windows 11" in by["F"][0] and "Windows 10" in by["F"][0]
    code, by = run(tmp_path, Is64Bit=False)
    assert code == 1 and "32-bit" in by["F"][0]
    code, by = run(tmp_path, BuildNumber=22000)          # the first Windows 11 build passes
    assert code == 0


@needs_shell
def test_too_little_disk_is_stopped_and_says_how_much_is_needed(tmp_path):
    code, by = run(tmp_path, FreeGbSystem=17.9)
    assert code == 1 and "18 GB" in by["F"][0] and "17.9 GB" in by["F"][0] and "14 days" in by["F"][0]
    code, _ = run(tmp_path, FreeGbSystem=18.0)
    assert code == 0
    # the program on another drive: that drive needs room too
    code, by = run(tmp_path, AppDrive="D", FreeGbApp=1.0)
    assert code == 1 and "drive D" in by["F"][0]
    code, _ = run(tmp_path, AppDrive="D", FreeGbApp=50.0)
    assert code == 0


@needs_shell
def test_ram_and_other_hailort_only_warn(tmp_path):
    code, by = run(tmp_path, RamGb=4.0, HailoRt=["4.20.0"])
    assert code == 0 and by["F"] == [] and len(by["W"]) == 2
    assert "4.0 GB" in by["W"][0] and "4.20.0" in by["W"][1] and "5.3.2" in by["W"][1]
    code, by = run(tmp_path, HailoRt=["5.3.2"])            # the version we ship: nothing to say
    assert by["W"] == []


@needs_shell
def test_ugen300_loader_only_ai_accelerator_and_absent(tmp_path):
    _, loader = run(tmp_path, Usb=["UGen300 USB Loader"])
    assert len(loader["W"]) == 1 and "Loader" in loader["W"][0]
    _, ready = run(tmp_path, Usb=["UGen300 USB AI Accelerator"])
    assert ready["W"] == []
    _, both = run(tmp_path, Usb=["UGen300 USB Loader", "UGen300 USB AI Accelerator"])
    assert both["W"] == []
    _, none = run(tmp_path, Usb=[])
    assert len(none["W"]) == 1 and "No UGen300" in none["W"][0]


@needs_shell
def test_the_usb_check_never_says_passed(tmp_path):
    for usb in ([], ["UGen300 USB Loader"], ["UGen300 USB AI Accelerator"]):
        _, by = run(tmp_path, Usb=usb)
        text = " ".join(by["F"] + by["W"] + by["N"]).lower()
        assert "passed" not in text and re.search(r"cannot check", text)


@needs_shell
def test_a_check_that_cannot_run_does_not_stop_the_install(tmp_path):
    f = tmp_path / "bad.json"
    f.write_text("{ not json", encoding="ascii")
    out = tmp_path / "out.txt"
    p = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-FactsFile", str(f), "-Out", str(out)],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0
    assert out.read_text(encoding="ascii").startswith("W|The pre-install check could not run")


def test_the_disk_rule_uses_the_repos_own_retention_and_snapshot_numbers():
    src = SCRIPT.read_text(encoding="ascii")
    days = int(re.search(r"\$RetentionDays = (\d+)", src).group(1))
    cfg = (ROOT / "configs" / "product.yaml").read_text(encoding="utf-8")
    assert int(re.search(r"^retention_days:\s*(\d+)", cfg, re.M).group(1)) == days
    per_day = float(re.search(r"\$AlertGbPerDay = ([\d.]+)", src).group(1))
    events = (ROOT / "sayguard" / "events.py").read_text(encoding="utf-8")
    assert "0.6-0.9 GB" in events and per_day == 0.9                 # the top of the range written there
    assert "$MinBuild = 22000" in src


def test_the_script_is_ascii_and_the_installer_runs_it_first_and_blocks_on_fatal():
    assert all(b < 128 for b in SCRIPT.read_bytes())
    assert r'Source: "{#StageDir}\precheck.ps1"; Flags: dontcopy' in ISS
    assert "precheck.ps1" in (ROOT / "installer" / "build.ps1").read_text(encoding="ascii")
    wizard = ISS.split("procedure InitializeWizard;", 1)[1].split("procedure CurPageChanged", 1)[0]
    # a fatal finding: one box (not when silent), then the setup ends, here and not in NextButtonClick (Inno clicks Next by itself
    # on the hidden welcome page, so a box there came back for ever)
    fatal = wizard.split("RunPrecheck;", 1)[1].split("{ page 1", 1)[0]
    assert "PrecheckFatal <> ''" in fatal and "if not WizardSilent then" in fatal and fatal.count("MsgBox(") == 1
    assert "Abort;" in fatal
    nxt = ISS.split("function NextButtonClick", 1)[1].split("procedure CurPageChanged", 1)[0]
    assert "Precheck" not in nxt
    # a failing check must not stop the install: the exception is swallowed
    assert re.search(r"except\s+\{[^}]*\}\s+PrecheckFatal := ''", ISS)

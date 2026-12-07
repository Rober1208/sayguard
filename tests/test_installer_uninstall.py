"""C9 (#56): what the uninstaller asks and removes (installer/sayguard.iss).

The uninstall itself was run in a clean Windows 11 VM (see the PR report); these checks read the installer script and keep
its promises: the data question defaults to delete, /KEEPDATA keeps it, the driver and HailoRT stay and the box says how to
remove them, and the pieces the install makes are removed again.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ISS = (ROOT / "installer" / "sayguard.iss").read_text(encoding="utf-8")
UNINSTALL = ISS.split("function KeepDataSwitch", 1)[1]


def test_the_data_question_defaults_to_delete_and_keepdata_keeps():
    ask = UNINSTALL.split("function AskDeleteData", 1)[1].split("procedure CurUninstallStepChanged", 1)[0]
    assert "/KEEPDATA" in UNINSTALL and "CompareText(ParamStr(I), '/KEEPDATA')" in UNINSTALL
    assert re.search(r"if KeepDataSwitch then\s+Result := False", ask)             # the switch keeps the data
    assert re.search(r"else if UninstallSilent then\s+Result := True", ask)         # a silent uninstall deletes (the default)
    assert "MB_YESNO or MB_DEFBUTTON1" in ask and "= IDYES" in ask                  # the box: Yes is the default button, and deletes


def test_the_box_says_what_the_data_is_and_how_to_remove_driver_and_hailort():
    ask = UNINSTALL.split("function AskDeleteData", 1)[1].split("procedure CurUninstallStepChanged", 1)[0]
    for word in ("alerts", "people", "sign-in details", "HailoRT", "pnputil /enum-drivers", "pnputil /delete-driver", "UGen300 driver"):
        assert word in ask, word


def test_the_data_folder_is_deleted_after_the_files_and_only_when_asked():
    step = UNINSTALL.split("procedure CurUninstallStepChanged", 1)[1]
    assert "usPostUninstall" in step and "DirExists(Data) and AskDeleteData(Data)" in step
    assert "DelTree(Data, True, True, True)" in step
    assert r"{commonappdata}\SayGuard" in step
    # nothing else of the data folder question is in the usUninstall step: the service and the firewall go first
    first = step.split("usPostUninstall", 1)[0]
    assert "RunService('uninstall'" in first and "RunScript('firewall.ps1', 'remove'" in first


def test_what_the_install_made_is_taken_away_again():
    assert re.search(r"^Type: filesandordirs; Name: \"\{app\}\"", ISS, re.M)           # leftovers such as __pycache__
    assert "uninsdeletevalue" in ISS and "OLLAMA_HOST" in ISS                          # the registry value we set
    assert r"{group}\Uninstall SayGuard" in ISS                                       # a way to start it
    assert "AppId={{5E4B3D3B-A708-41F6-B61E-2B49F7D0D2E1}" in ISS                      # same AppId: a reinstall replaces in place


def test_install_stops_the_old_service_before_replacing_files():
    step = ISS.split("procedure CurStepChanged", 1)[1].split("ssPostInstall", 1)[0]
    assert "ssInstall" in step and "RunService('uninstall'" in step

"""C7 (#51): the driver step of the installer (installer/sayguard.iss) and the script it runs (installer/driver/install_driver.ps1).

What really happens (the VM, Windows' prompt, msiexec) is shown in the PR report. These checks read the two files and keep them
consistent: the return codes of pnputil and msiexec become exit codes of the script, the exit codes become plain words
in the installer and a Retry button, the hashes agree, and the installer carries no MSI.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ISS = (ROOT / "installer" / "sayguard.iss").read_text(encoding="utf-8")
PS1 = (ROOT / "installer" / "driver" / "install_driver.ps1").read_text(encoding="ascii")
BUILD = (ROOT / "installer" / "build.ps1").read_text(encoding="ascii")


def problem_cases() -> dict[int, str]:
    """The `case Code of` table of DriverProblem in the installer: exit code -> the words shown."""
    body = ISS.split("function DriverProblem", 1)[1].split("function NeedDriverInstall", 1)[0]
    cases = {}
    for m in re.finditer(r"^\s{4}([\d, ]+):\s*Result := (.+);\s*$", body, re.M):
        for code in m.group(1).split(","):
            cases[int(code)] = m.group(2)
    return cases


def test_pnputil_and_msiexec_codes_become_script_exit_codes():
    # 0xE0000242 (nobody could answer) and 0xE0000243 (Don't install): exit 3. 259: not an error. msiexec 1603 and the rest: exit 5.
    assert "$TRUST_NOT_ESTABLISHED = 0xE0000242" in PS1 and "$PUBLISHER_NOT_TRUSTED = 0xE0000243" in PS1
    assert re.search(r"-eq \$PUBLISHER_NOT_TRUSTED\) \{ Fail 3\b", PS1)
    assert re.search(r"-eq \$TRUST_NOT_ESTABLISHED\) \{ Fail 3\b", PS1)
    assert "$NO_MORE_ITEMS = 259" in PS1 and "-ne $NO_MORE_ITEMS" in PS1                      # 259 is accepted as success
    assert re.search(r"elseif \(\$msiCode -ne 0\) \{.*?Fail 5 \"msiexec returned \$msiCode", PS1, re.S)   # 1603 is "any other msiexec code"


def test_every_failure_exit_code_of_the_script_has_words_and_the_installer_offers_retry():
    cases = problem_cases()
    used = {int(c) for c in re.findall(r"\bFail\s+(\d+)\b", PS1.split("#>", 1)[1])}
    assert used <= set(cases), f"exit codes with no words in the installer: {sorted(used - set(cases))}"
    assert "Don''t install" in cases[3] and "Always trust" in cases[3]            # the declined prompt: what to press
    assert "1603" in cases[5]                                                      # the msiexec failure the owner may see
    # the Retry button: failures are shown with MB_RETRYCANCEL and Retry runs the script again
    assert "MB_RETRYCANCEL" in ISS and "IDRETRY" in ISS
    assert re.search(r"until not Again", ISS)


def test_the_driver_does_not_stop_sayguards_own_install():
    # Cancel on the failure box: SayGuard is installed, the owner is told in the last page how to retry
    install = ISS.split("procedure InstallDriver", 1)[1].split("procedure CurPageChanged", 1)[0]
    assert "RaiseException" not in install and "not installed" in install


def test_the_hashes_in_the_installer_are_the_ones_in_the_script():
    zip_sha = re.search(r"\$ZipSha256 = '([0-9A-F]{64})'", PS1).group(1)
    msi_sha = re.search(r"\$MsiSha256 = '([0-9A-F]{64})'", PS1).group(1)
    assert f"AsusZipSha256 = '{zip_sha}'" in ISS and f"AsusMsiSha256 = '{msi_sha}'" in ISS


def test_the_installer_has_no_msi_and_opens_the_asus_page():
    assert ".msi" not in BUILD.lower().replace("msiexec", "") or "HailoRT" not in BUILD
    assert not re.search(r"Source:\s*\"[^\"]*\.(msi|zip)\"", ISS)
    assert "install_driver.ps1" in BUILD and 'Source: "{#StageDir}\\install_driver.ps1"; Flags: dontcopy' in ISS
    assert "https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download" in ISS
    docs = (ROOT / "docs" / "UGEN300.md").read_text(encoding="utf-8")
    assert "https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download" in docs


def test_the_hash_warning_comes_once_before_the_install_and_the_script_goes_on_only_when_told():
    page = ISS.split("function NextButtonClick", 1)[1].split("procedure InstallDriver", 1)[0]
    assert "GetSHA256OfFile" in page and "MB_YESNO" in page and "AcceptOtherPackage := Result" in page
    assert "-AcceptDifferentPackage" in ISS
    # in the script a different hash is fatal unless the switch is given, and is then written to the log
    assert len(re.findall(r"if \(-not \$AcceptDifferentPackage\) \{ Fail 2", PS1)) == 2
    assert PS1.count("The owner chose to go on.") == 2
    # the signature checks stay
    assert "Fail 2 \"The MSI has the right SHA-256, but Windows says its signature" in PS1


def test_the_trust_page_says_what_to_tick_before_windows_asks():
    page = ISS.split("{ page 2: what Windows will ask }", 1)[1].split("DriverPagesMade := True", 1)[0]
    assert "Always trust software from Hailo Technologies LTD" in page and "press Install" in page
    # the page comes after the file page and before the install; neither shows when the driver is already there
    assert "CreateCustomPage(DriverPage.ID" in page
    skip = ISS.split("function ShouldSkipPage", 1)[1].split("function NextButtonClick", 1)[0]
    assert "not NeedDriverInstall" in skip


def test_installed_check_runs_first_and_changes_nothing():
    assert "-CheckOnly" in ISS
    check = PS1.split("if ($CheckOnly) {", 1)[1].split("}", 1)[0]
    assert "exit 0" in check
    # -CheckOnly has no -Path and skips the file checks; nothing that changes the machine comes before its exit
    before = PS1.split("if ($CheckOnly) {", 1)[0]
    flow = before.split("# ---------------------------------------------------------------- 0.", 1)[1]
    guarded = flow.split("if (-not $CheckOnly) {", 1)                       # the file checks run only without -CheckOnly
    assert len(guarded) == 2 and "} elseif ($Path)" in guarded[1]
    flow = guarded[0] + guarded[1].split("} elseif ($Path)", 1)[1]
    assert not re.search(r"Invoke-Pnputil @\(|Invoke-Msiexec @\(|Remove-UsbDriverPackages '|Expand-Archive|Save-KeptMsi", flow)
    assert "exit 9" in PS1


def test_the_firmware_hint_and_the_log_folder():
    assert "Hailo USB FW Update" in ISS
    assert "{commonappdata}\\SayGuard\\logs\\driver" in ISS            # the log goes to ProgramData


def test_hailo_ollama_is_kept_off_every_network_and_off_port_8000():
    reg = re.search(r"^Root: HKLM;.*OLLAMA_HOST.*$", ISS, re.M).group(0)
    assert 'ValueData: "127.0.0.1:11434"' in reg and "uninsdeletevalue" in reg and "Check: NoOllamaHost" in reg
    assert "ChangesEnvironment=yes" in ISS
    assert ":8000" not in reg
    # nothing in the installer starts hailo-ollama
    code = ISS.split("[Code]", 1)[1]
    assert "hailo-ollama" not in code


def test_the_wheel_script_takes_only_the_hailort_wheel_not_the_numpy_wheels_next_to_it():
    # HailoRT's python folder holds hailort-*, and numpy-*, wheels for each Python version; a pattern like *cp312*
    # sorted last picks numpy and the hailort package never reaches the bundled Python (found in the C7 VM run)
    wheel = (ROOT / "installer" / "install_hailort_wheel.ps1").read_text(encoding="ascii")
    flt = re.search(r"-Filter '([^']+)'", wheel).group(1)
    names = ["hailort-5.3.2-cp310-cp310-win_amd64.whl", "hailort-5.3.2-cp312-cp312-win_amd64.whl",
             "numpy-2.4.4-cp312-cp312-win_amd64.whl", "numpy-2.2.6-cp310-cp310-win_amd64.whl"]
    import fnmatch
    assert [n for n in names if fnmatch.fnmatch(n, flt)] == ["hailort-5.3.2-cp312-cp312-win_amd64.whl"]

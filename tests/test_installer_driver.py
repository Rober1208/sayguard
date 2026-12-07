"""Checks on installer/driver/install_driver.ps1 (C1, issue #48).

The script only does its work on Windows as an administrator at the desktop, so CI cannot run it; it was tested
in a clean Windows 11 VM (docs/INSTALL.md). These tests check that it parses (when PowerShell is available) and
keep it and the docs from drifting apart. Some run the script's own functions in PowerShell, with fakes where they
would touch the machine (Prop, Test-SameVersion, Restore-UsbDriver, Fail, Test-AdminOnly, Test-KeepDirTrusted);
the main flow itself is only tested in the VM.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "installer" / "driver" / "install_driver.ps1"
DOCS = [ROOT / "docs" / "INSTALL.md", ROOT / "docs" / "INSTALL.zh-TW.md"]


def script_text():
    return SCRIPT.read_text(encoding="utf-8")


def constant(name):
    m = re.search(rf"^\${name}\s*=\s*'([^']*)'", script_text(), re.M)
    assert m, f"${name} not found in {SCRIPT.name}"
    return m.group(1)


def documented_codes():
    help_block = script_text().split("#>", 1)[0]
    return {int(c) for c in re.findall(r"^\s{4}(\d+)\s{2,}", help_block, re.M)}


def test_script_is_ascii():
    # Windows PowerShell 5.1 reads a UTF-8 file without a BOM in the ANSI code page (950 on zh-TW Windows),
    # so any non-ASCII character would come out garbled or break the parse.
    data = SCRIPT.read_bytes()
    bad = [i for i, b in enumerate(data) if b > 0x7F]
    assert not bad, f"non-ASCII bytes at offsets {bad[:5]}"


def test_script_parses():
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        pytest.skip("no PowerShell on this machine")
    command = (
        "$t=$null; $e=$null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile($env:SG_SCRIPT, [ref]$t, [ref]$e); "
        "$e | ForEach-Object { 'line ' + $_.Extent.StartLineNumber + ': ' + $_.Message }; exit $e.Count"
    )
    env = {**os.environ, "SG_SCRIPT": str(SCRIPT)}
    r = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"parse errors:\n{r.stdout}{r.stderr}"


def test_hashes_match_the_docs():
    zip_sha, msi_sha = constant("ZipSha256"), constant("MsiSha256")
    zip_name, msi_name = constant("ZipName"), constant("MsiName")
    for sha in (zip_sha, msi_sha):
        assert re.fullmatch(r"[0-9A-F]{64}", sha), sha
    for doc in DOCS:
        text = doc.read_text(encoding="utf-8")
        for name, sha in ((zip_name, zip_sha), (msi_name, msi_sha)):
            row = next((line for line in text.splitlines() if line.startswith("|") and name in line), None)
            assert row, f"{doc.name}: no table row for {name}"
            assert sha in row, f"{doc.name}: the row for {name} does not have {sha}"


def test_every_exit_code_is_documented():
    body = script_text().split("#>", 1)[1]
    used = {int(c) for c in re.findall(r"\b(?:Fail|exit)\s+(\d+)", body)}
    assert used, "no exit codes found"
    assert used <= documented_codes(), f"exit codes used but not documented: {sorted(used - documented_codes())}"


def exit_code_table(doc):
    lines = doc.read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"^\|\s*(Exit code|結束碼)\s*\|", line)), None)
    assert start is not None, f"{doc.name}: no exit code table"
    codes = set()
    for line in lines[start + 2:]:
        m = re.match(r"^\|\s*(\d+)\s*\|", line)
        if not m:
            break
        codes.add(int(m.group(1)))
    return codes


def test_docs_list_the_same_exit_codes():
    for doc in DOCS:
        assert exit_code_table(doc) == documented_codes(), f"{doc.name}: exit code table differs from the script"


def main_flow():
    # The part of the script that runs, after the function definitions.
    body = script_text().split("#>", 1)[1]
    start = body.index("# ---------------------------------------------------------------- 0.")
    return body[start:]


def step(n):
    flow = main_flow()
    start = flow.index(f"# ---------------------------------------------------------------- {n}.")
    end = flow.find("# ----------------------------------------------------------------", start + 10)
    return flow[start:end if end > 0 else None]


def test_trust_is_checked_again_after_the_prompt():
    # Install pressed with "Always trust" unticked returns 0 but trusts nothing; the MSI would then ask again.
    # After pnputil /add-driver there must be a "not trusted -> exit 3" branch. On a machine without a USB driver
    # before the run the package is taken out again; on one that had one, it stays.
    s3 = step(3)
    add = s3.index("'/add-driver'")
    start = s3.index("if (-not (Test-HailoTrusted $catSigner))", add)
    branch = s3[start:s3.index("Hailo is trusted and the driver package was added", start)]
    assert "Remove-UsbDriverPackages" in branch and len(re.findall(r"\bFail 3\b", branch)) == 2, branch
    keep = re.search(r"if \(\$hadUsb\) \{(.*?)\n\s*\}", branch, re.S)
    assert keep and "Fail 3" in keep.group(1) and "Remove-UsbDriverPackages" not in keep.group(1), branch
    assert branch.index("if ($hadUsb)") < branch.index("Remove-UsbDriverPackages"), branch
    # and packages already in the store are removed first (after deciding to ask), so that Windows really asks
    before = s3[s3.index("if (Test-HailoTrusted $catSigner)"):add]
    assert "Remove-UsbDriverPackages" in before, "no removal before add-driver"


def test_msi_is_checked_again_before_every_msiexec_call():
    # Each msiexec call reads a copy that could have been changed since it was checked; its hash is checked
    # right before the call.
    flow = main_flow()
    calls = [m.start() for m in re.finditer(r"Invoke-Msiexec @\(", flow)]
    assert len(calls) == 2, calls
    prev = 0
    for c in calls:
        assert "Assert-SameMsi $" in flow[prev:c], f"no hash check before msiexec at {c}"
        prev = c


def test_msi_is_kept_only_after_the_trust_step():
    # A declined prompt must leave nothing in %ProgramData%: the copy is kept only after Hailo is trusted.
    flow = main_flow()
    assert flow.index("'/add-driver'") < flow.index("Save-KeptMsi $staged") < flow.index("Invoke-Msiexec @('/i'")


def test_kept_folder_follows_the_data_folder_rules():
    # docs/INTERFACES.md: %ProgramData%\SayGuard is SAYGUARD_WORK (admins only, deleted on uninstall), so the MSI is
    # kept elsewhere, and a folder someone else made is renamed aside; a new one is created with a call that fails
    # if it exists, locked, then checked to be empty.
    keep = re.search(r"^\$KeepDir = Join-Path \$env:ProgramData '([^']+)'", script_text(), re.M)
    assert keep and not keep.group(1).lower().startswith("sayguard\\"), keep and keep.group(0)
    fn = re.search(r"(?ms)^function Initialize-KeepDir.*?^\}", script_text()).group(0)
    create = fn.index("New-Item -ItemType Directory -Path $KeepDir")
    assert "-Force" not in fn[create:fn.index("\n", create)].split("#")[0],"the create must fail if the folder exists"
    assert fn.index("Move-Aside $KeepDir 'was not made by this script'") < create < fn.index("Set-Acl") < fn.index("Get-ChildItem -LiteralPath $KeepDir -Force).Count")
    assert "ReparsePoint" in re.search(r"(?ms)^function Test-AdminOnly.*?^\}", script_text()).group(0)


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows folder permissions and %ProgramData%")
def test_admin_only_check_in_powershell():
    # Runs the script's own Test-AdminOnly: a folder this user made and %ProgramData% itself (any user may add
    # folders) must both count as "not admin-only".
    fn = re.search(r"(?ms)^function Test-AdminOnly.*?^\}", script_text()).group(0)
    script = ("Set-StrictMode -Version 2; $ErrorActionPreference = 'Stop'\n" + fn + "\n"
              "$d = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ('sg-test-' + [guid]::NewGuid()))\n"
              "try { if (Test-AdminOnly $d) { 'FAIL own' } } finally { Remove-Item -LiteralPath $d.FullName -Recurse -Force }\n"
              "if (Test-AdminOnly (Get-Item -LiteralPath $env:ProgramData -Force)) { 'FAIL programdata' }\n")
    r = run_powershell(script)
    assert r.returncode == 0 and "FAIL" not in r.stdout, f"{r.stdout}{r.stderr}"


def test_install_check_compares_versions_like_the_first_check():
    s6 = step(6)
    assert re.search(r"\$ok = @\(\$installs \| Where-Object \{ Test-SameVersion", s6), "step 6 compares HailoRT versions as text"


def run_powershell(script):
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        pytest.skip("no PowerShell on this machine")
    return subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=120)


def test_helper_functions_in_powershell():
    # Runs the script's own Test-SameVersion and Prop (not copies) under StrictMode, and checks that the pnputil
    # constants equal the signed values $LASTEXITCODE holds.
    funcs = re.findall(r"(?ms)^function (?:Prop|Test-SameVersion)[\s(].*?^\}", script_text())
    assert len(funcs) == 2
    checks = [
        "Test-SameVersion '5.3.2' '5.3.2.0'",
        "-not (Test-SameVersion '5.3.2' '5.3.1')",
        "-not (Test-SameVersion '5.3.2.0' '5.3.2.1')",
        "-not (Test-SameVersion $null '5.3.2')",
        "$null -eq (Prop ([pscustomobject]@{ A = 1 }) 'B')",
        "(Prop ([pscustomobject]@{ A = 1 }) 'A') -eq 1",
        "$TRUST_NOT_ESTABLISHED -eq [int]-536870334",
        "$PUBLISHER_NOT_TRUSTED -eq [int]-536870333",
    ]
    consts = re.findall(r"^\$(?:TRUST_NOT_ESTABLISHED|PUBLISHER_NOT_TRUSTED) = 0x[0-9A-F]+", script_text(), re.M)
    assert len(consts) == 2
    script = "Set-StrictMode -Version 2; $ErrorActionPreference = 'Stop'\n" + "\n".join(funcs + consts) + "\n"
    script += "\n".join(f"if (-not ({c})) {{ 'FAIL {i}' }}" for i, c in enumerate(checks))
    r = run_powershell(script)
    failed = [checks[int(n)] for n in re.findall(r"FAIL (\d+)", r.stdout)]
    assert r.returncode == 0 and not failed, f"failed: {failed}\n{r.stdout}{r.stderr}"


def test_restore_puts_back_only_a_driver_that_was_there_before():
    # Runs the script's own Restore-UsbDriver with pnputil and the driver store replaced by fakes.
    fn = re.search(r"(?ms)^function Restore-UsbDriver.*?^\}", script_text())
    assert fn
    fakes = (
        "$NO_MORE_ITEMS = 259; $REBOOT_REQUIRED = 3010; $script:calls = @(); $script:store = @()\n"
        "function Say($t) { }\nfunction Hex($n) { '' }\n"
        "function Get-UsbDriverPackages { @($script:store) }\n"
        "function Invoke-Pnputil([string[]]$a) { $script:calls += ($a -join ' '); 0 }\n"
    )
    cases = [
        # had a driver before, none now -> added back
        ("$script:hadUsb = $true; $script:store = @()", "$script:calls.Count -eq 1 -and $script:calls[0] -eq '/add-driver C:\\x.inf /install'"),
        # clean machine: the package this run added is not put back
        ("$script:hadUsb = $false; $script:store = @()", "$script:calls.Count -eq 0"),
        # had one and it is still there -> nothing to do
        ("$script:hadUsb = $true; $script:store = @('oem5.inf')", "$script:calls.Count -eq 0"),
    ]
    script = "Set-StrictMode -Version 2; $ErrorActionPreference = 'Stop'\n" + fakes + fn.group(0) + "\n"
    for i, (setup, check) in enumerate(cases):
        script += f"$script:calls = @(); {setup}; Restore-UsbDriver 'C:\\x.inf'; if (-not ({check})) {{ 'FAIL {i}' }}\n"
    r = run_powershell(script)
    failed = re.findall(r"FAIL (\d+)", r.stdout)
    assert r.returncode == 0 and not failed, f"failed cases {failed}\n{r.stdout}{r.stderr}"


def test_only_one_run_at_a_time():
    flow = main_flow()
    lock = flow.index("'Global\\SayGuardDriverInstall'")
    assert lock < flow.index("Get-ChildItem -LiteralPath $env:TEMP"), "old work folders are removed before taking the lock"


def test_list_results_are_wrapped_in_arrays():
    # A PowerShell function that returns an empty array returns $null, and $null.Count throws under StrictMode
    # (seen in the VM on a clean machine: exit 7). Every assignment from these functions must use @(...).
    body = script_text().split("#>", 1)[1]
    for fn in ("Get-HailoRtInstalls", "Get-UsbDriverPackages"):
        for m in re.finditer(rf"^\s*\$\w+\s*=\s*(.*\b{fn}\b.*)$", body, re.M):
            assert m.group(1).startswith(f"@({fn})"), m.group(0)


def test_pnputil_codes():
    # winerror.h: ERROR_AUTHENTICODE_TRUST_NOT_ESTABLISHED / ERROR_AUTHENTICODE_PUBLISHER_NOT_TRUSTED
    text = script_text()
    assert re.search(r"^\$TRUST_NOT_ESTABLISHED = 0xE0000242\b", text, re.M)
    assert re.search(r"^\$PUBLISHER_NOT_TRUSTED = 0xE0000243\b", text, re.M)


def test_msi_install_arguments():
    # Without ADDLOCAL=ALL the USB driver, the PCIe driver and hailo-ollama are not installed (docs/UGEN300.md).
    body = script_text().split("#>", 1)[1]
    call = re.search(r"Invoke-Msiexec @\('/i',[^\n]*\)", body)
    assert call, "no msiexec /i call"
    for arg in ("'/qn'", "'/norestart'", "'ADDLOCAL=ALL'", "'/l*v'"):
        assert arg in call.group(0), f"msiexec /i is missing {arg}"
    # the separate driver package is removed before the MSI runs
    assert body.rindex("Remove-UsbDriverPackages 'the MSI adds it again'") < call.start()


def test_never_trusts_hailo_by_itself():
    # The owner decides in Windows' own prompt. The script may read the TrustedPublisher store but must not add to it.
    text = script_text()
    for pattern in (r"Import-Certificate", r"certutil", r"-addstore", r"\.Add\(", r"X509Store"):
        assert not re.search(pattern, text, re.I), f"{SCRIPT.name} must not add certificates ({pattern})"


def script_function(name):
    m = re.search(rf"(?ms)^function {re.escape(name)}\b.*?^\}}", script_text())
    assert m, name
    return m.group(0)


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows folder permissions")
def test_kept_folder_checks_with_fake_permissions():
    # Runs the script's own Test-AdminOnly and Test-KeepDirTrusted with Get-Acl, Get-Item and Get-ChildItem
    # replaced, so that "trusted" cases can be tested without administrator rights.
    fns = "\n".join(script_function(n) for n in ("Get-AdminOnlyAcl", "Test-AdminOnly", "Test-KeepDirTrusted"))
    ps = r"""
Set-StrictMode -Version 2; $ErrorActionPreference = 'Stop'
$KeepDir = 'C:\fake\keep'
$script:acl = $null; $script:children = @(); $script:throwOn = ''
function Get-Acl($LiteralPath) { if ($script:throwOn -eq 'acl') { throw 'denied' }; $script:acl }
function Get-Item($LiteralPath, [switch]$Force) { [pscustomobject]@{ FullName = $LiteralPath; Attributes = [IO.FileAttributes]::Directory } }
function Get-ChildItem($LiteralPath, [switch]$Force, [switch]$Recurse) { if ($script:throwOn -eq 'list') { throw 'denied' }; $script:children }
""" + fns + r"""
$item = [pscustomobject]@{ FullName = 'C:\fake\keep'; Attributes = [IO.FileAttributes]::Directory }
$link = [pscustomobject]@{ FullName = 'C:\fake\keep\x'; Attributes = [IO.FileAttributes]'Directory, ReparsePoint' }
$everyone = New-Object Security.Principal.SecurityIdentifier('S-1-1-0')
$script:acl = Get-AdminOnlyAcl
if (-not (Test-AdminOnly $item)) { 'FAIL the folder this script makes is not accepted' }
if (Test-AdminOnly $link) { 'FAIL a link is accepted' }
if (-not (Test-KeepDirTrusted)) { 'FAIL a trusted folder is not kept' }
$script:children = @($link)
if (Test-KeepDirTrusted) { 'FAIL a link inside is accepted' }
$script:children = @()
$script:throwOn = 'list'; if (Test-KeepDirTrusted) { 'FAIL unreadable content is accepted' }
$script:throwOn = 'acl'; if (Test-KeepDirTrusted) { 'FAIL unreadable permissions are accepted' }
$script:throwOn = ''
foreach ($generic in 'GA', 'GW') {
    # GENERIC_ALL / GENERIC_WRITE for Everyone; .NET will not build such a rule, but an SDDL string can hold one.
    $g = New-Object Security.AccessControl.DirectorySecurity
    $g.SetSecurityDescriptorSddlForm("O:BAG:SYD:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;;$generic;;;WD)")
    $script:acl = $g; if (Test-AdminOnly $item) { "FAIL $generic for Everyone is accepted" }
}
$w = Get-AdminOnlyAcl
$w.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($everyone, 'Write', 'Allow')))
$script:acl = $w; if (Test-AdminOnly $item) { 'FAIL Write for Everyone is accepted' }
$o = Get-AdminOnlyAcl
$o.SetOwner($everyone)
$script:acl = $o; if (Test-AdminOnly $item) { 'FAIL another owner is accepted' }
'DONE'
"""
    r = run_powershell(ps)
    assert r.returncode == 0 and "DONE" in r.stdout and "FAIL" not in r.stdout, f"{r.stdout}{r.stderr}"


@pytest.mark.parametrize("pending, restored", [("'C:\\x.inf'", 1), ("$null", 0)])
def test_failure_after_the_driver_removal_adds_it_back(pending, restored):
    # Runs the script's own Fail: once step 5 has removed the driver ($restoreInf set), any failure adds it back once.
    ps = ("Set-StrictMode -Version 2; $ErrorActionPreference = 'Stop'\n"
          "$LogDir = 'x'; $script:rebootNeeded = $false\n"
          "function Stop-Log { }\nfunction Restore-UsbDriver($i) { Write-Host \"RESTORE $i\" }\n"
          f"$script:restoreInf = {pending}\n" + script_function("Fail") + "\nFail 2 'test'\n")
    r = run_powershell(ps)
    assert r.returncode == 2 and r.stdout.count("RESTORE C:\\x.inf") == restored, f"{r.returncode}\n{r.stdout}{r.stderr}"


def test_ctrl_c_after_the_driver_removal_adds_it_back():
    # Ctrl+C skips Fail and goes straight to finally, which must also add back a driver step 5 removed.
    final = main_flow().rsplit("} finally {", 1)[1]
    assert final.index("if ($restoreInf)") < final.index("Restore-UsbDriver $i") < final.index("Stop-Log")


def test_old_work_folders_are_removed_carefully():
    # Only after -Path is resolved, never the folder holding -Path, and never through a link: both the cleanup of
    # old folders and Stop-Log go through Remove-WorkFolder, the only recursive delete in the script.
    flow = main_flow()
    start = flow.index("Get-ChildItem -LiteralPath $env:TEMP")
    clean = flow[start:flow.index("Remove-WorkFolder", start)]
    assert flow.index("$Path = (Resolve-Path") < start
    assert "$Path.StartsWith(" in clean, clean
    assert "Remove-WorkFolder $script:work" in script_function("Stop-Log")
    code = "\n".join(line.split("#")[0] for line in script_text().splitlines())
    assert code.count("-Recurse -Force -ErrorAction SilentlyContinue") == 1
    assert "Test-NoLinks $dir" in script_function("Remove-WorkFolder")


@pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows junction")
def test_work_folder_with_a_link_is_not_deleted(tmp_path):
    # Runs the script's own Remove-WorkFolder on real folders: a folder holding a junction is left alone (and the
    # junction's target keeps its file); a plain folder is deleted.
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep.txt").write_text("x")
    linked = tmp_path / "linked"
    (linked / "unpacked").mkdir(parents=True)
    plain = tmp_path / "plain"
    (plain / "zip").mkdir(parents=True)
    (plain / "zip" / "a.txt").write_text("x")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(linked / "unpacked" / "j"), str(target)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    fns = "\n".join(script_function(n) for n in ("Test-NoLinks", "Remove-WorkFolder"))
    ps = "Set-StrictMode -Version 2; $ErrorActionPreference = 'Stop'\n" + fns + "\n"
    ps += f"Remove-WorkFolder '{linked}'\nRemove-WorkFolder '{plain}'\n"
    r = run_powershell(ps)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (target / "keep.txt").exists()
    assert linked.exists() and "Left " in r.stdout
    assert not plain.exists()


def test_success_clears_the_restore():
    # After step 6 passed, finally must not try to add the driver back.
    flow = main_flow()
    check = flow[flow.index("# ---------------------------------------------------------------- 6. check"):]
    assert check.index("$restoreInf = $null") < check.index("Stop-Log") < check.index("exit 0")


def test_reboot_initiated_stops_before_the_checks():
    flow = main_flow()
    branch = flow[flow.index("if ($msiCode -eq $REBOOT_INITIATED) {"):]
    assert branch.index("exit 3010") < branch.index("# ---------------------------------------------------------------- 6. check")


def test_driver_is_removed_only_after_the_last_hash_check():
    # A changed MSI must stop the run before the driver is removed, and the removal must arm the restore.
    flow = main_flow()
    order = [flow.index("Assert-SameMsi $Msi"), flow.index("$restoreInf = $inf.FullName"),
             flow.index("Remove-UsbDriverPackages 'the MSI adds it again'"), flow.index("Invoke-Msiexec @('/i'")]
    assert order == sorted(order), order

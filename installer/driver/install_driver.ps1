<#
.SYNOPSIS
  Prototype: install the UGen300 driver and HailoRT 5.3.2 from ASUS's official package (C1, issue #48).

.DESCRIPTION
  Run from a 64-bit administrator PowerShell at the desktop, by the person who will answer Windows' prompt.
  It does what docs/INSTALL.md describes:

    1. Checks the ASUS zip or the MSI against the SHA-256 we recorded, and that the MSI is signed by Hailo.
    2. Stops early if this HailoRT version and its USB driver are already installed (unless -Force),
       and refuses to touch a different HailoRT version (upgrades are not tested yet).
    3. Unpacks a copy of the MSI in this run's own temporary folder. If Windows does not trust Hailo as a
       driver publisher yet, adds the USB driver with pnputil, which shows Windows' "Would you like to install
       this device software?" prompt. The person leaves "Always trust software from Hailo Technologies LTD"
       ticked and presses Install. The script then checks that Windows really trusts Hailo now; otherwise
       the MSI would ask again.
    4. Keeps a copy of the MSI in %ProgramData%\SayGuard-HailoRT, so that Windows Installer finds it for a
       later repair. The folder is outside SayGuard's data folder. It is handled like the data folder
       (docs/INTERFACES.md), except that Users may read it: a folder someone else made is renamed aside, a new
       one is created, locked so that only Administrators and SYSTEM can change it, and checked to be empty.
    5. Removes the USB driver package again (the MSI adds it itself; failures were recorded on a machine
       with the board attached when it was already there), then runs the MSI silently with every
       component (ADDLOCAL=ALL). On a machine where HailoRT is already installed this is a maintenance
       install; ADDLOCAL=ALL makes the MSI run its USB driver step again. If anything fails after this
       removal and the machine had a USB driver before, the 5.3.2 USB driver package is added back.
    6. Checks the result.
  The MSI's SHA-256 is checked again before each msiexec call (in step 5, before the driver is removed).

  The driver and the MSI are not ours to redistribute: the owner downloads them from ASUS.
  This script never imports Hailo's certificate by itself. Trusting a publisher is the owner's decision,
  made in Windows' own prompt.

.PARAMETER Path
  The ASUS zip (UGen300_USB_5.3.2_driver_Windows_amd64.zip) or the MSI inside it.

.PARAMETER Force
  Install even if HailoRT 5.3.2 and the USB driver are already there.

.PARAMETER CheckOnly
  Only look: exit 0 when HailoRT 5.3.2 and its USB driver are installed, 9 when an install is needed, 8 when
  another HailoRT version is installed. Changes nothing and needs no -Path (the SayGuard installer asks first).

.PARAMETER AcceptDifferentPackage
  The owner was warned that the file is not the package we checked (its SHA-256 differs) and went on. The
  differences are written to the log and the run goes on; the signature checks stay, and the MSI is still checked
  against the SHA-256 it has now before every msiexec call. HailoRT's version is still checked afterwards (exit 6).

.PARAMETER LogDir
  Where the msiexec log and this script's transcript go. Default: %TEMP%\sayguard-driver.

.NOTES
  Exit codes:
    0     installed, or already installed
    1     wrong usage: not an administrator, 32-bit PowerShell, run as SYSTEM or in session 0 (a service), file missing
    2     the file is not the one we checked (SHA-256 or signature), or the kept MSI changed
    3     Windows does not trust Hailo: the prompt was declined, Windows reported that nobody could answer it, or "Always trust" was unticked
    4     pnputil failed for another reason
    5     msiexec failed (its own code is printed and the log is in LogDir), or another installation or another run of this script is running
    6     msiexec reported success but HailoRT or the driver is missing afterwards
    7     unexpected error (the message and the log folder are printed); also when %ProgramData%\SayGuard-HailoRT
          cannot be renamed aside or created, or files appear in it while it is created, or the MSI has no USB driver
    8     a different HailoRT version is installed; this prototype does not upgrade it
    9     -CheckOnly: HailoRT 5.3.2 or its USB driver is not installed, so an install is needed
    3010  installed; Windows asks for a restart
  The pnputil prompt has no timeout: the script waits until the person answers it. Over SSH or on a desktop
  nobody is looking at, it is not tested whether the script exits 1, exits 3 or waits.
  powershell.exe itself also exits 1 when it cannot run the script (execution policy; a missing -Path only with
  -NonInteractive, otherwise PowerShell asks for it and waits).
  Tested only in a clean Windows 11 VM without the UGen300 plugged in (see docs/INSTALL.md).
#>
[CmdletBinding()]
param(
    [string]$Path,
    [switch]$Force,
    [switch]$CheckOnly,
    [switch]$AcceptDifferentPackage,
    [string]$LogDir = (Join-Path $env:TEMP 'sayguard-driver')
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

# What we checked on 2026-11-16 (docs/INSTALL.md). A different package is refused, not guessed at.
$HailoRtVersion = '5.3.2'
$ZipName = 'UGen300_USB_5.3.2_driver_Windows_amd64.zip'
$ZipSha256 = '19A7DF7F74307F97D07DABA54F71D1C84AFC7C0B4DE5AB77B1357F666C80A64B'
$MsiName = 'HailoRT_5.3.2_windows_installer.msi'
$MsiSha256 = '88D503616C70497E0B72F58483D7199F84F82E661B721F7979C74024E1D9D43F'
$Publisher = 'Hailo Technologies LTD'   # the signer's CN, compared exactly
$UsbInf = 'hailokm_usb.inf'
$UsbCat = 'hailokm_usb.cat'
$UsbDriverVersion = '5.3.2.0'
$HailoThumbprint = '4F30BED6FEBB3B569D21C11A67F4C02328BB2DDC'   # signer of hailokm_usb.cat in this MSI
# Windows Installer's source for later repairs. Not inside %ProgramData%\SayGuard (SAYGUARD_WORK), which has its own
# rules and which uninstalling SayGuard deletes (docs/INTERFACES.md).
$KeepDir = Join-Path $env:ProgramData 'SayGuard-HailoRT'

# pnputil and msiexec codes (winerror.h)
$TRUST_NOT_ESTABLISHED = 0xE0000242   # nobody could answer the prompt (seen as SYSTEM, with no desktop)
$PUBLISHER_NOT_TRUSTED = 0xE0000243   # the prompt was answered "Don't install"
$NO_MORE_ITEMS = 259                  # add-driver: package added but no device updated; accepted as success
$REBOOT_REQUIRED = 3010
$REBOOT_INITIATED = 1641
$INSTALL_ALREADY_RUNNING = 1618

$work = $null
$runLock = $null
$restoreInf = $null   # set once step 5 removes the driver: every failure after that adds it back (Restore-UsbDriver)
$transcript = $false
$rebootNeeded = $false

function Say([string]$text) { Write-Host $text }
function Test-NoLinks([string]$dir) {
    # A link (or a folder holding one) is never deleted recursively: Windows PowerShell 5.1 would follow it and
    # delete its target. Anything that cannot be listed counts as a link.
    try {
        $item = Get-Item -LiteralPath $dir -Force -ErrorAction Stop
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
        $links = @(Get-ChildItem -LiteralPath $dir -Recurse -Force -ErrorAction Stop |
                   Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
        return $links.Count -eq 0
    } catch { return $false }
}
function Remove-WorkFolder([string]$dir) {
    if (-not (Test-Path -LiteralPath $dir)) { return }
    if (Test-NoLinks $dir) { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue }
    else { Write-Host "Left $dir in place: it holds a link or something that cannot be read." }
}
function Stop-Log {
    if ($script:transcript) { try { Stop-Transcript | Out-Null } catch { } ; $script:transcript = $false }
    if ($script:runLock) { try { $script:runLock.ReleaseMutex() } catch { } ; $script:runLock.Dispose(); $script:runLock = $null }
    if ($script:work) { Remove-WorkFolder $script:work; $script:work = $null }
}
function Fail([int]$code, [string]$text) {
    Write-Host ''
    Write-Host "FAILED: $text"
    if ($script:restoreInf) {
        $i = $script:restoreInf; $script:restoreInf = $null   # once only, also if restoring fails
        try { Restore-UsbDriver $i } catch { Write-Host "  Adding the USB driver back failed: $($_.Exception.Message)" }
    }
    if ($script:rebootNeeded) { Write-Host 'Windows also asks for a restart because of an earlier step.' }
    Write-Host "Log folder: $LogDir"
    Stop-Log
    exit $code
}
function Hex([long]$n) { '0x{0:X8}' -f ($n -band 0xFFFFFFFFL) }   # 0xFFFFFFFF alone is -1 in PowerShell

# Anything not handled below ends here instead of looking like "wrong usage".
trap {
    $where = if ($_.InvocationInfo) { " (line $($_.InvocationInfo.ScriptLineNumber))" } else { '' }
    Fail 7 "Unexpected error$where`: $($_.Exception.Message)"
}

function Prop($object, [string]$name) {
    # Uninstall entries only have the values the product wrote; StrictMode throws on a missing one.
    if ($null -eq $object) { return $null }
    $p = $object.PSObject.Properties[$name]
    if ($p) { return $p.Value } else { return $null }
}

function Get-HailoRtInstalls {
    # The 5.3.2 MSI registers itself as "HailoRT" under Uninstall, product code {8B45A73A-813F-5FEC-A362-F761623E2CA2}.
    # Every entry with exactly that name is returned. We assume other HailoRT MSI versions use the same name;
    # that is not verified (no other version was installed), so exit 8 may miss one that is named differently.
    # SilentlyContinue skips entries Windows cannot read; a key that is missing or unreadable looks like "none".
    $keys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    @(Get-ItemProperty $keys -ErrorAction SilentlyContinue |
        Where-Object { "$(Prop $_ 'DisplayName')" -eq 'HailoRT' })
}

function Test-SameVersion([string]$a, [string]$b) {
    # 5.3.2 and 5.3.2.0 are the same version.
    $va = $null; $vb = $null
    if (-not [version]::TryParse($a, [ref]$va) -or -not [version]::TryParse($b, [ref]$vb)) { return $a -eq $b }
    return ($va.Major -eq $vb.Major -and $va.Minor -eq $vb.Minor -and [Math]::Max($va.Build, 0) -eq [Math]::Max($vb.Build, 0) -and
            [Math]::Max($va.Revision, 0) -eq [Math]::Max($vb.Revision, 0))
}

function Get-UsbDriverPackages {
    # The UGen300 USB driver packages in the driver store (Driver = oemNN.inf, Version).
    # Matched by the original file name, which Get-WindowsDriver reports as a path; tested on zh-TW Windows 11 only.
    # Errors are not hidden: "no packages" must mean none, not "DISM failed".
    @(Get-WindowsDriver -Online |
        Where-Object { (Prop $_ 'OriginalFileName') -and (Split-Path $_.OriginalFileName -Leaf) -eq $UsbInf })
}

function Test-HailoTrusted($signer) {
    if (-not $signer) { return $false }
    return [bool](Get-ChildItem Cert:\LocalMachine\TrustedPublisher | Where-Object { $_.Thumbprint -eq $signer.Thumbprint })
}

function Invoke-Msiexec([string[]]$arguments) {
    $p = Start-Process -FilePath "$env:SystemRoot\System32\msiexec.exe" -ArgumentList $arguments -Wait -PassThru
    return $p.ExitCode
}

function Invoke-Pnputil([string[]]$arguments) {
    # Windows PowerShell 5.1 turns redirected stderr of a native program into an error; with 'Stop' that
    # would end the script before we can read pnputil's exit code.
    $ErrorActionPreference = 'Continue'
    $out = & "$env:SystemRoot\System32\pnputil.exe" @arguments 2>&1 | ForEach-Object { "$_" } | Out-String
    $code = $LASTEXITCODE
    Write-Host $out.TrimEnd()
    return $code
}

function Remove-UsbDriverPackages([string]$why) {
    foreach ($pkg in Get-UsbDriverPackages) {
        Say "Removing driver package $($pkg.Driver), version $(Prop $pkg 'Version') ($why)"
        $code = Invoke-Pnputil @('/delete-driver', $pkg.Driver, '/uninstall')
        if ($code -eq $REBOOT_REQUIRED) { $script:rebootNeeded = $true }
        elseif ($code -ne 0) { Fail 4 "pnputil /delete-driver $($pkg.Driver) returned $code ($(Hex $code))." }
    }
}

function Get-AdminOnlyAcl {
    # Owner Administrators, no inheritance from %ProgramData%, full control for Administrators and SYSTEM only.
    # Users may read: the folder only holds the public MSI.
    $admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
    $system = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
    $users = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $none = [Security.AccessControl.PropagationFlags]::None
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($admins, 'FullControl', $inherit, $none, 'Allow')))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($system, 'FullControl', $inherit, $none, 'Allow')))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($users, 'ReadAndExecute', $inherit, $none, 'Allow')))
    return $acl
}

function Test-AdminOnly($item) {
    # True if the item is not a link, belongs to Administrators or SYSTEM, and nobody else may change it.
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    $acl = Get-Acl -LiteralPath $item.FullName
    $trusted = 'S-1-5-32-544', 'S-1-5-18'
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($trusted -notcontains $owner) { return $false }
    # Specific write rights, plus GENERIC_ALL (0x10000000) and GENERIC_WRITE (0x40000000), which an ACE can hold as is.
    $write = [long][Security.AccessControl.FileSystemRights]'Write, Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership'
    $write = $write -bor 0x10000000L -bor 0x40000000L
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and (([long]$rule.FileSystemRights) -band $write) -and
            $trusted -notcontains $rule.IdentityReference.Value) { return $false }
    }
    return $true
}

function Test-KeepDirTrusted {
    # The folder itself first (a link or someone else's folder is not looked into), then everything in it.
    # Any error (an item Administrators may not read, an owner Windows cannot name) means "not trusted".
    try {
        if (-not (Test-AdminOnly (Get-Item -LiteralPath $KeepDir -Force))) { return $false }
        foreach ($i in @(Get-ChildItem -LiteralPath $KeepDir -Force -Recurse)) {
            if (-not (Test-AdminOnly $i)) { return $false }
        }
        return $true
    } catch {
        return $false
    }
}

function Move-Aside([string]$dir, [string]$why) {
    $aside = "$dir.untrusted-$stamp"
    Say "$dir $why; renaming it to $aside."
    try { Rename-Item -LiteralPath $dir -NewName (Split-Path $aside -Leaf) }
    catch { Fail 7 "$dir $why and could not be renamed aside ($($_.Exception.Message)). Remove it and run this again." }
}

function Initialize-KeepDir {
    # %ProgramData% lets any user create folders, so someone could prepare this one. Windows Installer repairs
    # run as SYSTEM from the kept MSI. Same rules as the SayGuard data folder (docs/INTERFACES.md): keep an
    # existing folder only if all of it belongs to Administrators or SYSTEM and nobody else can change it;
    # otherwise rename it aside. Create a new one with a call that fails if it exists, lock it, check it is empty.
    if (Test-Path -LiteralPath $KeepDir) {
        if (Test-KeepDirTrusted) { return }
        Move-Aside $KeepDir 'was not made by this script'
    }
    try { [void](New-Item -ItemType Directory -Path $KeepDir) }   # no -Force: fails if it reappeared
    catch { Fail 7 "Could not create $KeepDir ($($_.Exception.Message))." }
    Set-Acl -LiteralPath $KeepDir -AclObject (Get-AdminOnlyAcl)
    if (@(Get-ChildItem -LiteralPath $KeepDir -Force).Count -gt 0) {
        Move-Aside $KeepDir 'had files in it before it was locked'
        Fail 7 "Something put files into $KeepDir while it was being created. Run this again."
    }
}

function Save-KeptMsi([string]$source, [string]$kept) {
    Initialize-KeepDir
    # The MSI of an earlier run stays until the new copy is complete, so the product never loses its repair source.
    $tmp = "$kept.new"
    Copy-Item -LiteralPath $source -Destination $tmp -Force
    Move-Item -LiteralPath $tmp -Destination $kept -Force
    Assert-SameMsi $kept
}

function Assert-SameMsi([string]$file) {
    # Checked again right before every msiexec call that reads it.
    $h = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
    if ($h -ne $MsiSha256) { Fail 2 "$file changed (SHA-256 $h, expected $MsiSha256)." }
}

function Restore-UsbDriver([string]$infPath) {
    # The machine had a UGen300 USB driver package before this run and this run removed it. Add the 5.3.2 package
    # from this MSI (not necessarily the version that was removed). Only called once Hailo is trusted, so no prompt.
    if (-not $script:hadUsb -or @(Get-UsbDriverPackages).Count -gt 0) { return }
    Say 'The machine had a UGen300 USB driver before this run; adding the 5.3.2 USB driver package from this MSI.'
    $back = Invoke-Pnputil @('/add-driver', $infPath, '/install')
    if ($back -ne 0 -and $back -ne $NO_MORE_ITEMS -and $back -ne $REBOOT_REQUIRED) { Say "  Adding it back failed (pnputil $(Hex $back))." }
}

# ---------------------------------------------------------------- 0. who and where
if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) {
    # In 32-bit PowerShell System32 is redirected to SysWOW64, which has no pnputil.
    Write-Host 'Run this from 64-bit PowerShell (from a 32-bit program: %SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe).'
    exit 1
}
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Run this from an administrator PowerShell (right-click PowerShell, Run as administrator).'
    exit 1
}
if ($id.IsSystem -or (Get-Process -Id $PID).SessionId -eq 0) {
    # Windows can only ask "trust Hailo?" on a desktop. As SYSTEM the MSI fails with 1603 and pnputil with 0xE0000242.
    Write-Host 'Run this at the desktop, as the person who will answer the Windows prompt, not as SYSTEM or a service.'
    exit 1
}
$LogDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($LogDir)   # msiexec needs a full path
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
try {
    Start-Transcript -LiteralPath (Join-Path $LogDir "install_driver-$stamp.txt") | Out-Null
    $transcript = $true
} catch {
    # For example a transcript started by policy is already running; carry on without our own.
    Write-Host "No transcript of this run: $($_.Exception.Message)"
}

# Only one run at a time: two runs would delete each other's files.
$runLock = New-Object Threading.Mutex($false, 'Global\SayGuardDriverInstall')
$locked = $false
try { $locked = $runLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
if (-not $locked) { Fail 5 'install_driver.ps1 is already running in another window. Let it finish first.' }

# Everything below cleans up on the way out, also on Ctrl+C (the finally block also adds back a USB driver that
# step 5 removed). Closing the window kills PowerShell without cleanup, so leftovers of earlier runs are removed here
# first (no other run is active: see the lock above).
try {

if (-not $CheckOnly -and -not $Path) { Fail 1 'Give the ASUS zip or the MSI with -Path.' }
if (-not $CheckOnly) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { Fail 1 "File not found: $Path" }
    $Path = (Resolve-Path -LiteralPath $Path).ProviderPath
    Get-ChildItem -LiteralPath $env:TEMP -Directory -Filter 'sayguard-driver-*' -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^sayguard-driver-\d{8}-\d{6}$' } |   # only folders named like this script's own
        Where-Object { -not $LogDir.StartsWith($_.FullName, [StringComparison]::OrdinalIgnoreCase) } |
        Where-Object { -not $Path.StartsWith($_.FullName + '\', [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { Remove-WorkFolder $_.FullName }   # a folder with a link in it is left alone (Test-NoLinks)
    $work = Join-Path $env:TEMP "sayguard-driver-$stamp"
    New-Item -ItemType Directory -Force $work | Out-Null

    # ---------------------------------------------------------------- 1. the file is the one we checked
    Say "Checking $Path"
    if ($Path -like '*.zip') {
        $h = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
        if ($h -ne $ZipSha256) {
            if (-not $AcceptDifferentPackage) { Fail 2 "SHA-256 of the zip is $h, expected $ZipSha256 ($ZipName from ASUS)." }
            Say "  WARNING: SHA-256 of the zip is $h, expected $ZipSha256 ($ZipName from ASUS). The owner chose to go on."
        } else { Say "  zip SHA-256 OK" }
        Expand-Archive -LiteralPath $Path -DestinationPath (Join-Path $work 'zip') -Force
        $found = Get-ChildItem -LiteralPath (Join-Path $work 'zip') -Recurse -Filter $MsiName | Select-Object -First 1
        if (-not $found -and $AcceptDifferentPackage) {
            $found = Get-ChildItem -LiteralPath (Join-Path $work 'zip') -Recurse -Filter 'HailoRT*.msi' | Select-Object -First 1
        }
        if (-not $found) { Fail 2 "The zip does not contain $MsiName." }
        $Msi = $found.FullName
    } else {
        $Msi = $Path
    }
    $h = (Get-FileHash -LiteralPath $Msi -Algorithm SHA256).Hash
    if ($h -ne $MsiSha256) {
        if (-not $AcceptDifferentPackage) { Fail 2 "SHA-256 of the MSI is $h, expected $MsiSha256 ($MsiName)." }
        Say "  WARNING: SHA-256 of the MSI is $h, expected $MsiSha256 ($MsiName). The owner chose to go on."
        $MsiSha256 = $h   # from here on the copies are checked against this file, so a change is still caught
    }
    $sig = Get-AuthenticodeSignature -LiteralPath $Msi
    $signer = if ($sig.SignerCertificate) { $sig.SignerCertificate.GetNameInfo('SimpleName', $false) } else { '(none)' }
    if ($sig.Status -ne 'Valid' -or $signer -ne $Publisher) {
        Fail 2 "The MSI has the right SHA-256, but Windows says its signature is $($sig.Status) (signer '$signer'); expected a valid signature by Hailo Technologies LTD."
    }
    Say "  MSI SHA-256 and Hailo signature OK"
} elseif ($Path) { Say 'Only checking: the file given with -Path is not looked at.' }

# ---------------------------------------------------------------- 2. already installed?
# @(...) at the call: a function that returns an empty array returns $null, and $null.Count throws under StrictMode.
$installs = @(Get-HailoRtInstalls)
$usb = @(Get-UsbDriverPackages)
foreach ($i in $installs) {
    Say ("Installed now: {0} {1} at {2}" -f (Prop $i 'DisplayName'), (Prop $i 'DisplayVersion'), (Prop $i 'InstallLocation'))
}
foreach ($pkg in $usb) { Say ("USB driver package now: {0}, version {1}" -f $pkg.Driver, (Prop $pkg 'Version')) }
$hadUsb = $usb.Count -gt 0   # if a later step fails, only a driver that was here before this run is put back
$other = @($installs | Where-Object { -not (Test-SameVersion (Prop $_ 'DisplayVersion') $HailoRtVersion) })
if ($other) {
    Fail 8 ("{0} {1} is installed. Upgrading it to $HailoRtVersion is not tested yet: uninstall it in Settings > Apps first." -f (Prop $other[0] 'DisplayName'), (Prop $other[0] 'DisplayVersion'))
}
$installed = $installs.Count -gt 0
$usbOk = @($usb | Where-Object { Test-SameVersion (Prop $_ 'Version') $UsbDriverVersion })
if ($CheckOnly) {
    if ($installed -and $usbOk) { Say "HailoRT $HailoRtVersion and the UGen300 USB driver are installed."; Stop-Log; exit 0 }
    Say "HailoRT $HailoRtVersion or its USB driver is not installed yet."
    Stop-Log
    exit 9
}
if ($installed -and $usbOk -and -not $Force) {
    Say "HailoRT $HailoRtVersion and the UGen300 USB driver are already installed. Nothing to do (use -Force to reinstall)."
    if (-not (Test-HailoTrusted ([pscustomobject]@{ Thumbprint = $HailoThumbprint }))) {
        # For example installed with the plain MSI and "Always trust" unticked: the next Hailo driver install asks again.
        Say "  Note: Windows does not trust Hailo Technologies LTD as a driver publisher; the next Hailo driver install will ask again."
    }
    Stop-Log
    exit 0
}

# ---------------------------------------------------------------- 3. unpack and get Windows to trust Hailo
# Everything up to the trust prompt works on a copy in this run's own folder (in the administrator's %TEMP%),
# so a declined prompt leaves nothing in %ProgramData%.
$staged = Join-Path $work $MsiName
if ($Msi -ne $staged) { Copy-Item -LiteralPath $Msi -Destination $staged -Force }
$busy = 'Another installation is running. Wait for it to finish and run this again.'
$unpacked = Join-Path $work 'unpacked'
Say "Unpacking the MSI (no installation yet)"
$unpackLog = Join-Path $LogDir "hailort-unpack-$stamp.log"
Assert-SameMsi $staged
$code = Invoke-Msiexec @('/a', "`"$staged`"", '/qn', "TARGETDIR=`"$unpacked`"", '/l*v', "`"$unpackLog`"")
if ($code -eq $INSTALL_ALREADY_RUNNING) { Fail 5 "$busy (msiexec 1618)" }
if ($code -ne 0) { Fail 5 "msiexec /a (unpack) returned $code. Log: $unpackLog" }
$inf = Get-ChildItem -LiteralPath $unpacked -Recurse -Filter $UsbInf | Select-Object -First 1
if (-not $inf) { Fail 7 "$UsbInf is not in the unpacked MSI, although the MSI's SHA-256 matched." }
$cat = Join-Path $inf.DirectoryName $UsbCat
if (-not (Test-Path -LiteralPath $cat)) { Fail 2 "$UsbCat is not next to $UsbInf in the MSI." }
$catSig = Get-AuthenticodeSignature -LiteralPath $cat
$catSigner = $catSig.SignerCertificate
if ($catSig.Status -ne 'Valid' -or -not $catSigner -or $catSigner.Thumbprint -ne $HailoThumbprint) {
    Fail 2 "The MSI has the right SHA-256, but the USB driver's catalog signature is $($catSig.Status); expected a valid signature by Hailo Technologies LTD (certificate $HailoThumbprint)."
}

if (Test-HailoTrusted $catSigner) {
    Say "Windows already trusts Hailo Technologies LTD as a driver publisher."
} else {
    Say ''
    Say 'Windows will now ask: "Would you like to install this device software?"'
    Say '  Publisher: Hailo Technologies LTD.'
    Say '  The USB driver is signed by Hailo, not by Microsoft, so Windows asks once.'
    Say '  Leave "Always trust software from Hailo Technologies LTD" ticked and press Install.'
    Say '  The window can open behind this one: look for it on the taskbar. This waits until it is answered.'
    Say ''
    # A package already in the store (added earlier without "Always trust") might be accepted without asking.
    # It cannot be put back without the same prompt, so if this step fails the message says it was removed.
    $gone = if ($hadUsb) { ' The USB driver package that was installed before was removed; it comes back when this succeeds.' } else { '' }
    Remove-UsbDriverPackages 'so that Windows asks'
    $code = Invoke-Pnputil @('/add-driver', $inf.FullName, '/install')
    if ($code -eq $PUBLISHER_NOT_TRUSTED) { Fail 3 "The prompt was answered 'Don't install' (pnputil $(Hex $code)). Run this again and press Install.$gone" }
    if ($code -eq $TRUST_NOT_ESTABLISHED) { Fail 3 "Windows could not ask (pnputil $(Hex $code)). Run this at the desktop.$gone" }
    if ($code -eq $REBOOT_REQUIRED) { $rebootNeeded = $true }
    elseif ($code -ne 0 -and $code -ne $NO_MORE_ITEMS) { Fail 4 "pnputil /add-driver returned $code ($(Hex $code)).$gone" }
    if (-not (Test-HailoTrusted $catSigner)) {
        # Install pressed with "Always trust" unticked: the driver was added, but the MSI's own driver step would ask
        # again. On a machine that had no USB driver it is taken out again; on one that had, it stays, so the machine
        # is not left without a USB driver after the owner pressed Install.
        if ($hadUsb) {
            Fail 3 "Windows still does not trust Hailo: 'Always trust software from Hailo Technologies LTD' was not ticked (or no prompt appeared). The USB driver package stays installed; HailoRT was not installed. Run this again and leave it ticked."
        }
        Remove-UsbDriverPackages 'Hailo is not trusted, so it is taken out again'
        Fail 3 "Windows still does not trust Hailo: 'Always trust software from Hailo Technologies LTD' was not ticked (or no prompt appeared). Run this again and leave it ticked."
    }
    Say "  Hailo is trusted and the driver package was added."
}

# ---------------------------------------------------------------- 4. keep the MSI where Windows Installer can find it again
# In a folder only Administrators can change, checked again right before msiexec reads it.
$kept = Join-Path $KeepDir $MsiName
Save-KeptMsi $staged $kept
$Msi = $kept
Say "Keeping the MSI in $KeepDir (Windows uses it to repair HailoRT later)"

# ---------------------------------------------------------------- 5. remove the separate driver, run the MSI
Assert-SameMsi $Msi   # before the removal, so a changed MSI leaves the driver where it was
# From here on every failure (Fail, or an unexpected error through the trap) adds the driver back on a machine that
# had one before this run. Hailo is trusted by now, so that does not ask; a machine that had none gets none back.
$restoreInf = $inf.FullName
Remove-UsbDriverPackages 'the MSI adds it again'
$msiLog = Join-Path $LogDir "hailort-msi-$stamp.log"
Say "Installing HailoRT $HailoRtVersion with every component (a few minutes, no window)"
$msiCode = Invoke-Msiexec @('/i', "`"$Msi`"", '/qn', '/norestart', 'ADDLOCAL=ALL', '/l*v', "`"$msiLog`"")
if ($msiCode -eq $REBOOT_INITIATED) {
    # Not expected with /norestart. Windows is already restarting, so the checks of step 6 would race the shutdown.
    $restoreInf = $null
    Say "msiexec returned 1641: Windows is restarting to finish the install. Run this again after the restart to check it."
    Stop-Log
    exit 3010
}
if ($msiCode -eq $REBOOT_REQUIRED) { $rebootNeeded = $true }
elseif ($msiCode -ne 0) {
    if ($msiCode -eq $INSTALL_ALREADY_RUNNING) { Fail 5 "$busy (msiexec 1618)" }
    Fail 5 "msiexec returned $msiCode. Log: $msiLog"
}

# ---------------------------------------------------------------- 6. check
$installs = @(Get-HailoRtInstalls)
$usb = @(Get-UsbDriverPackages)
$ok = @($installs | Where-Object { Test-SameVersion (Prop $_ 'DisplayVersion') $HailoRtVersion })
if (-not $ok) { Fail 6 "HailoRT $HailoRtVersion is not registered after the install. Log: $msiLog" }
$usbOk = @($usb | Where-Object { Test-SameVersion (Prop $_ 'Version') $UsbDriverVersion })
if (-not $usbOk) { Fail 6 "The UGen300 USB driver $UsbDriverVersion is not in the driver store after the install. Log: $msiLog" }
$restoreInf = $null   # installed and checked: nothing to add back (finally would otherwise try again)
Say ("Done: HailoRT {0} at {1}; USB driver {2}." -f $HailoRtVersion, (Prop $ok[0] 'InstallLocation'), (($usb | ForEach-Object { $_.Driver }) -join ', '))
Stop-Log
if ($rebootNeeded) { Write-Host 'Windows asks for a restart.'; exit 3010 }
exit 0

} catch {
    # Same as the trap above, but here, so that the message is still written to the transcript.
    $where = if ($_.InvocationInfo) { " (line $($_.InvocationInfo.ScriptLineNumber))" } else { '' }
    Fail 7 "Unexpected error$where`: $($_.Exception.Message)"
} finally {
    # Reached without Fail on Ctrl+C: a driver that step 5 removed is still added back. (msiexec itself keeps
    # running after Ctrl+C; that is not handled.)
    if ($restoreInf) {
        $i = $restoreInf; $restoreInf = $null
        try { Restore-UsbDriver $i } catch { Write-Host "Adding the USB driver back failed: $($_.Exception.Message)" }
    }
    Stop-Log
}

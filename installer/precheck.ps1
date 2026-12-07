<#
.SYNOPSIS
  Pre-install check for SayGuard (C8, issue #55): is this PC fit for the installer, said in plain words.

.DESCRIPTION
  powershell -NoProfile -ExecutionPolicy Bypass -File precheck.ps1 [-Out <file>] [-AppDir <folder>] [-FactsFile <json>]

  Runs before anything is installed, so it needs no Python.  The installer (sayguard.iss) runs it on its first page and
  shows what it finds.  One line per finding, in the console and, with -Out, in that file:
      F|text   fatal: the installer stops here and the text says why
      W|text   warning: the installer goes on
      N|text   a reminder (never a "passed")
  Fatal: not Windows 11 64-bit; not enough free disk space.  Warnings: little RAM, another HailoRT version installed,
  no UGen300 found or it is still in Loader mode.  The USB-C reminder is always shown: SayGuard does not detect
  the port or a hub, so it never says that the USB check passed.

  -FactsFile is for tests: a JSON file with the facts (BuildNumber, Is64Bit, RamGb, SystemDrive, FreeGbSystem,
  FreeGbApp, HailoRt, Usb), used instead of asking this PC.

  Exit code: 0 = no fatal finding; 1 = at least one fatal finding.
#>
param(
    [string]$Out = '',
    [string]$AppDir = '',
    [string]$FactsFile = ''
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# ---- the thresholds (docs/INTERFACES.md: Windows 11 64-bit only) ----
$MinBuild = 22000          # Windows 11
$MinRamGb = 8
# A day of demo alerts is 0.6-0.9 GB of JPEG snapshots (sayguard/events.py) and configs/product.yaml keeps 14 days;
# the program, the models and the logs come on top.
$AlertGbPerDay = 0.9
$RetentionDays = 14
$HeadroomGb = 5
$NeedSystemGb = [math]::Ceiling($AlertGbPerDay * $RetentionDays + $HeadroomGb)   # 18
$NeedAppGb = 2                                                                    # when the program goes to another drive
$HailoRtWanted = '5.3.2'

function Get-Facts {
    $os = Get-CimInstance Win32_OperatingSystem
    $cs = Get-CimInstance Win32_ComputerSystem
    $sys = $env:SystemDrive.TrimEnd(':').ToUpper()
    $free = { param($letter) [math]::Round((Get-PSDrive -Name $letter -PSProvider FileSystem).Free / 1GB, 1) }
    $appLetter = if ($AppDir -match '^([A-Za-z]):') { $Matches[1].ToUpper() } else { $sys }
    $keys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    $hailo = @(Get-ItemProperty -Path $keys -ErrorAction SilentlyContinue |
        Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'HailoRT' } |
        ForEach-Object { if ($_.PSObject.Properties['DisplayVersion']) { "$($_.DisplayVersion)" } else { 'unknown version' } })
    $usb = @()
    try { $usb = @(Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object { $_.FriendlyName -like 'UGen300*' } | ForEach-Object { $_.FriendlyName }) } catch { }
    [pscustomobject]@{
        BuildNumber  = [int]$os.BuildNumber
        Is64Bit      = [Environment]::Is64BitOperatingSystem
        RamGb        = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
        SystemDrive  = $sys
        AppDrive     = $appLetter
        FreeGbSystem = (& $free $sys)
        FreeGbApp    = (& $free $appLetter)
        HailoRt      = $hailo
        Usb          = $usb
    }
}

function Get-Findings($f) {
    $lines = New-Object System.Collections.Generic.List[string]
    # 1. Windows 11, 64-bit
    if (-not $f.Is64Bit -or $f.BuildNumber -lt $MinBuild) {
        $what = if (-not $f.Is64Bit) { 'a 32-bit Windows' } elseif ($f.BuildNumber -ge 10240) { 'Windows 10' } else { "Windows build $($f.BuildNumber)" }
        $lines.Add("F|SayGuard needs 64-bit Windows 11. This PC runs $what. Install SayGuard on a Windows 11 PC.")
    }
    # 2. disk: the alert snapshots of the whole retention period, plus the program
    if ($f.FreeGbSystem -lt $NeedSystemGb) {
        $lines.Add(("F|Not enough free disk space on drive {0}: {1:0.0} GB free, SayGuard needs {2} GB ({3} days of alert pictures at about {4} GB a day, and the program and its models). Free some space on drive {0} and run the installer again." -f `
            $f.SystemDrive, $f.FreeGbSystem, $NeedSystemGb, $RetentionDays, $AlertGbPerDay))
    }
    if ($f.AppDrive -ne $f.SystemDrive -and $f.FreeGbApp -lt $NeedAppGb) {
        $lines.Add(("F|Not enough free disk space on drive {0} (where SayGuard is to be installed): {1:0.0} GB free, it needs {2} GB. Free some space or pick another folder." -f $f.AppDrive, $f.FreeGbApp, $NeedAppGb))
    }
    # 3. RAM
    if ($f.RamGb -lt $MinRamGb) {
        $lines.Add(("W|This PC has {0:0.0} GB of memory; {1} GB or more is recommended. With less, several cameras may run slowly." -f $f.RamGb, $MinRamGb))
    }
    # 4. HailoRT
    $others = @($f.HailoRt | Where-Object { $_ -ne $HailoRtWanted })
    if ($others.Count) {
        $lines.Add("W|HailoRT $($others -join ', ') is installed. SayGuard is tested with HailoRT $HailoRtWanted and its installer does not upgrade another version: uninstall it in Settings > Apps first, or SayGuard will start without the chip.")
    }
    # 5. UGen300: found? still in Loader mode?
    $usb = @($f.Usb)
    if (-not $usb.Count) {
        $lines.Add('W|No UGen300 was found. SayGuard still installs; plug the UGen300 in later (see the note below).')
    } elseif (@($usb | Where-Object { $_ -match 'AI Accelerator' }).Count -eq 0 -and @($usb | Where-Object { $_ -match 'Loader' }).Count) {
        $lines.Add('W|The UGen300 is in Loader mode: its driver is not installed yet, or has not finished loading. The installer installs the driver in a later step.')
    }
    # 6. always: what SayGuard cannot check for you
    $lines.Add('N|Plug the UGen300 into a USB-C port on the PC itself with a USB-C to USB-C cable, not through a hub. SayGuard cannot check this for you.')
    return , $lines.ToArray()
}

try {
    $facts = if ($FactsFile) { Get-Content -LiteralPath $FactsFile -Raw | ConvertFrom-Json } else { Get-Facts }
    $found = Get-Findings $facts
} catch {
    # a check that cannot run must not stop the installation
    $found = @("W|The pre-install check could not run ($($_.Exception.Message)); the installer goes on without it.")
}
if ($Out) { Set-Content -LiteralPath $Out -Value $found -Encoding Ascii }
foreach ($l in $found) { Write-Host $l }
if (@($found | Where-Object { $_.StartsWith('F|') }).Count) { exit 1 }
exit 0

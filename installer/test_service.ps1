<#
.SYNOPSIS
  Does SayGuard work as a Windows service (LocalSystem, Session 0)?  (C3, issue #54)

.DESCRIPTION
  Run it as an administrator on a PC where SayGuard is installed (the installer, or a folder with the same layout),
  with the UGen300 plugged in and not in use by another program, and at least one RTSP camera on the air (the simulated
  cameras of docs/CAMERA_SIMULATOR.md will do) that SayGuard already has in its settings.

    powershell -NoProfile -ExecutionPolicy Bypass -File installer\test_service.ps1 [-AppDir <folder>] [-Log <file>]

  In order:
    1. Install the service if it is not there (scripts\service.cmd install), start it, wait until it answers.
       The script removes the service at the end only if it installed it (or with -Remove).
    2. The service runs as LocalSystem in Session 0 (sc qc, and the session id of its process).
    3. GET /api/state: detector_state.code is ok, at least one camera is online, and the events database
       of the configuration the service runs (events_db of its --config: state-product, state-demo, ...) was written
       (it exists, with content).
    4. Stop the service and check that another program gets the chip: `hailortcli scan` finds a device.
    5. Remove the service (if this script installed it) and check that `sc query` no longer knows it.
  Every line says PASS, FAIL or SKIP; the exit code is 0 only when nothing failed.  -DryRun only prints the plan.
  The script prints no address, account or secret, and no chip number: it is a log for #54, nothing else.
#>
param(
    [string]$AppDir = $(if ($env:ProgramFiles) { Join-Path $env:ProgramFiles 'SayGuard' } else { 'SayGuard' }),
    [string]$DataDir = $(if ($env:ProgramData) { Join-Path $env:ProgramData 'SayGuard' } else { 'SayGuard-data' }),
    [string]$Url = 'http://127.0.0.1:8000/api/state',
    [int]$StartSeconds = 300,
    [int]$CameraSeconds = 120,
    [string]$Log = '',
    [switch]$Remove,
    [switch]$DryRun
)
$ErrorActionPreference = 'Continue'
$Name = 'sayguard'
$fails = 0
$lines = New-Object System.Collections.Generic.List[string]

function Say([string]$text) {
    Write-Host $text
    $lines.Add($text)
}
function Pass([string]$what) { Say "PASS  $what" }
function Skip([string]$what) { Say "SKIP  $what" }
function Fail([string]$what) { $script:fails++; Say "FAIL  $what" }
function Check([bool]$ok, [string]$what) { if ($ok) { Pass $what } else { Fail $what } }

function Test-Admin {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        return ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch { return $false }
}

function Service-Exists { $null -ne (Get-Service -Name $Name -ErrorAction SilentlyContinue) }

function Get-State {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 -Uri $Url
        if ($r.StatusCode -eq 200) { return ($r.Content | ConvertFrom-Json) }
    } catch { }
    return $null
}

function Find-Hailortcli {
    $c = Get-Command hailortcli -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
        if (-not $root) { continue }
        $p = Join-Path (Join-Path (Join-Path $root 'HailoRT') 'bin') 'hailortcli.exe'
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return $null
}

function Get-EventsDb {
    # The events database of the configuration the service runs: --config in sayguard-service.xml, then that file's
    # events_db.  Each configuration has its own state folder (state-product, state-demo, ...: #60), so a fixed
    # state-product would fail on laptop 2 after -Mode demo.  Returns @{path; from}.
    $fallback = @{ path = (Join-Path (Join-Path $DataDir 'state-product') 'events.db'); from = 'default state-product' }
    $xml = Join-Path $AppDir 'sayguard-service.xml'
    if (-not (Test-Path -LiteralPath $xml)) { return $fallback }
    $m = [regex]::Match((Get-Content -LiteralPath $xml -Raw), '--config\s+"%BASE%\\configs\\([^"\\]+)"')
    if (-not $m.Success) { return $fallback }
    $yaml = Join-Path (Join-Path $AppDir 'configs') $m.Groups[1].Value
    if (-not (Test-Path -LiteralPath $yaml)) { return $fallback }
    foreach ($line in Get-Content -LiteralPath $yaml) {
        $e = [regex]::Match($line, '^events_db:\s*["'']?([^"''#]+?)["'']?\s*(#.*)?$')
        if (-not $e.Success) { continue }
        $p = $e.Groups[1].Value.Trim()
        if ($p.StartsWith('@work/')) { $p = Join-Path $DataDir ($p.Substring(6) -replace '/', '\') }
        return @{ path = $p; from = "configs\$($m.Groups[1].Value)" }
    }
    return $fallback
}

function Save-Log {
    if ($Log) { $lines | Set-Content -LiteralPath $Log -Encoding utf8 }
}

Say ("C3 service test, {0}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm'))
$cmd = Join-Path (Join-Path $AppDir 'scripts') 'service.cmd'

if ($DryRun) {
    Say "plan: install the service if missing ($cmd install), start, wait up to $StartSeconds s;"
    Say "      check LocalSystem and Session 0; check /api/state (detector ok, a camera online, events database written);"
    Say "      stop; hailortcli scan must find the chip; remove the service if this script installed it."
    $ev = Get-EventsDb
    Say "      events database: $($ev.path) (from $($ev.from))"
    exit 0
}

if (-not (Test-Admin)) { Say 'FAIL  run this from an administrator PowerShell'; Save-Log; exit 1 }
if (-not (Test-Path -LiteralPath $cmd)) { Say "FAIL  $cmd is missing: is SayGuard installed in $AppDir ?"; Save-Log; exit 1 }

# ---- 1. install and start ----
$installedHere = $false
if (-not (Service-Exists)) {
    & cmd.exe /c "`"$cmd`" install" | Out-Null
    $installedHere = $true
    Check (Service-Exists) 'the service is registered'
} else {
    Skip 'the service was already registered (it stays after the test unless -Remove is given)'
}
try {
if (Service-Exists) {
    & cmd.exe /c "`"$cmd`" start" | Out-Null
    $state = $null
    $end = (Get-Date).AddSeconds($StartSeconds)
    while ((Get-Date) -lt $end -and -not $state) {
        $state = Get-State
        if (-not $state) { Start-Sleep -Seconds 3 }
    }
    Check ($null -ne $state) "the service answers /api/state (waited up to $StartSeconds s)"
}

# ---- 2. identity ----
$svc = Get-CimInstance Win32_Service -Filter "Name='$Name'" -ErrorAction SilentlyContinue
if ($svc) {
    Check ($svc.StartName -eq 'LocalSystem') "the service account is LocalSystem (it is: $($svc.StartName))"
    if ($svc.ProcessId -gt 0) {
        $proc = Get-Process -Id $svc.ProcessId -ErrorAction SilentlyContinue
        if ($proc) { Check ($proc.SessionId -eq 0) "the service process runs in Session 0 (session $($proc.SessionId))" }
        else { Fail 'the service process was not found' }
        # the answer must come from this service's process, not from an old one or from another program on the port
        $owner = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        # (WinSW is the service process; the Python it starts is the program that listens, so look up to two parents up)
        $mine = $false
        if ($owner) {
            $pidNow = [int]$owner.OwningProcess
            for ($i = 0; $i -lt 3 -and $pidNow -gt 0; $i++) {
                if ($pidNow -eq $svc.ProcessId) { $mine = $true; break }
                $pp = Get-CimInstance Win32_Process -Filter "ProcessId=$pidNow" -ErrorAction SilentlyContinue
                $pidNow = if ($pp) { [int]$pp.ParentProcessId } else { 0 }
            }
        }
        if ($state) { Check $mine 'the program that answers on port 8000 belongs to the service process' }
    } else { Fail 'the service has no running process' }
}

# ---- 3. /api/state ----
if ($state) {
    $online = 0
    $deadline = (Get-Date).AddSeconds($CameraSeconds)
    while ($true) {                       # the detector may still be loading, and a camera takes a few seconds to connect
        $det = $state.detector_state
        $code = if ($det) { [string]$det.code } else { '' }
        $online = 0
        if ($state.cameras) {
            foreach ($p in $state.cameras.PSObject.Properties) { if ($p.Value.online) { $online++ } }
        }
        if (($code -eq 'ok' -and $online -ge 1) -or (Get-Date) -ge $deadline) { break }
        Start-Sleep -Seconds 3
        $again = Get-State
        if ($again) { $state = $again }
    }
    Check ($code -eq 'ok') "detector_state.code is ok (it is: '$code')"
    Check ($online -ge 1) "at least one camera is online ($online online)"
    $ev = Get-EventsDb
    $db = $ev.path
    Say "      events database of the running configuration: $db (from $($ev.from))"
    $dbOk = (Test-Path -LiteralPath $db) -and ((Get-Item -LiteralPath $db).Length -gt 0)
    Check $dbOk 'the events database exists in ProgramData and has content'
    if ($dbOk) {
        $age = [int]((Get-Date) - (Get-Item -LiteralPath $db).LastWriteTime).TotalMinutes
        Say "      (events database last written $age minute(s) ago)"
    }
} else {
    Skip 'the state checks (the service did not answer)'
}

# ---- 4. stop, and another program gets the chip ----
if (Service-Exists) {
    & cmd.exe /c "`"$cmd`" stop" | Out-Null
    $svc2 = Get-Service -Name $Name -ErrorAction SilentlyContinue
    Check ($svc2 -and $svc2.Status -eq 'Stopped') 'the service stopped'
}
$cli = Find-Hailortcli
if ($cli) {
    $out = & $cli scan 2>&1 | Out-String
    # hailortcli lists a found chip as "[-] Device: <id>" (case counts; its text is not printed: it holds the device id)
    $found = ($LASTEXITCODE -eq 0) -and ($out -cmatch '\[-\]\s*Device:')
    Check $found 'hailortcli scan finds the chip after the stop'
    if (-not $found) { Say "      (hailortcli exit code $LASTEXITCODE, no device line; run it by hand to see why)" }
} else {
    Skip 'hailortcli scan (hailortcli.exe not found; run it by hand)'
}
} finally {
# ---- 5. remove (also when a step above failed: a service left registered would start with the PC and hold the chip) ----
if ($installedHere -or $Remove) {
    & cmd.exe /c "`"$cmd`" uninstall" | Out-Null
    Check (-not (Service-Exists)) 'sc query does not know the service any more'
} else {
    Skip 'the service stays registered (it was there before this test; use -Remove to remove it). It is now STOPPED: start it with scripts\service.cmd start'
}
}

Say ($(if ($fails -eq 0) { 'RESULT  all checks passed' } else { "RESULT  $fails check(s) failed" }))
Save-Log
if ($fails -eq 0) { exit 0 } else { exit 1 }

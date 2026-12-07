<#
.SYNOPSIS
  Set up demo laptop 2 (the one with the UGen300): the steps of docs/DEMO_LAPTOPS.md, section "Laptop 2" (C10, issue #52).

.DESCRIPTION
  Run in an administrator PowerShell on laptop 2, with the team's USB stick plugged in:

    powershell -NoProfile -ExecutionPolicy Bypass -File provision_laptop2.ps1 -Stick E:\sayguard [-Step Power,Updates,Network,Verify,Models] [-DryRun]
    powershell -NoProfile -ExecutionPolicy Bypass -File provision_laptop2.ps1 -Stick E:\sayguard -Step Mode -Mode demo|product
    powershell -NoProfile -ExecutionPolicy Bypass -File provision_laptop2.ps1 -Stick E:\sayguard -Step Clean [-DryRun]

  A record of the steps, not a product: it is written so that the laptop can be set up again at the venue without internet,
  but it has not been run through a re-image test (the issue does not ask for it).

  Steps (-Step, default Power,Updates,Network,Verify; Models is run on its own, after the SayGuard installer):
    Power    on mains power: never sleep, never turn the screen off, closing the lid does nothing.
    Updates  pause Windows Update for 35 days (the longest Settings allows).  Check Settings > Windows Update says "Paused".
    Network  fixed address on the wired adapter (-Ip, default 192.0.2.2/24, no gateway, laptop 1 is 192.0.2.1) and mark
             that network Private, so the SayGuard dashboard firewall rule (Private and Domain, local subnet) applies.
    Verify   check every file on the stick against SHA256SUMS.txt (nothing is copied).  Needs no administrator rights.
             Prints a nonfatal WARN for each missing demo file and a final count.
    Models   copy the model files from <Stick>\models into %ProgramData%\SayGuard\models (and genai\ below it), checking each
             file's SHA-256 first, then stop and start the SayGuard service.  Run it after the installer: the installer makes the folder.

    Clean    (after -Mode demo) delete what the demo does not use: %ProgramData%\SayGuard\videos\streams, videos\site\Warehouse_009 and \datasets, models\site_yolov8s_r544.hef,
             the state-demo_helmet and state-demo_warehouse folders, and demo_helmet.yaml / demo_warehouse.yaml in the program's configs
             (videos\site\Warehouse_010, the demo's 3 local recordings, stays).  Refuses while
             the service does not run configs\demo.yaml.  Run it with -DryRun first to see the list.
    Mode     (run on its own, after the installer; -Mode product|demo) make the service run that configuration: copy
             <Stick>\configs\demo.yaml (the one demo configuration: 13 streams from laptop 1, 3 local recordings) into <AppDir>\configs (its SHA-256 is checked against SHA256SUMS.txt first), change the
             --config of sayguard-service.xml (the first time the XML is kept as sayguard-service.xml.orig), restart the service and wait
             until it answers /api/state.  If it does not answer within 300 s the previous config is put back (and the step fails).
             The XML stays on disk, so the mode survives a cold boot; switching is one more run; the SayGuard installer run again puts
             product.yaml back.  -Mode product only points the service back at configs\product.yaml.  Without -Mode, the step says what runs now.

  The stick holds (nothing of it is in git): SayGuard_Setup_<version>.exe, the ASUS driver .zip (the installer asks for it),
  models\*.hef, models\helmet_probe.npz, models\genai\*, and SHA256SUMS.txt: one line per file,
  "<64 hex digits> <path relative to the stick>", made with Get-FileHash on the machine that downloaded them.

  -DryRun prints what would be done and changes nothing (the hash checks still run).
  Exit code: 0 = every chosen step is done; 1 = a step failed (the message says which and why).
#>
param(
    [Parameter(Mandatory = $true)][string]$Stick,
    [string[]]$Step = @('Power', 'Updates', 'Network', 'Verify'),
    [string]$Ip = '192.0.2.2',
    [int]$PrefixLength = 24,
    [string]$Adapter = '',
    [ValidateSet('', 'product', 'demo')][string]$Mode = '',
    [string]$AppDir = $(if ($env:ProgramFiles) { "$env:ProgramFiles\SayGuard" } else { 'C:\Program Files\SayGuard' }),
    [string]$Url = 'http://127.0.0.1:8000/api/state',
    [int]$ModeSeconds = 300,
    # A4's rebuilt CLIP encoder (docs/results/clip_hef_int8.json); a parameter only so that the tests can use a made-up file
    [string]$ClipSha256 = '4ea51e507d5eea76308280b36c4fe5a79508a8f73f7e18dc8a9d06e189a455ec',
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# The CLIP image encoder must be A4's rebuild: an older file with the same name has the same input shape and would be loaded
# without a word (docs/results/clip_hef_int8.json).  The other files are checked against the stick's SHA256SUMS.txt.
$PinnedSha = @{ 'clip_vit_b_32.hef' = $ClipSha256.ToLower() }
$ModelFiles = @('helmet_yolov8s.hef', 'clip_vit_b_32.hef', 'helmet_probe.npz')     # the product needs these three
# a string, not Join-Path: on Linux (CI) Join-Path refuses a path that starts with a drive letter such as C:
$Data = "$(if ($env:ProgramData) { $env:ProgramData } else { 'C:\ProgramData' })\SayGuard"
$Failed = New-Object System.Collections.Generic.List[string]

function Say([string]$text) { Write-Host $text }
function Do-It([string]$what, [scriptblock]$action) {
    if ($DryRun) { Say "WOULD: $what"; return }
    Say "DO:    $what"
    & $action
}

function Read-Sums {
    $f = Join-Path $Stick 'SHA256SUMS.txt'
    if (-not (Test-Path -LiteralPath $f)) { throw "SHA256SUMS.txt is not on the stick ($Stick): without it no file can be checked." }
    $sums = @{}
    foreach ($line in (Get-Content -LiteralPath $f)) {
        if ($line -match '^\s*([0-9A-Fa-f]{64})\s+\*?(.+?)\s*$') { $sums[$Matches[2].Replace('/', '\').ToLower()] = $Matches[1].ToLower() }
    }
    return $sums
}

function Test-File([string]$rel, $sums) {
    # $rel is relative to the stick.  True only when the file is there, is listed in SHA256SUMS.txt, and has that SHA-256
    # (and, for a pinned file, the pinned one too).
    $path = Join-Path $Stick $rel
    $key = $rel.Replace('/', '\').ToLower()
    if (-not (Test-Path -LiteralPath $path)) { Say "MISSING $rel"; return $false }
    if (-not $sums.ContainsKey($key)) { Say "NOT LISTED in SHA256SUMS.txt: $rel (not used)"; return $false }
    $got = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()
    if ($got -ne $sums[$key]) { Say "WRONG SHA-256 $rel (the stick says $($sums[$key]), the file has $got): not used"; return $false }
    $leaf = Split-Path -Leaf $rel
    if ($PinnedSha.ContainsKey($leaf) -and $got -ne $PinnedSha[$leaf]) {
        Say "NOT THE PINNED FILE $rel : SHA-256 is $got, it must be $($PinnedSha[$leaf]) (A4's rebuild). Not used."
        return $false
    }
    Say "OK      $rel"
    return $true
}

function Step-Verify {
    $sums = Read-Sums
    $bad = 0
    $all = @(Get-ChildItem -LiteralPath $Stick -Recurse -File | Where-Object { $_.Name -ne 'SHA256SUMS.txt' })
    foreach ($f in $all) {
        $rel = $f.FullName.Substring((Resolve-Path -LiteralPath $Stick).Path.TrimEnd('\').Length + 1)
        if (-not (Test-File $rel $sums)) { $bad++ }
    }
    foreach ($m in $ModelFiles) { if (-not (Test-Path -LiteralPath (Join-Path (Join-Path $Stick 'models') $m))) { Say "MISSING models\$m (SayGuard needs it)"; $bad++ } }
    if (-not @(Get-ChildItem -LiteralPath $Stick -Filter '*.zip' -Recurse -ErrorAction SilentlyContinue).Count) { Say 'MISSING the ASUS driver .zip (the installer asks for it)'; $bad++ }
    if (-not @(Get-ChildItem -LiteralPath $Stick -Filter 'SayGuard_Setup_*.exe' -ErrorAction SilentlyContinue).Count) { Say 'MISSING SayGuard_Setup_<version>.exe'; $bad++ }
    if (-not $bad) { Say 'The stick is complete and every file matches its SHA-256.' }

    $demoFiles = [ordered]@{
        'models\genai\Qwen2.5-1.5B-Instruct.hef' = 'language model'
        'models\genai\Whisper-Small.hef' = 'speech recognition'
        'configs\demo.yaml' = 'the demo configuration (13 streams from laptop 1, 3 local recordings)'
    }
    foreach ($i in 0, 5, 10) {
        $demoFiles[('data\videos\site\Warehouse_010\Camera_{0:D4}.mp4' -f $i)] = 'local recording of the demo (Warehouse_010)'
    }
    $missing = 0
    foreach ($rel in $demoFiles.Keys) {
        if (-not (Test-Path -LiteralPath (Join-Path $Stick $rel) -PathType Leaf)) {
            Say "WARN  missing $rel ($($demoFiles[$rel]))"
            $missing++
        }
    }
    Say "$missing of $($demoFiles.Count) demo files missing."
    if ($bad) { throw "$bad problem(s) with the stick: fix them before the venue." }
}

function Step-Power {
    Do-It 'mains power: never sleep, screen never off' {
        foreach ($a in 'standby-timeout-ac', 'monitor-timeout-ac', 'hibernate-timeout-ac') {
            powercfg /change $a 0
            if ($LASTEXITCODE -ne 0) { throw "powercfg /change $a 0 failed (exit $LASTEXITCODE)" }
        }
    }
    Do-It 'closing the lid does nothing (on mains power)' {
        powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
        if ($LASTEXITCODE -ne 0) { throw "powercfg /setacvalueindex failed (exit $LASTEXITCODE)" }
        powercfg /setactive SCHEME_CURRENT
        if ($LASTEXITCODE -ne 0) { throw "powercfg /setactive failed (exit $LASTEXITCODE)" }
    }
}

function Step-Updates {
    Do-It 'pause Windows Update for 35 days' {
        $key = 'HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings'
        if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
        $now = (Get-Date).ToUniversalTime()
        $start = $now.ToString('yyyy-MM-ddTHH:mm:ssZ'); $end = $now.AddDays(35).ToString('yyyy-MM-ddTHH:mm:ssZ')
        foreach ($n in 'PauseUpdatesStartTime', 'PauseFeatureUpdatesStartTime', 'PauseQualityUpdatesStartTime') { Set-ItemProperty -Path $key -Name $n -Value $start }
        foreach ($n in 'PauseUpdatesExpiryTime', 'PauseFeatureUpdatesEndTime', 'PauseQualityUpdatesEndTime') { Set-ItemProperty -Path $key -Name $n -Value $end }
    }
    Say 'Check: Settings > Windows Update should say "Updates paused until ...".'
}

function Step-Network {
    $nic = $null
    if (-not $DryRun) {
        $nics = @(Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' -and $_.MediaType -eq '802.3' })
        if ($Adapter) { $nics = @($nics | Where-Object { $_.Name -eq $Adapter }) }
        if ($nics.Count -ne 1) { throw "Found $($nics.Count) wired adapters that are up; name the one to use with -Adapter ('$((Get-NetAdapter -Physical | ForEach-Object Name) -join "', '")')." }
        $nic = $nics[0]
    }
    $nm = if ($nic) { $nic.Name } else { '<the wired adapter>' }
    Do-It "fixed address $Ip/$PrefixLength on '$nm' (no gateway)" {
        Set-NetIPInterface -InterfaceAlias $nic.Name -Dhcp Disabled
        Get-NetIPAddress -InterfaceAlias $nic.Name -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false
        New-NetIPAddress -InterfaceAlias $nic.Name -IPAddress $Ip -PrefixLength $PrefixLength | Out-Null
    }
    Do-It "network of '$nm' is Private (the dashboard rule covers Private and Domain only)" {
        Get-NetConnectionProfile -InterfaceAlias $nic.Name | Set-NetConnectionProfile -NetworkCategory Private
    }
}

function Read-InstalledFiles([scriptblock]$read) {
    try {
        & $read
    } catch {
        $denied = $_.CategoryInfo.Category -eq 'PermissionDenied'
        # PowerShell wraps errors from .NET calls such as ReadAllText.
        for ($cause = $_.Exception; $cause -and -not $denied; $cause = $cause.InnerException) {
            $denied = $cause -is [System.UnauthorizedAccessException] -or $cause -is [System.Security.SecurityException]
        }
        if ($denied) { throw "$($_.Exception.Message) Rerun this step in an administrator PowerShell." }
        throw
    }
}

function Step-Models {
    $sums = Read-Sums
    $modelsExist = Read-InstalledFiles { Test-Path -LiteralPath "$Data\models" }
    if (-not $modelsExist -and -not $DryRun) { throw "$Data\models is not there: run the SayGuard installer first." }
    $todo = @(); $bad = 0
    foreach ($m in $ModelFiles) { $todo += (Join-Path 'models' $m) }
    $gen = Join-Path (Join-Path $Stick 'models') 'genai'
    if (Test-Path -LiteralPath $gen) { foreach ($g in Get-ChildItem -LiteralPath $gen -File) { $todo += (Join-Path (Join-Path 'models' 'genai') $g.Name) } }
    foreach ($rel in $todo) { if (-not (Test-File $rel $sums)) { $bad++ } }
    if ($bad) { throw "$bad model file(s) are missing or do not match: nothing was copied." }
    Do-It 'stop the SayGuard service (it may hold a model file open)' { Stop-Service -Name sayguard -ErrorAction SilentlyContinue }
    try {
        foreach ($rel in $todo) {
            $dest = "$Data\$rel"
            Do-It "copy $rel to $dest" {
                New-Item -ItemType Directory -Force (Split-Path -Parent $dest) | Out-Null
                Copy-Item -LiteralPath (Join-Path $Stick $rel) -Destination $dest -Force
                $got = Read-InstalledFiles { (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLower() }
                if ($got -ne $sums[$rel.Replace('/', '\').ToLower()]) { throw "$dest was copied wrongly (SHA-256 $got)." }
            }
        }
    } finally {
        # the service was stopped above: it must run again even when a copy failed (run the step again after fixing the cause)
        Do-It 'start the SayGuard service' { Start-Service -Name sayguard }
    }
}

function Step-Mode {
    $xmlPath = Join-Path $AppDir 'sayguard-service.xml'
    $pattern = '(--config\s+")%BASE%\\configs\\([^"\\]+)(")'
    $xml = Read-InstalledFiles {
        if (-not (Test-Path -LiteralPath $xmlPath)) { throw "$xmlPath is missing: run the SayGuard installer first." }
        [IO.File]::ReadAllText($xmlPath)
    }
    $m = [regex]::Match($xml, $pattern)
    if (-not $m.Success) { throw 'sayguard-service.xml has no --config "%BASE%\configs\<file>.yaml" argument that this step can change.' }
    $now = $m.Groups[2].Value
    if (-not $Mode) { Say "The service runs configs\$now."; return }
    $want = @{ product = 'product.yaml'; demo = 'demo.yaml' }[$Mode]
    $dest = Join-Path (Join-Path $AppDir 'configs') $want
    if ($Mode -ne 'product') {
        $rel = Join-Path 'configs' $want
        if (-not (Test-File $rel (Read-Sums))) { throw "$rel on the stick is missing or does not match SHA256SUMS.txt: nothing was changed." }
        # the file that is there now is kept: re-running a mode with a bad yaml must still be able to go back to the good one
        Do-It "keep $dest as $dest.previous (put back if the service does not come up)" {
            Read-InstalledFiles {
                if (Test-Path -LiteralPath $dest) { Copy-Item -LiteralPath $dest -Destination "$dest.previous" -Force }
            }
        }
        Do-It "copy $rel to $dest" { Copy-Item -LiteralPath (Join-Path $Stick $rel) -Destination $dest -Force }
    } elseif (-not (Read-InstalledFiles { Test-Path -LiteralPath $dest }) -and -not $DryRun) { throw "$dest is missing: product.yaml comes with the SayGuard installer." }
    $setConfig = {
        param([string]$text, [string]$file)
        [IO.File]::WriteAllText($xmlPath, [regex]::Replace($text, $pattern, { param($x) $x.Groups[1].Value + '%BASE%\configs\' + $file + $x.Groups[3].Value }), (New-Object Text.UTF8Encoding($false)))
    }
    $svcCmd = Join-Path (Join-Path $AppDir 'scripts') 'service.cmd'
    # service.cmd restart ends with 1 when the stop timed out: the old process may still be running, and it would answer
    $restart = { & cmd.exe /c "`"$svcCmd`" restart" | Out-Null; return ($LASTEXITCODE -eq 0) }
    # up = the service answers AND a python process of the service runs exactly this config (an old process cannot pass)
    $answers = {
        param([string]$file)
        $end = (Get-Date).AddSeconds($ModeSeconds)
        while ((Get-Date) -lt $end) {
            try {
                if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 -Uri $Url).StatusCode -eq 200) {
                    $run = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
                             Where-Object { $_.CommandLine -match '--config\s+"[^"]*[\\/]' + [regex]::Escape($file) + '"' })
                    if ($run.Count -ge 1) { return $true }
                }
            } catch { }
            Start-Sleep -Seconds 3
        }
        return $false
    }
    Do-It "keep the first sayguard-service.xml as sayguard-service.xml.orig" {
        Read-InstalledFiles {
            if (-not (Test-Path -LiteralPath "$xmlPath.orig")) { Copy-Item -LiteralPath $xmlPath -Destination "$xmlPath.orig" }
        }
    }
    Do-It "make the service run configs\$want ($Mode) instead of configs\$now, and restart it (a stop can take up to 90 s)" {
        & $setConfig $xml $want
        $script:restarted = & $restart
    }
    if ($DryRun) { return }
    if ($script:restarted -and (& $answers $want)) { Say "OK  mode ${Mode}: the service runs configs\${want} and answers $Url"; return }
    Say "The service did not come up with configs\${want} (restart ok: $($script:restarted); waited up to $ModeSeconds s): putting configs\${now} back."
    if ($Mode -ne 'product') {
        Read-InstalledFiles {
            if (Test-Path -LiteralPath "$dest.previous") { Copy-Item -LiteralPath "$dest.previous" -Destination $dest -Force }
        }
    }
    & $setConfig $xml $now
    $null = & $restart
    if (& $answers $now) { Say "Back on configs\${now}, and it answers." }
    else { Say 'It does not answer on the old config either: see the logs in %ProgramData%\SayGuard\logs.' }
    throw "the service did not come up with configs\$want."
}

function Step-Clean {
    # Laptop 2 keeps only what the demo uses (captain, 12/2).  Only after the service runs configs\demo.yaml: the old
    # modes' recordings, floor plans, warehouse detector, state folders and config files are of no use to it any more.
    $xmlPath = Join-Path $AppDir 'sayguard-service.xml'
    $xml = Read-InstalledFiles {
        if (-not (Test-Path -LiteralPath $xmlPath)) { throw "$xmlPath is missing: run the SayGuard installer first." }
        [IO.File]::ReadAllText($xmlPath)
    }
    $m = [regex]::Match($xml, '--config\s+"%BASE%\\configs\\([^"\\]+)"')
    if (-not $m.Success -or $m.Groups[1].Value -ne 'demo.yaml') {
        throw 'the service does not run configs\demo.yaml yet: run -Step Mode -Mode demo first. Nothing was deleted.'
    }
    $targets = @(
        "$Data\videos\streams", "$Data\videos\site\Warehouse_009", "$Data\datasets", "$Data\models\site_yolov8s_r544.hef",
        "$Data\state-demo_helmet", "$Data\state-demo_warehouse",
        "$AppDir\configs\demo_helmet.yaml", "$AppDir\configs\demo_helmet.yaml.previous",
        "$AppDir\configs\demo_warehouse.yaml", "$AppDir\configs\demo_warehouse.yaml.previous"
    )
    # Test-Path says "not there" (no error) for a folder it may not read, so a dry run without administrator rights would
    # list nothing: read the data folder once first, which fails with the "administrator PowerShell" hint instead.
    if (Test-Path -LiteralPath $Data) { Read-InstalledFiles { Get-ChildItem -LiteralPath $Data -ErrorAction Stop | Out-Null } }
    $found = 0
    foreach ($t in $targets) {
        if (-not (Read-InstalledFiles { Test-Path -LiteralPath $t })) { Say "not there: $t"; continue }
        $found++
        Do-It "delete $t" { Remove-Item -LiteralPath $t -Recurse -Force }
    }
    Say "$found of $($targets.Count) leftovers found$(if ($DryRun) { ' (nothing was deleted: dry run)' })."
}

function Test-Admin {
    # False where Windows identities do not exist (Linux, where the tests run -DryRun and Verify, which need no rights)
    try { return ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) } catch { return $false }
}
$Step = @($Step | ForEach-Object { $_ -split ',' } | Where-Object { $_ })     # -File passes 'Power,Updates' as one string
foreach ($s in $Step) {
    if ($s -notin 'Power', 'Updates', 'Network', 'Verify', 'Models', 'Mode', 'Clean') { [Console]::Error.WriteLine("provision_laptop2.ps1: unknown step '$s'"); exit 1 }
}
if ($Mode -and $Step -notcontains 'Mode') { [Console]::Error.WriteLine("provision_laptop2.ps1: -Mode $Mode only works with -Step Mode (nothing was changed)."); exit 1 }
Say "Stick: $Stick   Steps: $($Step -join ', ')$(if ($DryRun) { '   (dry run)' })"
foreach ($s in $Step) {
    Say "---- $s"
    try {
        if ($s -ne 'Verify' -and -not ($s -eq 'Mode' -and -not $Mode) -and -not $DryRun -and -not (Test-Admin)) { throw 'run this in an administrator PowerShell.' }
        & "Step-$s"
    } catch {
        [Console]::Error.WriteLine("provision_laptop2.ps1: step $s failed: $($_.Exception.Message)")
        $Failed.Add($s)
    }
}
if ($Failed.Count) { [Console]::Error.WriteLine("Failed: $($Failed -join ', ')"); exit 1 }
Say 'Done.'
exit 0

<#
.SYNOPSIS
  Build the SayGuard installer: dist\SayGuard_Setup_<version>.exe (C5, issue #50).

.DESCRIPTION
  powershell -NoProfile -ExecutionPolicy Bypass -File installer\build.ps1 [-Version 0.1.0] [-Models <folder>]

  1. Python 3.12 embeddable: a pinned download, SHA-256 checked.
  2. The wheels of installer\requirements-product.txt (Windows, cp312), installed into that Python with the host's
     pip, so no PyTorch and no pip inside the product.  (-Python: the host Python whose pip is used; 3.9+.)
  3. sayguard\, web\, configs\product.yaml, scripts\service.cmd.
  4. Our own models: the HEF and probe files in <Models> (default: %SAYGUARD_WORK%\models), if any.  They go into
     the installer as a seed that the install copies into the locked-down data folder.  GenAI HEFs are not copied.
  5. ffmpeg.exe: the BtbN LGPL build, a pinned dated release, with its licence and where its source is.
  6. WinSW (installer\fetch_winsw.ps1), renamed sayguard-service.exe.
  7. ISCC (Inno Setup 6) builds the setup program.

  Downloads are kept in installer\build\cache and checked against the SHA-256 written here every time, so a build
  needs the network only once.  -PythonZip and -FfmpegZip name files you downloaded yourself (still checked).
  Nothing under installer\build or dist goes into git.

  Exit code: 0 = the setup program was built; 1 = anything else (the message says what).
#>
param(
    [string]$Version = '0.1.0',
    [string]$Models = '',
    [string]$Python = 'python',
    [string]$Iscc = '',
    [string]$PythonZip = '',
    [string]$FfmpegZip = '',
    [string]$WinswExe = '',
    [switch]$SkipIscc
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $PSScriptRoot 'build'
$cache = Join-Path $build 'cache'
$stage = Join-Path $build 'stage'
$dist = Join-Path $root 'dist'

# ---- what is downloaded (change a URL, its size and its hash together) ----
$PythonUrl = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
$PythonSha = '4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3'
$FfmpegName = 'ffmpeg-n8.1.3-27-g8dca1586f4-win64-lgpl-8.1.zip'
$FfmpegUrl = "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-10-31-12-59/$FfmpegName"
$FfmpegSha = 'D4C2A42673917B4A97104A3E9F082729A9730796B98664E37C0B7EBA6C6C613D'
$FfmpegSource = 'https://github.com/BtbN/FFmpeg-Builds (release autobuild-2026-10-31-12-59); FFmpeg commit 8dca1586f4 of https://git.ffmpeg.org/ffmpeg.git'

function Fail([string]$text) {
    [Console]::Error.WriteLine("build.ps1: $text")
    exit 1
}

function Get-Verified([string]$url, [string]$sha, [string]$name, [string]$given) {
    # The file with this SHA-256: the one named by $given, else the cached download, else a new download.
    $file = if ($given) { $given } else { Join-Path $cache $name }
    if (-not (Test-Path -LiteralPath $file)) {
        if ($given) { Fail "$given does not exist" }
        New-Item -ItemType Directory -Force $cache | Out-Null
        Write-Host "downloading $url"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing
    }
    $got = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
    if ($got -ne $sha) {
        if (-not $given) { Remove-Item -LiteralPath $file -Force }
        Fail "$name has SHA-256 $got, expected $sha. It was not used."
    }
    return $file
}

try {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    New-Item -ItemType Directory -Force $stage | Out-Null

    # 1. Python
    $pyZip = Get-Verified $PythonUrl $PythonSha 'python-3.12.10-embed-amd64.zip' $PythonZip
    Expand-Archive -LiteralPath $pyZip -DestinationPath (Join-Path $stage 'python') -Force
    # The embedded Python ignores PYTHONPATH and the current folder: list what it may import from.  ".." is the
    # program folder, where sayguard\ is.
    Set-Content -LiteralPath (Join-Path $stage 'python\python312._pth') -Encoding ascii -Value @(
        'python312.zip', '.', 'Lib\site-packages', '..', 'import site')

    # 2. wheels, installed with the host's pip for Windows and cp312
    $site = Join-Path $stage 'python\Lib\site-packages'
    New-Item -ItemType Directory -Force $site | Out-Null
    & $Python -m pip install --quiet --disable-pip-version-check --target $site --only-binary=:all: `
        --platform win_amd64 --python-version 3.12 --implementation cp `
        -r (Join-Path $PSScriptRoot 'requirements-product.txt')
    if ($LASTEXITCODE -ne 0) { Fail "pip could not install installer\requirements-product.txt (exit $LASTEXITCODE)" }
    $torch = @(Get-ChildItem -LiteralPath $site -Directory | Where-Object { $_.Name -match '^(torch|torchvision|torchaudio|transformers|ultralytics)(-|$)' })
    if ($torch.Count) { Fail "the bundled Python must not carry PyTorch (D4), but has: $($torch.Name -join ', ')" }

    # The notices (installer\THIRD_PARTY_NOTICES.txt, written by hand) must name every package that is now in the bundled Python.
    $notices = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'THIRD_PARTY_NOTICES.txt') -Raw).ToLower().Replace('_', '-').Replace('.', '-')
    $missing = @(Get-ChildItem -LiteralPath $site -Directory -Filter '*.dist-info' | ForEach-Object {
        ($_.Name -replace '\.dist-info$', '' -replace '-[^-]*$', '').ToLower().Replace('_', '-').Replace('.', '-') } | Where-Object { $notices -notmatch ('(?m)^\s+' + [regex]::Escape($_) + ' ') })
    if ($missing.Count) { Fail "installer\THIRD_PARTY_NOTICES.txt does not list: $($missing -join ', '). Add each with its licence (section 2), then build again." }

    # 3. the program
    foreach ($d in 'sayguard', 'web') {
        Copy-Item -LiteralPath (Join-Path $root $d) -Destination (Join-Path $stage $d) -Recurse
    }
    Get-ChildItem -LiteralPath $stage -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
    New-Item -ItemType Directory -Force (Join-Path $stage 'configs'), (Join-Path $stage 'scripts') | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'configs\product.yaml') -Destination (Join-Path $stage 'configs')
    Copy-Item -LiteralPath (Join-Path $root 'scripts\service.cmd') -Destination (Join-Path $stage 'scripts')
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'sayguard-service.xml') -Destination $stage
    # the licence (the installer shows it first) and the third-party notices, both installed next to the program
    Copy-Item -LiteralPath (Join-Path $root 'LICENSE') -Destination $stage
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'THIRD_PARTY_NOTICES.txt') -Destination $stage
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'driver\install_driver.ps1') -Destination $stage   # C7: the ASUS package is run through it; the package itself is not in the installer
    foreach ($f in 'prepare_data.ps1', 'firewall.ps1', 'wait_ready.ps1', 'install_hailort_wheel.ps1', 'reset_pin.ps1', 'precheck.ps1') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination $stage
    }

    # 4. our own models (the seed the install copies into %ProgramData%\SayGuard\models)
    $seed = Join-Path $stage 'models-seed'
    New-Item -ItemType Directory -Force $seed | Out-Null
    if (-not $Models -and $env:SAYGUARD_WORK) { $Models = Join-Path $env:SAYGUARD_WORK 'models' }
    $copied = @()
    if ($Models -and (Test-Path -LiteralPath $Models)) {
        foreach ($m in 'helmet_yolov8s.hef', 'helmet_probe.npz') {
            $p = Join-Path $Models $m
            if (Test-Path -LiteralPath $p) { Copy-Item -LiteralPath $p -Destination $seed; $copied += $m }
        }
    }
    if (-not $copied.Count) {
        Write-Host 'WARNING: no model files found (use -Models <folder>): the installed SayGuard starts, and its status page says the model is missing.'
    }

    # 5. FFmpeg (LGPL)
    $ffZip = Get-Verified $FfmpegUrl $FfmpegSha $FfmpegName $FfmpegZip
    $tmp = Join-Path $build 'ffmpeg-unzip'
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    Expand-Archive -LiteralPath $ffZip -DestinationPath $tmp -Force
    $inner = Get-ChildItem -LiteralPath $tmp -Directory | Select-Object -First 1
    $ffDest = Join-Path $stage 'ffmpeg'
    New-Item -ItemType Directory -Force $ffDest | Out-Null
    Copy-Item -LiteralPath (Join-Path $inner.FullName 'bin\ffmpeg.exe') -Destination $ffDest
    foreach ($lic in 'LICENSE.txt', 'COPYING.LGPLv2.1', 'COPYING.LGPLv3') {
        $lp = Join-Path $inner.FullName $lic
        if (Test-Path -LiteralPath $lp) { Copy-Item -LiteralPath $lp -Destination $ffDest }
    }
    Set-Content -LiteralPath (Join-Path $ffDest 'SOURCE.txt') -Encoding ascii -Value @(
        'ffmpeg.exe is FFmpeg, an LGPL build (no GPL components), unmodified.',
        "Build: $FfmpegName",
        "Source: $FfmpegSource",
        'FFmpeg is licensed under the GNU LGPL; see the licence files in this folder. You may replace ffmpeg.exe with',
        'another build of FFmpeg: SayGuard only runs it as a separate program.')
    Remove-Item -LiteralPath $tmp -Recurse -Force

    # 6. WinSW
    $winsw = Join-Path $stage 'sayguard-service.exe'
    if ($WinswExe) {
        & (Join-Path $PSScriptRoot 'fetch_winsw.ps1') -From $WinswExe -Dest $winsw
    } else {
        & (Join-Path $PSScriptRoot 'fetch_winsw.ps1') -Dest $winsw
    }
    if ($LASTEXITCODE -ne 0) { Fail 'WinSW could not be fetched and checked' }

    # the contents list (a PR comment shows it)
    $list = @("SayGuard $Version  built $(Get-Date -Format 'yyyy-MM-dd HH:mm')", '', 'Bundled Python packages:')
    $list += Get-ChildItem -LiteralPath $site -Directory -Filter '*.dist-info' | ForEach-Object { '  ' + ($_.Name -replace '\.dist-info$', '') }
    $list += '', 'Top level:'
    $list += Get-ChildItem -LiteralPath $stage | ForEach-Object { '  ' + $_.Name }
    $list += '', "Models seed: $(if ($copied.Count) { $copied -join ', ' } else { '(none)' })"
    Set-Content -LiteralPath (Join-Path $build 'contents.txt') -Encoding ascii -Value $list

    # 7. the setup program
    if ($SkipIscc) { Write-Host "Staged at $stage (-SkipIscc)."; exit 0 }
    if (-not $Iscc) {
        $cands = @($env:ISCC, (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'), (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
                   (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
        $Iscc = @($cands)[0]
    }
    if (-not $Iscc) { Fail 'ISCC.exe (Inno Setup 6) was not found: install it, or pass -Iscc <path>' }
    New-Item -ItemType Directory -Force $dist | Out-Null
    & $Iscc "/DAppVersion=$Version" "/DStageDir=$stage" "/O$dist" (Join-Path $PSScriptRoot 'sayguard.iss')
    if ($LASTEXITCODE -ne 0) { Fail "ISCC failed (exit $LASTEXITCODE)" }
    $out = Join-Path $dist "SayGuard_Setup_$Version.exe"
    if (-not (Test-Path -LiteralPath $out)) { Fail "ISCC finished but $out is not there" }
    Write-Host ("Built {0} ({1:N1} MB)" -f $out, ((Get-Item -LiteralPath $out).Length / 1MB))
    exit 0
} catch {
    Fail $_.Exception.Message
}

# Download the pinned WinSW (MIT) and check its SHA-256 (C2, #49).  The exe is not in git: run this at build
# time.  It saves WinSW as sayguard-service.exe, the name that makes WinSW read sayguard-service.xml next to it.
#   powershell -NoProfile -ExecutionPolicy Bypass -File installer\fetch_winsw.ps1 [-Dest <file>] [-From <file>]
# -From uses a WinSW-x64.exe you already downloaded (a build PC without internet) and still checks it.
# Exit code: 0 = the file is in place and its SHA-256 matches; 1 = anything else (nothing is left at -Dest).
# WinSW 2.12.0 is not code-signed, so the pinned SHA-256 is the only check; its size (18,243,033 bytes) is the
# size GitHub lists for the release asset.  To move to another version, change all three values below.
param(
    [string]$Dest = (Join-Path $PSScriptRoot 'winsw\sayguard-service.exe'),
    [string]$From = ''
)
$ErrorActionPreference = 'Stop'
$Version = '2.12.0'
$Asset   = 'WinSW-x64.exe'
$Sha256  = '05B82D46AD331CC16BDC00DE5C6332C1EF818DF8CEEFCD49C726553209B3A0DA'
$Url     = "https://github.com/winsw/winsw/releases/download/v$Version/$Asset"

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("winsw-" + [guid]::NewGuid().ToString('N') + '.exe')
try {
    if ($From) {
        Copy-Item -LiteralPath $From -Destination $tmp
    } else {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing
    }
    $got = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash
    if ($got -ne $Sha256) {
        Write-Error "WinSW $Version has SHA-256 $got, expected $Sha256. Nothing was saved."
    }
    $dir = Split-Path -Parent $Dest
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    Move-Item -LiteralPath $tmp -Destination $Dest -Force
    Write-Host "WinSW $Version saved as $Dest (SHA-256 $Sha256)"
} catch {
    [Console]::Error.WriteLine("fetch_winsw.ps1: $($_.Exception.Message)")
    exit 1
} finally {
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
}

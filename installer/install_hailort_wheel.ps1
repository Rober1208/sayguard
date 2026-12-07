<#
.SYNOPSIS
  Put HailoRT's Python wheel into the bundled Python, after the official MSI has installed HailoRT (C5, issue #50).

.DESCRIPTION
  powershell -NoProfile -ExecutionPolicy Bypass -File install_hailort_wheel.ps1 [-Python <folder of python.exe>]

  SayGuard does not hand out HailoRT's wheel: the official MSI installs it under <HailoRT>\python.  The bundled Python
  has no pip, and a wheel is a zip, so the cp312 win_amd64 one is unpacked into Lib\site-packages.
  (Only hailort-*: the folder also holds numpy wheels, which must not replace the bundled numpy.)  Without HailoRT
  there is nothing to do (exit 0): SayGuard starts and its status page says the driver is not installed.
  Exit code: 0 = done or nothing to do; 1 = a wheel was found and could not be installed.
#>
param(
    [string]$Python = (Join-Path $PSScriptRoot 'python'),
    [string]$HailoRoot = ''
)
$ErrorActionPreference = 'Stop'
try {
    if (-not $HailoRoot) {
        $HailoRoot = @((Join-Path $env:ProgramFiles 'HailoRT'), (Join-Path ${env:ProgramFiles(x86)} 'HailoRT')) |
            Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
    }
    if (-not $HailoRoot) { Write-Host 'HailoRT is not installed: no wheel to add.'; exit 0 }
    $wheel = Get-ChildItem -LiteralPath (Join-Path $HailoRoot 'python') -Filter 'hailort-*-cp312-*win_amd64.whl' -ErrorAction SilentlyContinue |
        Sort-Object Name | Select-Object -Last 1
    if (-not $wheel) { Write-Host "No cp312 win_amd64 wheel under $HailoRoot\python: nothing added."; exit 0 }
    $site = Join-Path $Python 'Lib\site-packages'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($wheel.FullName, $site + '.hailort-new')
    # replace an older copy of the same packages, then move the new one in
    $new = $site + '.hailort-new'
    foreach ($top in @(Get-ChildItem -LiteralPath $new)) {
        $dest = Join-Path $site $top.Name
        if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
        Move-Item -LiteralPath $top.FullName -Destination $dest
    }
    Remove-Item -LiteralPath $new -Recurse -Force
    Write-Host "Added $($wheel.Name) to the bundled Python."
    exit 0
} catch {
    [Console]::Error.WriteLine("install_hailort_wheel.ps1: $($_.Exception.Message)")
    if (Test-Path -LiteralPath ($site + '.hailort-new')) { Remove-Item -LiteralPath ($site + '.hailort-new') -Recurse -Force -ErrorAction SilentlyContinue }
    exit 1
}

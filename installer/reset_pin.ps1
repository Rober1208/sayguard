<#
.SYNOPSIS
  The "Reset SayGuard PIN" shortcut: asks for administrator rights, then runs `python -m sayguard reset-pin` (C5, #50).

.DESCRIPTION
  docs/INTERFACES.md section 4: reset-pin needs an administrator prompt on the SayGuard PC, and takes the installed
  product.yaml and the data folder.  It stops the SayGuard service while it works and starts it again.
  The shortcut runs this file with -File, so no path with a space has to be put inside a quoted command line.
#>
$app = $PSScriptRoot
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $q = [char]34
    Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ($q + $PSCommandPath + $q))
    exit 0
}
$data = Join-Path $env:ProgramData 'SayGuard'
& (Join-Path $app 'python\python.exe') -m sayguard reset-pin --config (Join-Path $app 'configs\product.yaml') --work $data
Write-Host ''
Read-Host 'Press Enter to close this window'

<#
.SYNOPSIS
  Add or remove the one inbound firewall rule of SayGuard (C5, issue #50).

.DESCRIPTION
  powershell -NoProfile -ExecutionPolicy Bypass -File firewall.ps1 add|remove

  docs/INTERFACES.md section 1, "Firewall": for the sayguard service only (so no other program can use it), local port
  TCP 8000, remote addresses LocalSubnet, profiles Private and Domain.  It needs the service SID type to be
  unrestricted, which scripts\service.cmd install sets.  Windows 11 treats a newly joined network as Public, where
  this rule does not apply; the status page tells the owner.  SayGuard itself never changes the firewall.
  Exit code: 0 = done; 1 = the rule could not be added or removed.
#>
param([Parameter(Mandatory = $true)][ValidateSet('add', 'remove')][string]$Action)
$ErrorActionPreference = 'Stop'
$name = 'SayGuard (LAN dashboard)'
try {
    Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if ($Action -eq 'add') {
        New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8000 `
            -RemoteAddress LocalSubnet -Profile Private, Domain -Service sayguard | Out-Null
        Write-Host "Firewall rule '$name' added."
    } else {
        Write-Host "Firewall rule '$name' removed (if it was there)."
    }
    exit 0
} catch {
    [Console]::Error.WriteLine("firewall.ps1: $($_.Exception.Message)")
    exit 1
}

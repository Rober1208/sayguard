<#
.SYNOPSIS
  Make %ProgramData%\SayGuard safe to hold what the service trusts, then copy our models in (C5, issue #50).

.DESCRIPTION
  powershell -NoProfile -ExecutionPolicy Bypass -File prepare_data.ps1 -Seed <models-seed folder> [-Data <folder>]

  docs/INTERFACES.md section 1, "Who can open the data folder": by default any user can create folders under
  %ProgramData%, so someone could create SayGuard\ first and plant a local.yaml, an API key hash or a weights file.
  So, on every install and upgrade:
    - an existing folder is kept only if every part of it is owned by Administrators or SYSTEM and nobody else can
      write to it (a folder SayGuard left behind passes); otherwise it is renamed to SayGuard.untrusted-<time> and
      the install starts with an empty one.  If the rename fails, this stops (exit 7): it never goes on with that folder.
    - a new folder is created with a call that fails if the folder already exists; then its owner is set to
      Administrators, inheritance is turned off and only SYSTEM and Administrators get full control; then it is checked
      to be still empty (if not, it is renamed aside and this stops).
    - only then are logs\, models\ and state-product\ made and the seed models copied into models\
      (a file already there is kept: an upgrade never overwrites the owner's own files).
  Exit code: 0 = done; 7 = the folder could not be made safe (the message says why); 2 = a wrong argument.
#>
param(
    [string]$Seed = '',
    [string]$Data = (Join-Path $env:ProgramData 'SayGuard')
)
$ErrorActionPreference = 'Stop'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'

function Fail([int]$code, [string]$text) {
    [Console]::Error.WriteLine("prepare_data.ps1: $text")
    exit $code
}

$trusted = 'S-1-5-32-544', 'S-1-5-18'    # Administrators, SYSTEM
$admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
$system = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
# Specific write rights, plus GENERIC_ALL (0x10000000) and GENERIC_WRITE (0x40000000), which an ACE can hold as is.
$writeRights = [long][Security.AccessControl.FileSystemRights]'Write, Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership'
$writeRights = $writeRights -bor 0x10000000L -bor 0x40000000L

function Test-AdminOnly($item) {
    # Not a link, owned by Administrators or SYSTEM, and nobody else may change it.
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    $acl = Get-Acl -LiteralPath $item.FullName
    if ($trusted -notcontains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) { return $false }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and (([long]$rule.FileSystemRights) -band $writeRights) -and
            $trusted -notcontains $rule.IdentityReference.Value) { return $false }
    }
    return $true
}

function Test-TreeTrusted([string]$dir) {
    # The folder itself first (a link or someone else's folder is not looked into), then everything in it.
    # Any error (an item Administrators may not read) means "not trusted".
    try {
        if (-not (Test-AdminOnly (Get-Item -LiteralPath $dir -Force))) { return $false }
        foreach ($i in @(Get-ChildItem -LiteralPath $dir -Force -Recurse)) {
            if (-not (Test-AdminOnly $i)) { return $false }
        }
        return $true
    } catch {
        return $false
    }
}

function Move-Aside([string]$why) {
    $aside = "$Data.untrusted-$stamp"
    Write-Host "$Data $why; renaming it to $aside."
    try { Rename-Item -LiteralPath $Data -NewName (Split-Path $aside -Leaf) }
    catch { Fail 7 "$Data $why and could not be renamed aside ($($_.Exception.Message)). Close what holds it, or remove it, and install again." }
}

function Lock-Folder {
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)          # no inheritance from %ProgramData%
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $none = [Security.AccessControl.PropagationFlags]::None
    foreach ($sid in $admins, $system) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', $inherit, $none, 'Allow')))
    }
    Set-Acl -LiteralPath $Data -AclObject $acl
}

try {
    if ($Seed -and -not (Test-Path -LiteralPath $Seed)) { Fail 2 "-Seed $Seed does not exist" }
    $link = $false
    if (Test-Path -LiteralPath $Data) {
        if (Test-TreeTrusted $Data) {
            Write-Host "$Data already belongs to Administrators and SYSTEM only; keeping it."
        } else {
            Move-Aside 'is not locked down (someone else owns or can change something in it)'
        }
    }
    if (-not (Test-Path -LiteralPath $Data)) {
        # New-Item without -Force fails when the folder exists: a folder that reappeared since the rename is not reused.
        try { New-Item -ItemType Directory -Path $Data | Out-Null }
        catch { Fail 7 "$Data could not be created ($($_.Exception.Message)); it may have been created by someone else just now. Install again." }
        try { Lock-Folder } catch { Fail 7 "could not set the owner and permissions of $Data ($($_.Exception.Message))" }
        if (@(Get-ChildItem -LiteralPath $Data -Force).Count) {
            Move-Aside 'was not empty right after it was created'
            Fail 7 "$Data was not empty right after it was created; it was renamed aside. Install again."
        }
    }
    foreach ($sub in 'logs', 'models', 'state-product') {
        New-Item -ItemType Directory -Force -Path (Join-Path $Data $sub) | Out-Null
    }
    if ($Seed) {
        foreach ($f in @(Get-ChildItem -LiteralPath $Seed -File)) {
            $dest = Join-Path (Join-Path $Data 'models') $f.Name
            if (-not (Test-Path -LiteralPath $dest)) { Copy-Item -LiteralPath $f.FullName -Destination $dest }
        }
    }
    Write-Host "$Data is ready."
    exit 0
} catch {
    Fail 7 $_.Exception.Message
}

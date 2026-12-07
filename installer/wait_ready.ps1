<#
.SYNOPSIS
  Wait until the SayGuard dashboard answers on 127.0.0.1:8000 (C5, issue #50).

.DESCRIPTION
  The first start loads for tens of seconds; the browser the installer opens at the end must not meet "refused".
  Exit code: 0 = it answered (HTTP 200); 1 = it did not within -Seconds (the installer opens the page anyway).
#>
param([int]$Seconds = 150, [string]$Url = 'http://127.0.0.1:8000/api/state')
$end = (Get-Date).AddSeconds($Seconds)
while ((Get-Date) -lt $end) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri $Url
        if ($r.StatusCode -eq 200) { Write-Host 'SayGuard answers.'; exit 0 }
    } catch { }
    Start-Sleep -Seconds 2
}
Write-Host "SayGuard did not answer within $Seconds s."
exit 1

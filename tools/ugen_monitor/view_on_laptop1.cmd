@echo off
rem Run ON LAPTOP 1: starts the compute monitor on laptop 2 over SSH (laptop 2's admin account, so the CPU split works)
rem and shows it here at http://127.0.0.1:8090/ through an SSH tunnel.  Close this window to stop the monitor.
rem Needs an SSH host entry "laptop2-wifi" on laptop 1 (account and key).  Laptop 2's address is read from
rem laptop2_address.txt next to this file (one line): that file stays on the laptops and is never committed.
rem Options are passed on, e.g.  view_on_laptop1.cmd --show-chip   (needs the captain's OK, see README.md)
rem --replace stops a copy left running on laptop 2 (e.g. after a dropped Wi-Fi link) before starting.
set L2=
if exist "%~dp0laptop2_address.txt" set /p L2=<"%~dp0laptop2_address.txt"
if "%L2%"=="" (
  echo Put laptop 2's address in "%~dp0laptop2_address.txt" ^(one line^), then run this again.
  pause
  exit /b 1
)
title SayGuard compute monitor (laptop 2 via SSH)
rem open the page once the monitor answers through the tunnel (up to 90 s), not after a fixed wait
start "" /b powershell -NoProfile -Command "[Net.WebRequest]::DefaultWebProxy=$null; $ok=$false; for($i=0; $i -lt 90 -and -not $ok; $i++){ try { $null=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 http://127.0.0.1:8090/snapshot; $ok=$true } catch { Start-Sleep 1 } }; if($ok){ Start-Process http://127.0.0.1:8090/ }"
ssh -o HostName=%L2% -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -L 8090:127.0.0.1:8090 laptop2-wifi "\"C:\Program Files\SayGuard\python\python.exe\" \"C:\Program Files\SayGuard\monitor\monitor.py\" --no-browser --exit-on-eof --replace %*"
pause

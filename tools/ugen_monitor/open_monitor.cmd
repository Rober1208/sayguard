@echo off
rem SayGuard compute monitor ON LAPTOP 2, as the signed-in user: no administrator rights and no UAC prompt with a
rem SayGuard that has /api/compute (lead, 12/4).  Opens http://127.0.0.1:8090/ in this laptop's browser.
rem --show-chip also shows how busy the UGen300 is with SayGuard's jobs (measured: the captain decides who sees it).
rem Close this window to stop the monitor.  Read-only: it never opens the UGen300 and changes nothing.
title SayGuard compute monitor
"C:\Program Files\SayGuard\python\python.exe" "%~dp0monitor.py" --replace --show-chip %*
pause

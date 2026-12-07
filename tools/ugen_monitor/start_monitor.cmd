@echo off
rem SayGuard compute monitor, run ON LAPTOP 2.  Opens http://127.0.0.1:8090/ there.
rem Asks for administrator rights (SayGuard runs as a service: needed to find it and split its CPU by task).
rem Read-only: it never touches the UGen300.  Stops a copy that is already running, then starts.
rem Options are passed on, e.g.  start_monitor.cmd --show-rate   (needs the captain's OK, see README.md)
rem Note: a monitor page open in Edge on laptop 2 is counted in the "Dashboard rendering" row.  Better: view it from
rem laptop 1 with view_on_laptop1.cmd.
rem fltmc works only as administrator (and, unlike "net session", does not need the Server service)
fltmc >nul 2>&1
if errorlevel 1 (
  if "%~1"=="--elevated" goto run
  if "%~1"=="" (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '--elevated' -Verb RunAs"
  ) else (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '--elevated %*' -Verb RunAs"
  )
  exit /b
)
:run
rem shift /1 keeps %0 (a plain shift would move "--elevated" into %0 and break %~dp0)
if "%~1"=="--elevated" shift /1
title SayGuard compute monitor
"C:\Program Files\SayGuard\python\python.exe" "%~dp0monitor.py" --replace %1 %2 %3 %4 %5 %6
pause

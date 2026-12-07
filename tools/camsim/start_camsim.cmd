@echo off
rem Demo laptop 1 (C16, #46): double-click to start mediamtx, the 8 camera streams and the streaming screen.
rem Closing the window, or the Stop all button, stops everything.  Steps and settings: docs\DEMO_LAPTOPS.md ("Laptop 1").
setlocal EnableExtensions
cd /d "%~dp0\..\.."
rem the demo settings live in tools\camsim\camsim.env.cmd (copy camsim.env.cmd.example); without it the defaults are used
if exist "%~dp0camsim.env.cmd" call "%~dp0camsim.env.cmd"
if not defined CAMSIM_PYTHON set "CAMSIM_PYTHON=pythonw.exe"
rem start: this window closes at once; the program runs on without a console (pythonw) and ends when its window is closed
start "" "%CAMSIM_PYTHON%" tools\camsim\camsim.py %CAMSIM_ARGS%
exit /b 0

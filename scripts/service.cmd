@echo off
rem Manage the SayGuard Windows service (C2).  Run it from an administrator prompt.
rem   service.cmd install | start | stop | restart | status | uninstall
rem The service is run by WinSW: sayguard-service.exe (WinSW, renamed) and sayguard-service.xml sit in the
rem program folder, one level above scripts\.  installer\fetch_winsw.ps1 gets the exe at build time.
rem Only WinSW registers the service, with no fallback: python.exe is not a service program, and a bare
rem "python" path would run as LocalSystem whatever python.exe is first on the PATH.
setlocal EnableExtensions
cd /d "%~dp0\.."

rem quoted: a folder name may hold '&' (e.g. R&D), which would otherwise end the command
set "SERVICE_NAME=sayguard"
set "WINSW=%CD%\sayguard-service.exe"
set "XML=%CD%\sayguard-service.xml"

if /i "%~1"=="install" goto do_install
if /i "%~1"=="uninstall" goto do_uninstall
if /i "%~1"=="start" goto do_start
if /i "%~1"=="stop" goto do_stop
if /i "%~1"=="restart" goto do_restart
if /i "%~1"=="status" goto do_status

echo Usage: service.cmd install ^| start ^| stop ^| restart ^| status ^| uninstall
echo   install    register SayGuard as a Windows service (starts at boot, no window)
echo   start      start the service
echo   stop       stop the service and wait until it has ended
echo   restart    stop, then start
echo   status     show the service state
echo   uninstall  stop and remove the service
exit /b 0

:do_install
echo [SayGuard] Registering the service %SERVICE_NAME%...
if exist "%WINSW%" goto have_winsw
1>&2 echo [SayGuard] ERROR: "%WINSW%" is missing, so the service was not registered.
exit /b 1
:have_winsw
if exist "%XML%" goto have_xml
1>&2 echo [SayGuard] ERROR: "%XML%" is missing, so the service was not registered.
exit /b 1
:have_xml
"%WINSW%" install
if errorlevel 1 exit /b 1
rem The firewall rule for the service (C5) needs this: Windows applies a service-scoped rule only to a service
rem whose SID type is unrestricted (docs/INTERFACES.md section 1).
sc.exe sidtype %SERVICE_NAME% unrestricted
if errorlevel 1 (
    1>&2 echo [SayGuard] ERROR: could not set the service SID type; removing the service again.
    "%WINSW%" uninstall
    exit /b 1
)
exit /b 0

:do_uninstall
echo [SayGuard] Removing the service %SERVICE_NAME%...
call :stop_wait
if errorlevel 1 exit /b 1
if exist "%WINSW%" goto uninstall_winsw
sc.exe delete %SERVICE_NAME%
exit /b %ERRORLEVEL%
:uninstall_winsw
"%WINSW%" uninstall
exit /b %ERRORLEVEL%

:do_start
echo [SayGuard] Starting the service...
set /a start_tries=0
:start_try
sc.exe start %SERVICE_NAME%
set "rc=%ERRORLEVEL%"
if "%rc%"=="1056" exit /b 0
if "%rc%"=="1053" goto start_slow
exit /b %rc%
:start_slow
rem 1053: the service did not answer the start request in 30 s.  Right after an install Windows is still scanning the
rem new files, and the first start can take that long; Windows then ends the service, and the next start works.
set /a start_tries+=1
if %start_tries% geq 3 exit /b 1053
echo [SayGuard] The service did not answer in 30 s; trying again...
goto start_try

:do_stop
echo [SayGuard] Stopping the service...
call :stop_wait
exit /b %ERRORLEVEL%

:do_restart
echo [SayGuard] Restarting the service...
call :stop_wait
if errorlevel 1 exit /b 1
sc.exe start %SERVICE_NAME%
exit /b %ERRORLEVEL%

:do_status
sc.exe query %SERVICE_NAME%
exit /b %ERRORLEVEL%

rem Ask the service to stop, then wait until it has ended (STATE 1).  A stop lets SayGuard finish a chip run and
rem release the chip, so it can take a while: the service gives it 90 s, this waits 100 s.  sc.exe answers 1060
rem (no such service) and 1062 (not started): then there is nothing to wait for.  0 = stopped, 1 = it did not stop.
rem The state is read by its number: sc.exe's words are translated on a localized Windows.
:stop_wait
sc.exe stop %SERVICE_NAME% >nul 2>nul
if "%ERRORLEVEL%"=="1060" exit /b 0
if "%ERRORLEVEL%"=="1062" exit /b 0
set /a tries=0
:stop_poll
sc.exe query %SERVICE_NAME% 2>nul | findstr /r /c:"STATE *: 1 " >nul
if not errorlevel 1 exit /b 0
sc.exe query %SERVICE_NAME% >nul 2>nul
if errorlevel 1 exit /b 0
set /a tries+=1
if %tries% geq 100 goto stop_timeout
ping -n 2 127.0.0.1 >nul
goto stop_poll
:stop_timeout
1>&2 echo [SayGuard] ERROR: the service did not stop within 100 s.
exit /b 1

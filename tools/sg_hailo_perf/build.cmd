@echo off
rem Build sg_hailo_perf.dll on laptop 2 (VS 2019 C++ tools, HailoRT 5.3.2 SDK).  Release, /MD like libhailort.
setlocal
call "C:\Program Files (x86)\Microsoft Visual Studio\2019\Community\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 (
  echo vcvars64 failed
  exit /b 1
)
cd /d "%~dp0"
cl /nologo /LD /MD /O2 /EHsc /std:c++17 /DNDEBUG /W3 /I "C:\Program Files\HailoRT\include" sg_hailo_perf.cpp /link "C:\Program Files\HailoRT\lib\libhailort.lib" /OUT:sg_hailo_perf.dll
if errorlevel 1 exit /b 1
dumpbin /nologo /exports sg_hailo_perf.dll | findstr /i "sg_perf"
dumpbin /nologo /dependents sg_hailo_perf.dll | findstr /i ".dll"
exit /b 0

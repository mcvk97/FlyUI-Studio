@echo off
rem ============================================================
rem  FlyUI Studio v0.2 (source build) - full 3D launcher
rem  Double-click to open. No install, no packaging needed.
rem  ASCII-only content on purpose: cmd.exe reads .bat with the
rem  active code page, Chinese text here turns into garbage.
rem ============================================================
setlocal
cd /d "%~dp0"

set "PY=%~dp0runtime\python39\python.exe"
set "APP=%~dp0src\v0.2\flyui\main.py"

if not exist "%PY%" (
    echo [ERROR] Python runtime not found:
    echo         %PY%
    echo.
    pause
    exit /b 1
)
if not exist "%APP%" (
    echo [ERROR] Source entry not found:
    echo         %APP%
    echo.
    pause
    exit /b 1
)

rem start /min: the console stays in the taskbar minimized instead of
rem covering the app window. Closing the app closes this console too.
start "" /min "%PY%" "%APP%" %*
exit /b 0

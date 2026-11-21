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

rem Use pythonw.exe when available: no console window at all, so nothing
rem sits in the taskbar and -- more importantly -- the GUI does NOT inherit
rem STARTUPINFO "show minimized" (that made the app open collapsed into the
rem taskbar every time). Logs still go to %LOCALAPPDATA%\FlyUI Studio\logs.
set "PYW=%~dp0runtime\python39\pythonw.exe"
if exist "%PYW%" (
    start "" "%PYW%" "%APP%" %*
    exit /b 0
)
rem Fallback: no pythonw in this runtime, so minimise the CONSOLE (otherwise a
rem black cmd window sits on top of the UI). The main window itself is forced
rem back to a normal, focused state in main.py -- that is what fixes the
rem "app opens minimised" symptom.
start "" /min "%PY%" "%APP%" %*
exit /b 0

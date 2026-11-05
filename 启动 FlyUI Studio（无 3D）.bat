@echo off
rem ============================================================
rem  FlyUI Studio v0.2 - launcher without 3D viewport
rem  Use this on remote desktop / machines without a usable GPU.
rem ============================================================
setlocal
cd /d "%~dp0"

set "PY=%~dp0runtime\python39\python.exe"
set "APP=%~dp0src\v0.2\flyui\main.py"

if not exist "%PY%" (
    echo [ERROR] Python runtime not found: %PY%
    pause
    exit /b 1
)

start "" /min "%PY%" "%APP%" --no-3d
exit /b 0

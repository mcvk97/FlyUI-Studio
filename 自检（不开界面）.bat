@echo off
rem ============================================================
rem  FlyUI Studio v0.2 - self check (no GUI)
rem  Runs 33 built-in checks and keeps the window open so you
rem  can read the result.
rem ============================================================
setlocal
cd /d "%~dp0"

set "PY=%~dp0runtime\python39\python.exe"
set "APP=%~dp0src\v0.2\flyui\main.py"

chcp 65001 >nul 2>nul
"%PY%" "%APP%" --selftest
echo.
pause

@echo off
rem Starts the app from source: python run.py (uses exe\.venv if it exists, else python on PATH)
setlocal
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"

if not exist "%PY%" set "PY=python"

cd /d "%ROOT%"
"%PY%" run.py %*
if errorlevel 1 pause
endlocal

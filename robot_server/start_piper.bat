@echo off
rem ================================================================
rem  Starts PIPER (run_piper.py) and restarts it if it ever stops.
rem  Started automatically at Windows log-in by install_autostart.ps1,
rem  or double-click it to start PIPER by hand.
rem  Output goes to logs\piper_<date>.log in this folder.
rem ================================================================

rem Work in the folder this file is in (so .env and models\ are found)
cd /d "%~dp0"

rem Use this project's Python environment if there is one
set "PY=python"
if exist "venv\Scripts\python.exe"     set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe"    set "PY=.venv\Scripts\python.exe"
if exist "..\venv\Scripts\python.exe"  set "PY=..\venv\Scripts\python.exe"
if exist "..\.venv\Scripts\python.exe" set "PY=..\.venv\Scripts\python.exe"

if not exist logs mkdir logs

:run
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "TODAY=%%d"
set "LOG=logs\piper_%TODAY%.log"
echo.>> "%LOG%"
echo ===== PIPER starting %date% %time% using %PY% =====>> "%LOG%"

rem -u: write each line to the log straight away
"%PY%" -u run_piper.py >> "%LOG%" 2>&1

echo ===== PIPER stopped (exit code %errorlevel%) %date% %time% - restarting in 10 s =====>> "%LOG%"
timeout /t 10 /nobreak >nul
goto run

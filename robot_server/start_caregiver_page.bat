@echo off
rem ================================================================
rem  Opens the PIPER caregiver page (schedule, medicine timings,
rem  notes) without starting PIPER itself. Double-click to run.
rem  When PIPER is running, the page is already open: this just
rem  opens it in the browser.
rem ================================================================

cd /d "%~dp0"

set "PY=python"
if exist "venv\Scripts\python.exe"     set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe"    set "PY=.venv\Scripts\python.exe"
if exist "..\venv\Scripts\python.exe"  set "PY=..\venv\Scripts\python.exe"
if exist "..\.venv\Scripts\python.exe" set "PY=..\.venv\Scripts\python.exe"

rem Open the browser a moment after the page starts
start "" /b cmd /c "timeout /t 3 /nobreak >nul & start http://localhost:5050"

"%PY%" caregiver_page.py
echo.
echo The caregiver page has stopped. Press any key to close this window.
pause >nul

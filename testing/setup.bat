@echo off
rem Run once. Makes a small Python folder just for testing and copies the Gemini key.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv || python -m venv .venv
if not exist ".venv\Scripts\python.exe" (
  echo Python was not found. Install Python 3.12 from python.org, then run this again.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q paho-mqtt google-genai python-dotenv requests flask
if errorlevel 1 (
  echo The install failed. Check the internet, then run this again.
  pause
  exit /b 1
)
if exist "..\robot_server\.env" goto done
set "OLD=%USERPROFILE%\OneDrive\Documents\GitHub\Dementia-Assistive-Robot-Piper"
if exist "%OLD%\robot_server\.env" goto copykey
echo.
echo Drag your normal PIPER project folder into this window, then press Enter.
set /p "OLD=Folder: "
set OLD=%OLD:"=%
if not exist "%OLD%\robot_server\.env" (
  echo No robot_server\.env was found there. Copy it by hand into this project's robot_server folder.
  pause
  exit /b 1
)
:copykey
copy "%OLD%\robot_server\.env" "..\robot_server\.env" >nul
:done
echo.
echo Setup is finished. Now double-click run_tests.bat
pause

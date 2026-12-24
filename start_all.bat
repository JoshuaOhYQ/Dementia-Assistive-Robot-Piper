@echo off
rem ================================================================
rem  Starts the whole PIPER brain on this laptop, one window each:
rem    1. Mosquitto broker   (house board + fall board connect here)
rem    2. server.py          (smart home, fall response, rules)
rem    3. run_piper.py       (microphone, speech, memory, speaker)
rem  Start the BigDong hotspot and join it with this laptop first.
rem  Stop: close the three windows.
rem ================================================================
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

rem ---- Where PIPER's voice comes out:
rem        local = this laptop's speakers (robot amplifier broken, 24 Dec)
rem        esp32 = the robot's own speaker (change back once it is repaired)
set SPEAKER_SOURCE=local

rem ---- Demo timing: stove warning after 30 s unattended, off after 60 s.
rem      For real use delete these two lines (15 and 20 minutes) and set
rem      STOVE_LOCAL_CUTOFF_S = 1260 in the house board sketch.
set PIPER_STOVE_WARN_S=30
set PIPER_STOVE_CUTOFF_S=60

rem ---- 1. broker: exactly ONE, and it must accept the ESP32 boards
netstat -an | findstr /C:"0.0.0.0:1883 " >nul
if %errorlevel%==0 (
  echo Broker is already running - using it.
  goto brain
)
netstat -an | findstr /C:"127.0.0.1:1883 " | findstr LISTENING >nul
if %errorlevel%==0 (
  echo.
  echo  A Mosquitto broker is running that only accepts this laptop,
  echo  so the ESP32 boards cannot connect. Open PowerShell as
  echo  Administrator, run:   net stop mosquitto
  echo  and then start this file again.
  echo.
  pause
  exit /b 1
)
start "PIPER 1 - broker" /D "%~dp0piper-smart-home" "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto.conf -v
timeout /t 3 /nobreak >nul

:brain
start "PIPER 2 - smart home and falls" /D "%~dp0piper-smart-home\backend" cmd /k ""%PY%" -u server.py"
timeout /t 6 /nobreak >nul
start "PIPER 3 - voice" /D "%~dp0robot_server" cmd /k ""%PY%" -u run_piper.py"
echo.
echo  Three windows opened. When window 2 is ready, this page shows
echo  which boards are online:  http://localhost:5000/api/health
echo.
timeout /t 8 >nul

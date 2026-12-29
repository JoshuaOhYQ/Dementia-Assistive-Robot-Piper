@echo off
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Run setup.bat first.
  pause
  exit /b 1
)
:menu
set "N="
echo.
echo  PIPER TESTS
echo  -----------------------------------------------------------
echo   0  Automatic checks    broker on (b), house board off
echo.
echo   MEMORY (needs internet)
echo   6  Remembering facts
echo   7  Changing facts
echo   8  Caregiver changes
echo   9  Things PIPER was never told
echo.
echo   SMART HOME (needs internet, broker and house board)
echo   b  Start the broker (Mosquitto)
echo   s  Start the pretend house (only when the real board is OFF)
echo   1  Accuracy of commands
echo   1b Accuracy without Gemini (keywords)
echo   v  Many ways to say it (open, close, all lights...)
echo   vk The same without Gemini (keywords)
echo   2  Speed
echo   3  Stove safety
echo   3w Stove warning only (5 trials, left alone)
echo   4  House board unplugged
echo   5  100 orders in a row
echo.
echo   r  Open the results folder              q  Quit
echo  -----------------------------------------------------------
set /p "N=Type one and press Enter: "
if "%N%"=="0" "%PY%" auto_tests.py
if "%N%"=="1" "%PY%" smart_home_test.py commands
if /i "%N%"=="1b" "%PY%" smart_home_test.py commands --llm keywords --delay 0
if /i "%N%"=="v" "%PY%" smart_home_test.py vocab
if /i "%N%"=="vk" "%PY%" smart_home_test.py vocab --llm keywords --delay 0
if "%N%"=="2" "%PY%" smart_home_test.py speed
if "%N%"=="3" "%PY%" smart_home_test.py stove
if /i "%N%"=="3w" "%PY%" smart_home_test.py stove --alone --trials 5
if "%N%"=="4" "%PY%" smart_home_test.py unplug
if "%N%"=="5" "%PY%" smart_home_test.py many
if "%N%"=="6" "%PY%" memory_test.py remember
if "%N%"=="7" "%PY%" memory_test.py change
if "%N%"=="8" "%PY%" memory_test.py caregiver
if "%N%"=="9" "%PY%" memory_test.py unknown
if /i "%N%"=="b" call :broker
if /i "%N%"=="s" start "PIPER pretend house - keep open" /D "%~dp0..\piper-smart-home\sim" "%PY%" virtual_house.py
if /i "%N%"=="r" (
  if not exist results mkdir results
  start "" results
)
if /i "%N%"=="q" exit /b 0
goto menu

:broker
netstat -an | findstr /C:"0.0.0.0:1883 " >nul
if %errorlevel%==0 (
  echo The broker is already running.
  exit /b 0
)
netstat -an | findstr /C:"127.0.0.1:1883 " | findstr LISTENING >nul
if %errorlevel%==0 (
  echo A broker is running that the board cannot reach. Open PowerShell as
  echo Administrator, type:  net stop mosquitto   and then choose b again.
  exit /b 1
)
start "PIPER broker" /D "%~dp0..\piper-smart-home" "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto.conf -v
exit /b 0

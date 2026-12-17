@echo off
rem Double-click once: the caregiver page will then run by itself, hidden,
rem every time you sign in to Windows - even when PIPER is not running.
rem Windows asks for administrator permission (needed for the firewall rule
rem that lets a phone on the same Wi-Fi open the page).

cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
    if "%~1"=="" (powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs") else (powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs")
    exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_caregiver_page.ps1" %*
echo.
echo Press any key to close this window and open the page.
pause >nul
start http://localhost:5050

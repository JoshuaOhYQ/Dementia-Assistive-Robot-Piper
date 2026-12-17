@echo off
rem Publishes the caregiver website and its security rules to Firebase.
rem Needs Node.js (nodejs.org). The first time, a browser opens to sign in.
cd /d "%~dp0"
call npx --yes firebase-tools@latest login
call npx --yes firebase-tools@latest deploy --only hosting,firestore:rules
echo.
echo If it says "Deploy complete", the website address is shown above (Hosting URL).
pause

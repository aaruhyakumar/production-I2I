@echo off
title Ink2Insights Local Development Server
echo ========================================================
echo   Starting Ink2Insights Local Server (SQLite Mode)
echo ========================================================
echo.

set APP_ENV=development
set DATABASE_BACKEND=sqlite
set PORT=5000
set DEMO_MODE=1

echo Server running at: http://localhost:5000/
echo Network access at: http://127.0.0.1:5000/
echo.

if exist "C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe" (
    "C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe" reverse tcp:5000 tcp:5000 >nul 2>&1
    echo [ADB] Forwarded port 5000 to connected Android devices.
)

.venv\Scripts\python.exe backend\app.py
pause

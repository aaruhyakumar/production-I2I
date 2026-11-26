@echo off
title Ink2Insights Staging Server
echo ========================================================
echo   Starting Ink2Insights Staging Server (Supabase Staging)
echo ========================================================
echo.

set APP_ENV=staging
set PORT=5001
set DEMO_MODE=0

echo Server running at: http://localhost:5001/
echo Environment: %APP_ENV%
echo.

if exist "C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe" (
    "C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe" reverse tcp:5001 tcp:5001 >nul 2>&1
    echo [ADB] Forwarded port 5001 to connected Android devices.
)

if exist ".venv\Scripts\python.exe" (
    .venv\Scripts\python.exe backend\app.py
) else (
    python backend\app.py
)
pause

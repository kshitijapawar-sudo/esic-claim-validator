@echo off
title ESIC Claim Validator Launcher
echo ============================================================
echo   ESIC Claim Validator - React + FastAPI Starter
echo ============================================================
echo.

cd /d "%~dp0"

echo 1. Launching FastAPI Backend on http://localhost:8000 in a new window...
if exist "backend\venv\Scripts\python.exe" (
    start "FastAPI Backend" cmd /c "cd backend && venv\Scripts\python.exe main.py"
) else (
    start "FastAPI Backend" cmd /c "cd backend && python main.py"
)

echo 2. Launching Vite React Frontend on http://localhost:5173...
echo.
npm run dev

if errorlevel 1 (
    echo.
    echo Frontend server stopped.
    pause
)

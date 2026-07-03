@echo off
title ESIC Claim Validator
echo ============================================================
echo   ESIC Claim Validator
echo   Starting Flask server on http://localhost:5000
echo ============================================================
echo.

cd /d "%~dp0backend"

rem Check if Flask is installed
python -c "import flask" 2>NUL
if errorlevel 1 (
    echo Installing Flask...
    pip install flask
)

echo Starting server...
echo.
echo Open your browser at: http://localhost:5000
echo.
echo Default login:
echo   Username: admin
echo   Password: admin123
echo.
echo Press Ctrl+C to stop the server.
echo.
python flask_app.py

if errorlevel 1 (
    echo.
    echo Server stopped with an error.
    pause
)

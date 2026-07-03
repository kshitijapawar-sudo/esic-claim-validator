@echo off
setlocal EnableDelayedExpansion

echo ============================================================
echo   ESIC Claim Validator — Uninstall and Wipe
echo ============================================================
echo.
echo  WARNING: This will PERMANENTLY DELETE all data including:
echo    - All validated claims and verdicts
echo    - All batch processing results
echo    - All audit logs
echo    - All exported Excel files
echo    - The application itself
echo.
echo  This action CANNOT be undone.
echo.

set /p CONFIRM=Type DESTROY and press Enter to proceed (or Ctrl+C to cancel): 
if /i NOT "!CONFIRM!"=="DESTROY" (
    echo Cancelled. Nothing was deleted.
    pause
    exit /b 1
)

echo.
echo Step 1: Stopping ESIC Validator processes...
taskkill /F /IM "python.exe" /FI "WINDOWTITLE eq ESIC*" 2>NUL
taskkill /F /IM "uvicorn.exe" 2>NUL
taskkill /F /IM "flask.exe" 2>NUL
taskkill /F /IM "node.exe" 2>NUL
for /f "tokens=5" %%p in ('netstat -aon 2^>NUL ^| find ":5000" ^| find "LISTENING"') do (
    taskkill /F /PID %%p 2>NUL
)
for /f "tokens=5" %%p in ('netstat -aon 2^>NUL ^| find ":8000" ^| find "LISTENING"') do (
    taskkill /F /PID %%p 2>NUL
)
for /f "tokens=5" %%p in ('netstat -aon 2^>NUL ^| find ":5173" ^| find "LISTENING"') do (
    taskkill /F /PID %%p 2>NUL
)
timeout /t 2 /nobreak >NUL

echo Step 2: Wiping database...
set DB_PATH=%~dp0backend\esic_validator.db
if exist "!DB_PATH!" (
    del /F /Q "!DB_PATH!"
    echo   Deleted: !DB_PATH!
) else (
    set DB_PATH=%~dp0esic_validator.db
    if exist "!DB_PATH!" (
        del /F /Q "!DB_PATH!"
        echo   Deleted: !DB_PATH!
    ) else (
        echo   Database not found - skipping.
    )
)

echo Step 3: Removing exports...
if exist "%~dp0backend\exports" (
    del /F /Q "%~dp0backend\exports\*.xlsx" 2>NUL
    echo   Deleted exports directory contents.
)
if exist "%~dp0exports" (
    del /F /Q "%~dp0exports\*.xlsx" 2>NUL
)

echo Step 4: Removing archive data...
if exist "%~dp0backend\data\output\archive" (
    del /F /Q "%~dp0backend\data\output\archive\*.json" 2>NUL
    echo   Deleted archived claim files.
)

echo Step 5: Removing LOCALAPPDATA data...
set LOCAL_DATA=%LOCALAPPDATA%\ESICValidator
if exist "!LOCAL_DATA!" (
    rd /S /Q "!LOCAL_DATA!"
    echo   Deleted: !LOCAL_DATA!
)

echo Step 6: Removing Desktop shortcut...
set SHORTCUT="%USERPROFILE%\Desktop\ESIC Claim Validator.lnk"
if exist !SHORTCUT! (
    del /F /Q !SHORTCUT!
    echo   Removed Desktop shortcut.
)

echo Step 7: Removing application directory...
set APP_DIR=%~dp0
echo   Application directory: !APP_DIR!

rem Use a temp batch file to delete the folder after we exit
set TEMP_DEL=%TEMP%\esic_wipe_%RANDOM%.bat
echo @echo off > "!TEMP_DEL!"
echo timeout /t 2 /nobreak ^>NUL >> "!TEMP_DEL!"
echo rd /S /Q "!APP_DIR!" >> "!TEMP_DEL!"
echo del /F /Q "%%~f0" >> "!TEMP_DEL!"
start /min "" cmd /c "!TEMP_DEL!"

echo.
echo ============================================================
echo   DONE. ESIC Claim Validator has been fully uninstalled.
echo   All data has been permanently deleted.
echo ============================================================
echo.
timeout /t 3 /nobreak >NUL
exit /b 0

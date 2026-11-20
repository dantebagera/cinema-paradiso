@echo off
setlocal
cd /d "%~dp0"
set "PROJECT_ROOT=%CD%"
echo Starting Cinema Paradiso...
echo Press Ctrl+C to stop the server
echo.

set "CREATE_CP_VENV="
if not exist ".venv\Scripts\python.exe" set "CREATE_CP_VENV=1"
if not exist ".venv\Lib\site-packages\pip\__main__.py" set "CREATE_CP_VENV=1"
if defined CREATE_CP_VENV (
    echo Creating Python virtual environment...
    py -3 "tools\prepare_startup.py" --ensure-venv
    if errorlevel 1 python "tools\prepare_startup.py" --ensure-venv
    if errorlevel 1 (
        echo Failed to create Python virtual environment. Install Python 3.10+ and try again.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" "tools\prepare_startup.py"
if errorlevel 1 (
    echo Startup preparation failed. See the error above.
    pause
    exit /b 1
)

echo.
echo Stopping any old Cinema Paradiso backend from this folder...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\stop_stale_backend.ps1" -ProjectRoot "%PROJECT_ROOT%" -Port 5000
if errorlevel 1 (
    echo Failed to stop the old backend on port 5000.
    pause
    exit /b 1
)

echo.
echo Launching Flask backend at http://localhost:5000 ...
start "" powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0tools\cp_window.ps1" -Action Launch -ProjectRoot "%PROJECT_ROOT%" -Port 5000
".venv\Scripts\python.exe" app.py
set APP_EXIT=%ERRORLEVEL%
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\cp_window.ps1" -Action Close -ProjectRoot "%PROJECT_ROOT%" -Port 5000 >nul 2>nul
if "%APP_EXIT%"=="75" (
    echo Restarting Cinema Paradiso in a new command window...
    start "Cinema Paradiso" "%ComSpec%" /d /c call "%~f0" --restart
    exit /b 0
)
if not "%APP_EXIT%"=="0" (
    echo Flask stopped with exit code %APP_EXIT%.
    pause
    exit /b %APP_EXIT%
)
exit /b 0

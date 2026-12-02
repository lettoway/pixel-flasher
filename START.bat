@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Pixel Flasher - Control Panel

if not exist "%~dp0vendor" mkdir "%~dp0vendor"
if not exist "%~dp0images" mkdir "%~dp0images"

:menu
cls
echo ============================================================
echo            Pixel Flasher  -  Control Panel
echo ============================================================
echo.
echo   For normal flashing, just choose 1 (runs everything in order).
echo.
echo   1. One-click flash (check Python - update images - start server - open browser)
echo   2. Update local images only (interactive: asks y/n for AI/new device)
echo   3. Start web server only
echo   4. Install / check Python
echo   5. Set up weekly auto-update (scheduled task)
echo   6. Command-line Wizard (flash/unlock/verify/lock, no browser)
echo   0. Exit
echo.
set /p c=Enter number and press Enter: 
if "%c%"=="1" goto allinone
if "%c%"=="2" goto update
if "%c%"=="3" goto serve
if "%c%"=="4" goto py
if "%c%"=="5" goto task
if "%c%"=="6" goto wizard
if "%c%"=="0" exit
goto menu

:detectpy
REM Verify Python actually RUNS (not just exists). Avoids the fake
REM Windows Store python alias that exists but does nothing.
set "PYCMD="
python --version >nul 2>nul && set "PYCMD=python"
if not defined PYCMD ( py --version >nul 2>nul && set "PYCMD=py" )
exit /b

:allinone
call :detectpy
if not defined PYCMD (
    echo [!] Python not found. Launching installer helper...
    call "%~dp0install_python.bat"
    echo After install, CLOSE this window and reopen so PATH takes effect, then choose 1.
    pause
    goto menu
)
echo.
echo === Step 1/2: Update local images (first run may take a while) ===
%PYCMD% update_images.py
echo.
echo === Step 2/2: Start server and open browser ===
echo Starting server in a new window. Do NOT close that new window.
start "PixelFlasher-Server" cmd /k "cd /d "%~dp0" && %PYCMD% server.py"
echo Waiting for server...
timeout /t 2 >nul
start "" "http://localhost:8000"
echo.
echo Browser opened at http://localhost:8000
echo If it shows "cannot connect", wait a few seconds and refresh.
echo (Put phone in Fastboot mode, plug USB, then operate on the web page.)
pause
goto menu

:update
call :detectpy
if not defined PYCMD ( echo Python not found. Choose 4 first. & pause & goto menu )
%PYCMD% update_images.py
pause
goto menu

:serve
call :detectpy
if not defined PYCMD ( echo Python not found. Choose 4 first. & pause & goto menu )
start "PixelFlasher-Server" cmd /k "cd /d "%~dp0" && %PYCMD% server.py"
timeout /t 2 >nul
start "" "http://localhost:8000"
echo Server started in a new window. Browser opened at http://localhost:8000
echo Close that new window to stop the server.
pause
goto menu

:py
call "%~dp0install_python.bat"
goto menu

:task
call "%~dp0schedule.bat"
goto menu

:wizard
call :detectpy
if not defined PYCMD ( echo Python not found. Choose 4 first. & pause & goto menu )
%PYCMD% wizard.py
goto menu

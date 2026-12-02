@echo off
cd /d "%~dp0"
echo ============================================
echo   Install / check Python 3
echo ============================================
echo.

set "PYOK="
python -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYOK=python"
if not defined PYOK ( py -3 -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYOK=py -3" )

if defined PYOK (
    echo [OK] Working Python 3.8+ found:
    %PYOK% --version
    echo.
    pause
    goto :eof
)

echo [!] No WORKING Python 3.8+ found.
echo     Note: Windows may have a fake "python" that does nothing
echo     (the Microsoft Store alias). You need the real Python.
echo.

where winget >nul 2>nul
if %errorlevel%==0 (
    echo winget detected (Microsoft official package manager).
    echo Command: winget install -e --id Python.Python.3.12
    choice /C YN /M "Install Python 3.12 via winget now"
    if errorlevel 2 goto manual
    winget install -e --id Python.Python.3.12
    echo.
    echo Done. CLOSE and REOPEN the window so PATH takes effect, then retry.
    pause
    goto :eof
)

:manual
echo.
echo Opening the official download page:
echo   https://www.python.org/downloads/
echo IMPORTANT on the installer:
echo   1) CHECK "Add python.exe to PATH" at the bottom.
echo   2) If "python" still does nothing after install, go to:
echo      Settings - Apps - Advanced app settings - App execution aliases,
echo      and turn OFF python.exe / python3.exe, then reinstall.
echo.
pause
start "" "https://www.python.org/downloads/"
pause

@echo off
cd /d "%~dp0"
if exist "PixelFlasher.exe" (
    start "" "PixelFlasher.exe"
    goto :eof
)

echo ============================================
echo   Pixel Flasher - Local Web Server
echo ============================================
echo.
set "PYCMD="
python -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYCMD=python"
if not defined PYCMD ( py -3 -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYCMD=py -3" )
if not defined PYCMD (
    echo [Tip] No working Python 3.8+ found. Run install_python.bat or build PixelFlasher.exe.
    pause
    goto :eof
)
%PYCMD% main.py
if errorlevel 1 (
    echo.
    echo [!] Server exited with an error. Check the message above.
    pause
)

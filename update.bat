@echo off
cd /d "%~dp0"
echo ============================================
echo   Update local image repo (GrapheneOS + stock)
echo ============================================
echo.
set "PYCMD="
python --version >nul 2>nul && set "PYCMD=python"
if not defined PYCMD ( py --version >nul 2>nul && set "PYCMD=py" )
if not defined PYCMD (
    echo [Tip] No working Python found. Run install_python.bat first.
    pause
    goto :eof
)
%PYCMD% update_images.py
pause

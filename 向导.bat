@echo off
cd /d "%~dp0"
title Pixel Flash Wizard
echo ============================================
echo   Pixel Flash Wizard (command-line)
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
%PYCMD% wizard.py
pause

@echo off
cd /d "%~dp0"
if exist "PixelFlasher.exe" (
    "PixelFlasher.exe" --schedule
    goto :eof
)

set "PYCMD="
python -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYCMD=python"
if not defined PYCMD ( py -3 -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYCMD=py -3" )
if not defined PYCMD ( echo No working Python 3.8+ found. Run install_python.bat first. & pause & goto :eof )
%PYCMD% main.py --schedule

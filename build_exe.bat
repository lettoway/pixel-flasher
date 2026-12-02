@echo off
cd /d "%~dp0"
echo ============================================
echo   Build Standalone PixelFlasher.exe
echo ============================================
echo.

set "PYCMD="
python -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYCMD=python"
if not defined PYCMD ( py -3 -c "import sys; assert sys.version_info >= (3,8)" >nul 2>nul && set "PYCMD=py -3" )
if not defined PYCMD (
    echo [FAIL] No working Python 3.8+ found. Run install_python.bat first.
    pause
    goto :eof
)

echo [1/4] Preparing isolated build venv...
if not exist ".venv_build" (
    %PYCMD% -m venv .venv_build
)
call ".venv_build\Scripts\activate.bat"

echo [2/4] Installing / checking PyInstaller...
python -m pip install --upgrade pip pyinstaller >nul
if errorlevel 1 (
    echo [FAIL] Failed to install PyInstaller. Check network connection.
    pause
    goto :eof
)

echo [3/4] Compiling PixelFlasher.exe...
pyinstaller --clean --noconfirm PixelFlasher.spec
if errorlevel 1 (
    echo [FAIL] PyInstaller build failed.
    pause
    goto :eof
)

echo [4/4] Generating SHA-256 manifest & release bundle...
python -c "import hashlib, pathlib; p=pathlib.Path('dist/PixelFlasher.exe'); h=hashlib.sha256(p.read_bytes()).hexdigest(); pathlib.Path('dist/PixelFlasher.exe.sha256').write_text(f'{h}  PixelFlasher.exe\n', encoding='utf-8'); print('SHA-256:', h)"
copy /Y "README.md" "dist\README.md" >nul

echo.
echo ============================================
echo   [OK] Build succeeded!
echo   Output: dist\PixelFlasher.exe
echo   Hash:   dist\PixelFlasher.exe.sha256
echo ============================================
pause

@echo off
title Build WinController FIFA 22 (.exe)
echo ====================================================
echo   Building WinController_FIFA22.exe (Standalone)
echo ====================================================
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.9+ not found. Download from https://python.org
    pause
    exit /b 1
)

python -m pip install --upgrade pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name WinController_FIFA22 win_controller.py

if exist "dist\WinController_FIFA22.exe" (
    echo.
    echo [SUCCESS] Built: dist\WinController_FIFA22.exe
    explorer dist
) else (
    echo [ERROR] Build failed.
)
pause

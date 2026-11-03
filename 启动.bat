@echo off
chcp 65001 >nul
cd /d "%~dp0"
python main.py
if errorlevel 1 (
    echo.
    echo [ERROR] Python exited with code %errorlevel%
    echo Please check:
    echo   1. python --version works
    echo   2. pip install -r requirements.txt
    echo.
    pause
)

@echo off
chcp 65001 >nul
title 本機訊息
cd /d "%~dp0"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=%ProgramFiles%\Python312\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -c "import segno" 2>nul || "%PY%" -m pip install segno==1.6.6
"%PY%" app.py
echo.
echo 程式已結束。
pause

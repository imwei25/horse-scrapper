@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Auto-install on first run if .venv is missing
if not exist ".venv\Scripts\python.exe" (
  echo .venv not found, running install.bat first ...
  call install.bat
  if not exist ".venv\Scripts\python.exe" exit /b 1
)

echo Starting Tellgen LitPusher ...
".venv\Scripts\python.exe" server.py
if errorlevel 1 pause

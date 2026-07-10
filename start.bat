@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Auto-install on first run if .venv is missing
if not exist ".venv\Scripts\python.exe" (
  echo .venv not found, running install.bat first ...
  call install.bat
  if not exist ".venv\Scripts\python.exe" exit /b 1
)

rem Kill any old server still holding port 8760, so we never connect to a stale version
echo Freeing port 8760 (stopping old server if any) ...
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":8760" ^| findstr "LISTENING"') do (
  taskkill /F /PID %%P >nul 2>&1
)

echo Starting Niuma LitPusher ...
".venv\Scripts\python.exe" server.py
if errorlevel 1 pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==================================================
echo    Tellgen LitPusher  -  install (create .venv)
echo ==================================================

set "PY="
set "PYARG="

rem 1) Python launcher (py -3)
where py >nul 2>&1 && ( py -3 -c "import sys" >nul 2>&1 && ( set "PY=py" & set "PYARG=-3" ) )

rem 2) python / python3 on PATH, skipping the Microsoft Store placeholder stub
if not defined PY for /f "delims=" %%P in ('where python 2^>nul') do (
  echo %%P| find /i "WindowsApps" >nul || if not defined PY set "PY=%%P"
)
if not defined PY for /f "delims=" %%P in ('where python3 2^>nul') do (
  echo %%P| find /i "WindowsApps" >nul || if not defined PY set "PY=%%P"
)

rem 3) common install locations
if not defined PY for %%D in (
  "%LocalAppData%\Programs\Python\Python313\python.exe"
  "%LocalAppData%\Programs\Python\Python312\python.exe"
  "%LocalAppData%\Programs\Python\Python311\python.exe"
  "%LocalAppData%\Programs\Python\Python310\python.exe"
  "%UserProfile%\anaconda3\python.exe"
  "%UserProfile%\miniconda3\python.exe"
  "%ProgramData%\anaconda3\python.exe"
  "C:\Python313\python.exe"
  "C:\Python312\python.exe"
  "C:\Python311\python.exe"
) do if not defined PY if exist "%%~D" set "PY=%%~D"

if not defined PY (
  echo [ERROR] No usable Python 3 found.
  echo   Install Python 3 from https://www.python.org/downloads/  ^(check "Add to PATH"^),
  echo   or run this script from an "Anaconda Prompt" where python is on PATH.
  pause
  exit /b 1
)
echo Using Python: %PY% %PYARG%

if exist ".venv\Scripts\python.exe" (
  echo .venv already exists, skip creating.
) else (
  echo Creating virtual environment .venv ...
  "%PY%" %PYARG% -m venv .venv
  if errorlevel 1 ( echo [ERROR] failed to create .venv & pause & exit /b 1 )
)

rem This project uses only the Python standard library; requirements is empty by design.
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
if exist requirements.txt ".venv\Scripts\python.exe" -m pip install -r requirements.txt

echo.
echo [DONE] Installed. Double-click start.bat to run.
pause

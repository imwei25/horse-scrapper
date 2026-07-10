@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 lit-search 文献检索服务...

rem 依次尝试找到可用的真实 Python（跳过微软商店占位 stub）
set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  for %%P in (python.exe) do if not "%%~$PATH:P"=="" (
    echo %%~$PATH:P | find /i "WindowsApps" >nul || set "PY=python"
  )
)
if not defined PY if exist "D:\projects\scientific-discover\.venv\Scripts\python.exe" set "PY=D:\projects\scientific-discover\.venv\Scripts\python.exe"

if not defined PY (
  echo.
  echo 没找到可用的 Python。请安装 Python 3 后重试
  echo   下载: https://www.python.org/downloads/  安装时勾选 "Add to PATH"
  pause
  exit /b 1
)

echo 使用 Python: %PY%
%PY% server.py
if errorlevel 1 pause

@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo 请先运行首次安装.cmd
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m community_butler.memory_docker
set "rc=%errorlevel%"
pause
exit /b %rc%

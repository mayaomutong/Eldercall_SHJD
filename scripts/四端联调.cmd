@echo off
cd /d "%~dp0.." || exit /b 1
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "run_butler.py" demo
) else if exist "dist\v0.1.4\CommunityButler\CommunityButler.exe" (
    start "" "dist\v0.1.4\CommunityButler\CommunityButler.exe" demo
) else if exist "dist\CommunityButler\CommunityButler.exe" (
    start "" "dist\CommunityButler\CommunityButler.exe" demo
) else (
    echo Please run scripts\install.ps1 first.
    pause
)

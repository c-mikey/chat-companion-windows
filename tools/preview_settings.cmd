@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\pythonw.exe" (
    echo Please prepare the project virtual environment first.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "tools\preview_settings.py" --page 2

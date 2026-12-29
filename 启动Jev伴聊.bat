@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" goto runw
if exist ".venv\Scripts\python.exe" goto runp
echo [ERROR] .venv not found. Please run: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
pause
exit /b 1
:runw
start "" ".venv\Scripts\pythonw.exe" "main.py"
exit /b 0
:runp
".venv\Scripts\python.exe" "main.py"
pause

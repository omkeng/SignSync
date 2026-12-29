@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo SignSync runtime is missing. See README.md.
  pause
  exit /b 1
)
start "SignSync" ".venv\Scripts\pythonw.exe" "app.py"

@echo off
rem Bandi Gasa PC launcher (Windows)
rem Requires Python 3.10+ from https://www.python.org/downloads/
rem (check "Add python.exe to PATH" during install)
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw bandi_pc.py
) else (
    echo Python not found. Install Python 3.10+ from https://www.python.org/downloads/
    echo and make sure "Add python.exe to PATH" is checked.
    pause
)

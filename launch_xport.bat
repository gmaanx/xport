@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [Xport] Creating local Python virtual environment...
    where py >nul 2>&1 && (py -3 -m venv .venv) || (python -m venv .venv)
    if errorlevel 1 (
        echo [Xport] Python 3.10+ is required. Install Python from https://python.org and try again.
        pause
        exit /b 1
    )
    echo [Xport] Installing dependencies...
    .venv\Scripts\pip.exe install -r requirements.txt
    echo [Xport] Ensuring Playwright Chromium browser is installed...
    .venv\Scripts\playwright.exe install chromium
)

echo [Xport] Launching Xport – X Bookmark Exporter...
.venv\Scripts\python.exe run.py
pause

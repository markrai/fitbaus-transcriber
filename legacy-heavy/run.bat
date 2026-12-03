@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Virtual environment not found. Run setup.ps1 first. 1>&2
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0app.py" %*
exit /b %errorlevel%

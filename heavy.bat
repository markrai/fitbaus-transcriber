@echo off
setlocal DisableDelayedExpansion
set "root=%~dp0"
set "runtime=%FITBAUS_HEAVY_PYTHON%"
if defined runtime goto launch
if exist "%root%..\fitbaus-heavy-transcriber\.venv\Scripts\python.exe" set "runtime=%root%..\fitbaus-heavy-transcriber\.venv\Scripts\python.exe"
if defined runtime goto launch
if exist "%root%legacy-heavy\.venv\Scripts\python.exe" set "runtime=%root%legacy-heavy\.venv\Scripts\python.exe"
if defined runtime goto launch
if exist "%root%.venv\Scripts\python.exe" set "runtime=%root%.venv\Scripts\python.exe"
if defined runtime goto launch
echo GPU virtual environment not found. Run powershell -File legacy-heavy\setup.ps1 or set FITBAUS_HEAVY_PYTHON to an existing Python 3.12 executable. 1>&2
exit /b 1

:launch
if not exist "%runtime%" (
    echo Configured GPU Python executable not found. Check FITBAUS_HEAVY_PYTHON. 1>&2
    exit /b 1
)
"%runtime%" -B "%root%scripts\launch-heavy.py" %*
exit /b %errorlevel%

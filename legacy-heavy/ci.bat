@echo off
setlocal
where py >nul 2>&1
if errorlevel 1 goto fallback
py -3.12 -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>&1
if errorlevel 1 goto fallback
py -3.12 "%~dp0ci.py" %*
set "result=%errorlevel%"
goto finish

:fallback
python "%~dp0ci.py" %*
set "result=%errorlevel%"

:finish
if "%FITBAUS_CI_TOC_SUPPRESS%"=="1" exit /b %result%
powershell.exe -NoProfile -NonInteractive -Command "[Console]::WriteLine('TOC: ' + [DateTime]::Now.ToString('M/d/yyyy - h:mm tt', [Globalization.CultureInfo]::InvariantCulture))"
exit /b %result%

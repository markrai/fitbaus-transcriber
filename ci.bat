@echo off
setlocal
where wsl.exe >nul 2>&1
if errorlevel 1 (
    echo WSL2 is required to run the Linux CI pipeline. 1>&2
    set "result=1"
    goto finish
)
pushd "%~dp0" || (
    set "result=1"
    goto finish
)
wsl.exe env FITBAUS_CI_TOC_SUPPRESS=1 bash ./ci.sh %*
set "result=%errorlevel%"
popd

:finish
powershell.exe -NoProfile -NonInteractive -Command "[Console]::WriteLine('TOC: ' + [DateTime]::Now.ToString('M/d/yyyy - h:mm tt', [Globalization.CultureInfo]::InvariantCulture))"
exit /b %result%

@echo off
setlocal
where wsl.exe >nul 2>&1
if errorlevel 1 (
    echo WSL2 is required to run the Linux CI pipeline. 1>&2
    exit /b 1
)
pushd "%~dp0" || exit /b 1
wsl.exe bash ./ci.sh %*
set "result=%errorlevel%"
popd
exit /b %result%

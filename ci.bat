@echo off
setlocal
set "outer_suppress=%FITBAUS_CI_TOC_SUPPRESS%"
set "FITBAUS_CI_TOC_SUPPRESS=1"
set "mode=%~1"
if not "%~2"=="" goto invalid
if not defined mode set "mode=all"
if /i "%mode%"=="--help" goto help
if /i "%mode%"=="-h" goto help
if /i "%mode%"=="full" goto full
if /i "%mode%"=="workbench" goto core
if /i "%mode%"=="core" goto core
if /i "%mode%"=="stem" goto native
if /i "%mode%"=="renderer" goto native
if /i "%mode%"=="all" goto production
if /i "%mode%"=="tests" goto production
if /i "%mode%"=="container" goto production
goto invalid

:core
set "mode=core"
:native
call "%~dp0legacy-heavy\ci.bat" %mode%
set "result=%errorlevel%"
goto finish

:production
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
wsl.exe env FITBAUS_CI_TOC_SUPPRESS=1 bash ./ci.sh %mode%
set "result=%errorlevel%"
popd
goto finish

:full
set "result=0"
set "interrupted="
echo === CI full qualification ===
for %%S in (tests container workbench stem renderer) do call :stage %%S
if defined interrupted set "result=%interrupted%"
goto finish

:stage
if defined interrupted exit /b 0
call "%~f0" %1
set "stage_result=%errorlevel%"
if "%stage_result%"=="0" (
    echo PASS  %1
) else (
    echo FAIL  %1 ^(%stage_result%^)
    set "result=1"
)
if "%stage_result%"=="130" set "interrupted=130"
if "%stage_result%"=="143" set "interrupted=143"
exit /b 0

:help
call :usage
set "result=0"
goto finish

:invalid
call :usage 1>&2
set "result=2"
goto finish

:usage
echo Usage: ci.bat [all^|tests^|container^|workbench^|core^|stem^|renderer^|full]
echo   all: Production tests and container ^(default^)
echo   tests, container: Linux production checks via WSL2
echo   workbench, core, stem, renderer: Native Windows Python checks
echo   full: All five suites
exit /b 0

:finish
if "%outer_suppress%"=="1" exit /b %result%
powershell.exe -NoProfile -NonInteractive -Command "$code = [int]$env:result; if ($code -eq 0) { $status = 'PASS'; $color = 'Green' } else { $status = 'FAIL'; $color = 'Red' }; $line = 'RESULT: ' + $status + ' (exit code ' + $code + ')'; if ([Console]::IsOutputRedirected -or $env:NO_COLOR -or $env:TERM -eq 'dumb') { [Console]::WriteLine($line) } else { Write-Host $line -ForegroundColor $color }; [Console]::WriteLine('TOC: ' + [DateTime]::Now.ToString('M/d/yyyy - h:mm tt', [Globalization.CultureInfo]::InvariantCulture))"
exit /b %result%

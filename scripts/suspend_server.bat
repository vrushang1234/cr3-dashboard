@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" goto noenv
".venv\Scripts\python.exe" -m backend.tools.suspend_server %*
set "CR3_RC=%ERRORLEVEL%"
goto finish
:noenv
echo Run scripts\setup.bat first.
set "CR3_RC=1"
:finish
if not "%CR3_RC%"=="0" (
    echo Exit code %CR3_RC%.
    if not "%CR3_NO_PAUSE%"=="1" pause
)
endlocal & exit /b %CR3_RC%

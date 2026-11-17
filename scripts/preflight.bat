@echo off
setlocal
cd /d "%~dp0.."
where py >nul 2>nul
if errorlevel 1 goto nopython
py -3.14 -c "pass" >nul 2>nul
if errorlevel 1 goto nopython
py -3.14 -m backend.tools.preflight %*
set "CR3_RC=%ERRORLEVEL%"
goto finish
:nopython
echo Python 3.14 was not found. Install it from python.org for your own account.
set "CR3_RC=3"
:finish
if not "%CR3_RC%"=="0" (
    echo Exit code %CR3_RC%.
    if not "%CR3_NO_PAUSE%"=="1" pause
)
endlocal & exit /b %CR3_RC%

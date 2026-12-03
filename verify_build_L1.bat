@echo off
set ROOT=%~dp0
if "%ROOT:~-1%"=="\" set ROOT=%ROOT:~0,-1%
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
cd /d "%ROOT%\frontend"
call npm run build > "%ROOT%\logs\audit_L1_build2_out.txt" 2>&1
set BUILD_EXIT=%ERRORLEVEL%
cd /d "%ROOT%"
>> "%ROOT%\logs\audit_fix_L1_out.txt" echo BUILD_RETRY_EXIT=%BUILD_EXIT%
echo BUILD_EXIT=%BUILD_EXIT%
echo Output: %ROOT%\logs\audit_L1_build2_out.txt
pause

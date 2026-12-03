@echo off
set ROOT=%~dp0
if "%ROOT:~-1%"=="\" set ROOT=%ROOT:~0,-1%
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
if not exist "%ROOT%\reports\security" mkdir "%ROOT%\reports\security"
set OUT=%ROOT%\logs\l2a_out.txt

> "%OUT%" echo ===== L2A vitest chain upgrade =====
>> "%OUT%" echo started at %date% %time%

cd /d "%ROOT%\frontend"
call npm install -D vitest@^4 @vitest/coverage-v8@^4 vite@^7 --no-fund > "%ROOT%\logs\l2a_install_out.txt" 2>&1
>> "%OUT%" echo INSTALL_EXIT=%ERRORLEVEL%

call npx vitest run > "%ROOT%\logs\l2a_vitest_out.txt" 2>&1
>> "%OUT%" echo VITEST_EXIT=%ERRORLEVEL%

call npm run build > "%ROOT%\logs\l2a_build_out.txt" 2>&1
>> "%OUT%" echo BUILD_EXIT=%ERRORLEVEL%

call npm audit --json > "%ROOT%\reports\security\npm_audit_after_L2A.json" 2>&1
>> "%OUT%" echo AUDIT_AFTER_EXIT=%ERRORLEVEL%

cd /d "%ROOT%"
>> "%OUT%" echo finished at %date% %time%
echo Done. Output: %OUT%
pause

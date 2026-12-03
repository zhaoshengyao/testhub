@echo off
set ROOT=%~dp0
if "%ROOT:~-1%"=="\" set ROOT=%ROOT:~0,-1%
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
if not exist "%ROOT%\reports\security" mkdir "%ROOT%\reports\security"
set OUT=%ROOT%\logs\audit_fix_L1_out.txt

> "%OUT%" echo ===== npm audit fix L1 =====
>> "%OUT%" echo started at %date% %time%

cd /d "%ROOT%\frontend"
call npm audit fix --no-fund >> "%OUT%" 2>&1
>> "%OUT%" echo AUDIT_FIX_EXIT=%ERRORLEVEL%

call npm run build >> "%ROOT%\logs\audit_L1_build_out.txt" 2>&1
>> "%OUT%" echo BUILD_EXIT=%ERRORLEVEL%

call npx vitest run >> "%ROOT%\logs\audit_L1_vitest_out.txt" 2>&1
>> "%OUT%" echo VITEST_EXIT=%ERRORLEVEL%

call npm audit --json > "%ROOT%\reports\security\npm_audit_after_L1.json" 2>&1
>> "%OUT%" echo AUDIT_AFTER_EXIT=%ERRORLEVEL%

cd /d "%ROOT%"
>> "%OUT%" echo finished at %date% %time%
echo Done. Output: %OUT%
pause

@echo off
set ROOT=%~dp0
if "%ROOT:~-1%"=="\" set ROOT=%ROOT:~0,-1%
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
if not exist "%ROOT%\reports\security" mkdir "%ROOT%\reports\security"
set OUT=%ROOT%\logs\l2b_out.txt

> "%OUT%" echo ===== L2B runtime deps upgrade =====
>> "%OUT%" echo started at %date% %time%

cd /d "%ROOT%\frontend"
call npm uninstall vue-echarts --no-fund > "%ROOT%\logs\l2b_uninstall_out.txt" 2>&1
>> "%OUT%" echo UNINSTALL_EXIT=%ERRORLEVEL%

call npm install echarts@^6 vue-i18n@^11 --no-fund > "%ROOT%\logs\l2b_install_out.txt" 2>&1
>> "%OUT%" echo INSTALL_EXIT=%ERRORLEVEL%

call npm audit fix --no-fund > "%ROOT%\logs\l2b_auditfix_out.txt" 2>&1
>> "%OUT%" echo AUDIT_FIX_EXIT=%ERRORLEVEL%

call npx vitest run > "%ROOT%\logs\l2b_vitest_out.txt" 2>&1
>> "%OUT%" echo VITEST_EXIT=%ERRORLEVEL%

call npm run build > "%ROOT%\logs\l2b_build_out.txt" 2>&1
>> "%OUT%" echo BUILD_EXIT=%ERRORLEVEL%

call npm audit --json > "%ROOT%\reports\security\npm_audit_after_L2B.json" 2>&1
>> "%OUT%" echo AUDIT_AFTER_EXIT=%ERRORLEVEL%

cd /d "%ROOT%"
>> "%OUT%" echo finished at %date% %time%
echo Done. Output: %OUT%
pause

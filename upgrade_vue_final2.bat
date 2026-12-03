@echo off
set ROOT=%~dp0
set ROOT=%ROOT:~0,-1%
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
set LOG1=%ROOT%\logs\vue_final2_install_out.txt
set LOG2=%ROOT%\logs\vue_final2_auditfix_out.txt
set LOG3=%ROOT%\logs\vue_final2_audit_out.txt
set LOG4=%ROOT%\logs\vue_final2_vitest_out.txt
set LOG5=%ROOT%\logs\vue_final2_build_out.txt

> "%LOG1%" echo ===== vue final round 2 =====
>> "%LOG1%" echo started at %date% %time%
cd /d "%ROOT%\frontend"
call npm install vue@^3.5.42 --no-audit --no-fund >> "%LOG1%" 2>&1
>> "%LOG1%" echo NPM_INSTALL_EXIT=%ERRORLEVEL%

call npm audit fix >> "%LOG2%" 2>&1
>> "%LOG2%" echo AUDIT_FIX_EXIT=%ERRORLEVEL%

call npm audit --json > "%ROOT%\reports\security\npm_audit_final2.json" 2> "%LOG3%"
>> "%LOG3%" echo NPM_AUDIT_EXIT=%ERRORLEVEL%

call npx vitest run > "%LOG4%" 2>&1
>> "%LOG4%" echo VITEST_EXIT=%ERRORLEVEL%

call npm run build > "%LOG5%" 2>&1
>> "%LOG5%" echo BUILD_EXIT=%ERRORLEVEL%

>> "%LOG1%" echo finished at %date% %time%
echo.
echo Done. Check logs\vue_final2_install_out.txt
pause

@echo off
set ROOT=%~dp0
set ROOT=%ROOT:~0,-1%
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
set LOG1=%ROOT%\logs\vue_final_install_out.txt
set LOG2=%ROOT%\logs\vue_final_audit_out.txt
set LOG3=%ROOT%\logs\vue_final_vitest_out.txt
set LOG4=%ROOT%\logs\vue_final_build_out.txt

> "%LOG1%" echo ===== vue final upgrade =====
>> "%LOG1%" echo started at %date% %time%
cd /d "%ROOT%\frontend"
call npm install vue@^3.5.32 --no-audit --no-fund >> "%LOG1%" 2>&1
>> "%LOG1%" echo NPM_INSTALL_EXIT=%ERRORLEVEL%

call npm audit --json > "%ROOT%\reports\security\npm_audit_final.json" 2> "%LOG2%"
>> "%LOG2%" echo NPM_AUDIT_EXIT=%ERRORLEVEL%

call npx vitest run > "%LOG3%" 2>&1
>> "%LOG3%" echo VITEST_EXIT=%ERRORLEVEL%

call npm run build > "%LOG4%" 2>&1
>> "%LOG4%" echo BUILD_EXIT=%ERRORLEVEL%

>> "%LOG1%" echo finished at %date% %time%
echo.
echo Done. Check logs\vue_final_install_out.txt (NPM_INSTALL_EXIT)
pause

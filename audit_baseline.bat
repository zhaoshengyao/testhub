@echo off
chcp 65001 >nul
setlocal
cd /d %~dp0
if not exist logs mkdir logs
if not exist reports mkdir reports
if not exist reports\security mkdir reports\security
set ROOT=%~dp0
set OUT=%ROOT%logs\audit_baseline_out.txt
set JSON=%ROOT%reports\security\npm_audit_baseline.json

> "%OUT%" echo ===== npm audit baseline =====
>> "%OUT%" echo started at %date% %time%

cd frontend
call npm install --no-audit --no-fund
>> "%OUT%" echo NPM_INSTALL_EXIT=%ERRORLEVEL%

call npm audit --json > "%JSON%" 2>&1
>> "%OUT%" echo NPM_AUDIT_EXIT=%ERRORLEVEL%

cd ..
>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. Output: logs\audit_baseline_out.txt
echo JSON: reports\security\npm_audit_baseline.json
pause

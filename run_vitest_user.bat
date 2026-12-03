@echo off
cd /d %~dp0frontend
if not exist ..\logs mkdir ..\logs
set OUT=..\logs\vitest_user_out.txt
> "%OUT%" echo ===== vitest run tests/stores/user.test.js =====
>> "%OUT%" echo started at %date% %time%
call npx vitest run tests/stores/user.test.js >> "%OUT%" 2>&1
>> "%OUT%" echo VITEST_EXIT=%ERRORLEVEL%
>> "%OUT%" echo finished at %date% %time%
echo Done. Output: logs\vitest_user_out.txt
pause

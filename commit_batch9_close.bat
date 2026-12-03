@echo off
chcp 65001 >nul
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch9_close_out.txt

> "%OUT%" echo ===== batch9 P2-8 close =====
>> "%OUT%" echo started at %date% %time%

rmdir /s /q frontend\src\views\app-automation
>> "%OUT%" echo RMDIR_EXIT=%ERRORLEVEL%

git add -A frontend/src/views docs
>> "%OUT%" echo ADD_EXIT=%ERRORLEVEL%

git commit -F logs/commit_msg_batch9_close.txt
>> "%OUT%" echo COMMIT_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -4 >> "%OUT%" 2>&1
>> "%OUT%" echo --- status after ---
git status -sb >> "%OUT%" 2>&1

>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. Output written to %CD%\logs\batch9_close_out.txt
pause

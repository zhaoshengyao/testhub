@echo off
chcp 65001 >nul
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch8_close_out.txt

> "%OUT%" echo ===== batch8 close commit =====
>> "%OUT%" echo started at %date% %time%
>> "%OUT%" echo --- git status before ---
git status -sb >> "%OUT%" 2>&1

git add docs
>> "%OUT%" echo ADD_DOCS_EXIT=%ERRORLEVEL%

git commit -F logs/commit_msg_batch8_close.txt
>> "%OUT%" echo COMMIT_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -6 >> "%OUT%" 2>&1
>> "%OUT%" echo --- status after ---
git status -sb >> "%OUT%" 2>&1

>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. Output written to %CD%\logs\batch8_close_out.txt
pause

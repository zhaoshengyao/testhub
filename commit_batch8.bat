@echo off
chcp 65001 >nul
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch8_commit_out.txt

> "%OUT%" echo ===== batch8 commit =====
>> "%OUT%" echo started at %date% %time%

git add deploy
>> "%OUT%" echo ADD1_EXIT=%ERRORLEVEL%

git add commit_batch8.bat
>> "%OUT%" echo ADD2_EXIT=%ERRORLEVEL%

git commit -F logs/commit_msg_batch8_1.txt
>> "%OUT%" echo COMMIT1_EXIT=%ERRORLEVEL%

git add docs
>> "%OUT%" echo ADD3_EXIT=%ERRORLEVEL%

git commit -F logs/commit_msg_batch8_2.txt
>> "%OUT%" echo COMMIT2_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -5 >> "%OUT%" 2>&1

>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. Output written to %CD%\logs\batch8_commit_out.txt
pause

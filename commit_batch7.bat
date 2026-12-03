@echo off
chcp 65001 >nul
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch7_commit_out.txt

> "%OUT%" echo ===== batch7 commit =====
>> "%OUT%" echo started at %date% %time%

git add apps/ui_automation/self_heal.py apps/ui_automation/test_executor.py apps/ui_automation/selenium_engine.py apps/ui_automation/tests_self_heal.py
>> "%OUT%" echo ADD1_EXIT=%ERRORLEVEL%

git add "docs/TestHub项目交接文档_2026-11-30.md"
>> "%OUT%" echo ADD2_EXIT=%ERRORLEVEL%

git commit -F logs/commit_msg_batch7_1.txt
>> "%OUT%" echo COMMIT1_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -5 >> "%OUT%" 2>&1

>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. Output written to %CD%\logs\batch7_commit_out.txt
pause

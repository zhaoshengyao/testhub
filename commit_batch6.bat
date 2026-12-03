@echo off
chcp 65001 >nul
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch6_commit_out.txt
> "%OUT%" echo ===== batch6 commit =====
>> "%OUT%" echo started at %date% %time%

git add run_vitest_all.bat run_vitest_user.bat dump_vitest.bat scripts/read_mixed_encoding.py
>> "%OUT%" echo ADD1_EXIT=%ERRORLEVEL%
git commit -F logs\commit_msg_batch6_1.txt >> "%OUT%" 2>&1
>> "%OUT%" echo COMMIT1_EXIT=%ERRORLEVEL%

git add apps/pipeline/management/commands/pipeline_acceptance_metrics.py apps/pipeline/tests_business_cases.py
>> "%OUT%" echo ADD2_EXIT=%ERRORLEVEL%
git commit -F logs\commit_msg_batch6_2.txt >> "%OUT%" 2>&1
>> "%OUT%" echo COMMIT2_EXIT=%ERRORLEVEL%

git add docs/TestHub项目交接文档_2026-11-30.md
>> "%OUT%" echo ADD3_EXIT=%ERRORLEVEL%
git commit -F logs\commit_msg_batch6_3.txt >> "%OUT%" 2>&1
>> "%OUT%" echo COMMIT3_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -6 >> "%OUT%" 2>&1
>> "%OUT%" echo finished at %date% %time%
echo Done. See logs\batch6_commit_out.txt
pause

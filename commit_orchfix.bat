@echo off
chcp 65001 >nul
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\orchfix_commit_out.txt

> "%OUT%" echo ===== orchfix commit =====
>> "%OUT%" echo started at %date% %time%

git add apps/automation_flow/services.py apps/automation_flow/views.py apps/automation_flow/serializers.py apps/automation_flow/tests/test_flow.py apps/pipeline/services.py apps/pipeline/tests.py
>> "%OUT%" echo ADD1_EXIT=%ERRORLEVEL%

git add frontend/src/views/testcases/TestCaseList.vue frontend/src/views/automation-flow/FlowStartDialog.vue frontend/src/views/projects/ProjectDetail.vue frontend/src/views/projects/ProjectList.vue frontend/src/i18n/zh-cn/automation-flow.js frontend/src/i18n/zh-cn/project.js frontend/src/i18n/en/automation-flow.js frontend/src/i18n/en/project.js
>> "%OUT%" echo ADD2_EXIT=%ERRORLEVEL%

git add "docs/TestHub项目交接文档_2026-11-30.md"
>> "%OUT%" echo ADD3_EXIT=%ERRORLEVEL%

git commit -F logs/commit_msg_orchfix.txt
>> "%OUT%" echo COMMIT_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -3 >> "%OUT%" 2>&1

>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. Output written to %CD%\logs\orchfix_commit_out.txt
pause

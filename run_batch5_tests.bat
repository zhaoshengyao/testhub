@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
REM Batch-5 backend test gate: page-text capture + structured marker fix + acceptance metrics command.
REM NOTE: apps.pipeline includes tests.py (zombie-heartbeat fix) + tests_business_cases (pure mock).
REM       tests_phase2 etc. have 7 known writer-LLM env errors (historical baseline), excluded here.
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch5_tests_out.txt

echo ===== Batch5 backend tests =====> "%OUT%"
echo started at %date% %time%>> "%OUT%"

venv\Scripts\python.exe manage.py test apps.core apps.automation_flow apps.ui_automation apps.defects apps.testcases apps.reviews apps.pipeline.tests apps.pipeline.tests_business_cases --settings=backend.settings >> "%OUT%" 2>&1
echo TEST_EXIT_CODE=%ERRORLEVEL%>> "%OUT%"

echo.>> "%OUT%"
echo finished at %date% %time%>> "%OUT%"
echo.
echo Done. Output written to: %CD%\logs\batch5_tests_out.txt
pause

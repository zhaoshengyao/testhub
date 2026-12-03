@echo off
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch10_commit_out.txt

> "%OUT%" echo ===== batch10 commit =====
>> "%OUT%" echo started at %date% %time%

REM -- commit 1: automation-flow startup UX fix (backend + frontend src) --
git add apps/automation_flow apps/pipeline frontend/src >> "%OUT%" 2>&1
>> "%OUT%" echo ADD1_EXIT=%ERRORLEVEL%
git commit -F logs/commit_msg_batch10_1.txt >> "%OUT%" 2>&1
>> "%OUT%" echo COMMIT1_EXIT=%ERRORLEVEL%

REM -- commit 2: npm audit remediation (deps + crypto + docs + reports + gate tools) --
git add frontend/package.json frontend/package-lock.json frontend/vite.config.js apps/utils/crypto_fields.py docs/security reports/security >> "%OUT%" 2>&1
>> "%OUT%" echo ADD2_EXIT=%ERRORLEVEL%
if exist audit_baseline.bat git add audit_baseline.bat >> "%OUT%" 2>&1
if exist upgrade_vue_final.bat git add upgrade_vue_final.bat >> "%OUT%" 2>&1
if exist upgrade_vue_final2.bat git add upgrade_vue_final2.bat >> "%OUT%" 2>&1
git add "docs/TestHub项目交接文档_2026-11-30.md" >> "%OUT%" 2>&1
>> "%OUT%" echo ADD3_EXIT=%ERRORLEVEL%
git commit -F logs/commit_msg_batch10_2.txt >> "%OUT%" 2>&1
>> "%OUT%" echo COMMIT2_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -6 >> "%OUT%" 2>&1
>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. See logs\batch10_commit_out.txt
pause

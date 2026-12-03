@echo off
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\batch10_fix_out.txt

> "%OUT%" echo ===== batch10 fix (amend missing files into security commit) =====
>> "%OUT%" echo started at %date% %time%

>> "%OUT%" echo --- unpushed commits (safe-to-amend check) ---
git log origin/testhub-dev..HEAD --oneline >> "%OUT%" 2>&1

>> "%OUT%" echo --- status before ---
git status --porcelain >> "%OUT%" 2>&1

REM -- stage the files missed by commit 2 (crypto path was wrong, doc name must use wildcard) --
git add frontend/package.json frontend/package-lock.json frontend/vite.config.js >> "%OUT%" 2>&1
>> "%OUT%" echo ADD1_EXIT=%ERRORLEVEL%
git add apps/core/crypto_fields.py >> "%OUT%" 2>&1
>> "%OUT%" echo ADD2_EXIT=%ERRORLEVEL%
git add docs/security reports/security >> "%OUT%" 2>&1
>> "%OUT%" echo ADD3_EXIT=%ERRORLEVEL%
git add docs/TestHub*.md >> "%OUT%" 2>&1
>> "%OUT%" echo ADD4_EXIT=%ERRORLEVEL%

git commit --amend --no-edit >> "%OUT%" 2>&1
>> "%OUT%" echo AMEND_EXIT=%ERRORLEVEL%

>> "%OUT%" echo --- recent log ---
git log --oneline -4 >> "%OUT%" 2>&1
>> "%OUT%" echo --- status after ---
git status --porcelain >> "%OUT%" 2>&1
>> "%OUT%" echo finished at %date% %time%
echo.
echo Done. See logs\batch10_fix_out.txt
pause

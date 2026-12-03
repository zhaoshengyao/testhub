@echo off
cd /d %~dp0
if not exist logs mkdir logs
set OUT=logs\cleanup_out.txt
> "%OUT%" echo ===== batch6 cleanup =====
>> "%OUT%" echo started at %date% %time%
del commit_batch4.bat commit_batch4.ps1 commit_batch5.bat commit_batch5_report.bat commit_zombie_fix.bat run_batch4_tests.bat acceptance_collect.bat acceptance_collect2.bat acceptance_collect3.bat acceptance_ipd_rerun.bat tail_applog.bat >> "%OUT%" 2>&1
if exist debug_scripts rmdir /s /q debug_scripts
if exist private_reports rmdir /s /q private_reports
>> "%OUT%" echo --- remaining root bat/ps1 ---
dir /b *.bat >> "%OUT%" 2>&1
dir /b *.ps1 >> "%OUT%" 2>&1
>> "%OUT%" echo finished at %date% %time%
echo Done. See logs\cleanup_out.txt
pause

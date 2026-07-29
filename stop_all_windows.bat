@echo off
setlocal enableextensions

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo ==============================================
echo TestHub one-click stop script ^(Windows^)
echo ROOT: %ROOT%
echo ==============================================

echo Stopping services by known ports...
call :kill_port 8000 "Django API"
call :kill_port 3000 "Vue dev server"
call :kill_port 5173 "Vite dev server"
call :kill_port 5174 "Vite fallback port"
call :kill_port 5175 "Vite fallback port"

echo Stopping scheduled task runner...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*manage.py*run_all_scheduled_tasks*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host ('Killed PID ' + $_.ProcessId + ' (scheduler)') }" 2>nul

echo Stopping Celery worker...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*-m celery*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host ('Killed PID ' + $_.ProcessId + ' (celery)') }" 2>nul

echo Stopping frontend windows and processes...
taskkill /FI "WINDOWTITLE eq Vue Server" /T /F >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'node.exe' -or $_.Name -eq 'cmd.exe') -and ($_.CommandLine -like '*frontend*') -and ($_.CommandLine -like '*vite*' -or $_.CommandLine -like '*npm run dev*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host ('Killed PID ' + $_.ProcessId + ' (frontend)') }" 2>nul

echo ==============================================
echo Stop commands finished.
echo ==============================================
call :maybe_pause
exit /b 0

:kill_port
set "_PORT=%~1"
set "_NAME=%~2"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%_PORT% "') do (
    echo Killing PID %%p on port %_PORT% ^(%_NAME%^)
    taskkill /PID %%p /F >nul 2>&1
)
exit /b 0

:maybe_pause
if defined CI exit /b 0
if /i "%CODEX_NONINTERACTIVE%"=="1" exit /b 0
echo Press any key to continue . . .
pause
exit /b 0

@echo off
rem ============================================================
rem  TestHub dev launcher - background, no visible window
rem  Starts : Django backend + Vite frontend + scheduled tasks + Celery worker
rem  Skips  : Redis            (start the Redis service separately; Celery worker is launched below)
rem
rem  Usage:
rem    start_dev.bat            start all in background (auto-reload on)
rem    start_dev.bat noreload   start with Django auto-reload disabled
rem    start_dev.bat stop       stop all services
rem    start_dev.bat restart    stop then start
rem    start_dev.bat status     show port / process status
rem    start_dev.bat log        tail all logs
rem ============================================================
setlocal enableextensions
chcp 65001 >nul

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "LOG_DIR=%ROOT%\logs"
set "HIDE_VBS=%LOG_DIR%\_dev_hidden.vbs"

set "BACKEND_PORT=8000"
set "FRONTEND_PORT=3000"
set "SCHED_INTERVAL=60"

set "BACKEND_LOG=%LOG_DIR%\dev_backend.log"
set "BACKEND_ERR=%LOG_DIR%\dev_backend.err.log"
set "FRONTEND_LOG=%LOG_DIR%\dev_frontend.log"
set "FRONTEND_ERR=%LOG_DIR%\dev_frontend.err.log"
set "SCHED_LOG=%LOG_DIR%\dev_scheduler.log"
set "SCHED_ERR=%LOG_DIR%\dev_scheduler.err.log"
set "CELERY_LOG=%LOG_DIR%\dev_celery.log"
set "CELERY_ERR=%LOG_DIR%\dev_celery.err.log"
set "CELERY_LONGRUN_LOG=%LOG_DIR%\dev_celery_longrun.log"
set "CELERY_LONGRUN_ERR=%LOG_DIR%\dev_celery_longrun.err.log"

set "RUNSERVER_ARGS="
set "ACTION=start"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="stop"     set "ACTION=stop"
if /i "%~1"=="status"   set "ACTION=status"
if /i "%~1"=="restart"  set "ACTION=restart"
if /i "%~1"=="log"      set "ACTION=log"
if /i "%~1"=="noreload" set "RUNSERVER_ARGS= --noreload"
shift
goto parse_args
:args_done

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1

if /i "%ACTION%"=="stop"   goto do_stop
if /i "%ACTION%"=="status" goto do_status
if /i "%ACTION%"=="log"    goto do_log
if /i "%ACTION%"=="restart" (
    call :stop_all
    timeout /t 2 /nobreak >nul
    goto do_start
)
goto do_start


rem ============================================================
:do_start
echo ==============================================
echo TestHub dev start  ^(background^)
echo ROOT: %ROOT%
echo ==============================================

if not exist "%ROOT%\manage.py" (
    echo ERROR: manage.py not found. Run this script from the project root.
    goto end_pause
)

rem ---- locate python:  TESTHUB_PYTHON  -^>  venv  -^>  venv312  -^>  PATH ----
set "PYTHON_EXE="
if defined TESTHUB_PYTHON if exist "%TESTHUB_PYTHON%" set "PYTHON_EXE=%TESTHUB_PYTHON%"
if not defined PYTHON_EXE if exist "%ROOT%\venv\Scripts\python.exe"    set "PYTHON_EXE=%ROOT%\venv\Scripts\python.exe"
if not defined PYTHON_EXE if exist "%ROOT%\venv312\Scripts\python.exe" set "PYTHON_EXE=%ROOT%\venv312\Scripts\python.exe"
if not defined PYTHON_EXE (
    where python >nul 2>&1
    if errorlevel 1 (
        echo ERROR: no python found ^(venv / venv312 / PATH^).
        goto end_pause
    )
    for /f "delims=" %%P in ('where python') do (
        set "PYTHON_EXE=%%P"
        goto py_found
    )
)
:py_found
echo Python   : %PYTHON_EXE%
if defined RUNSERVER_ARGS (echo Reload   : off) else (echo Reload   : on)

rem ---- frontend availability ----
set "HAS_FRONTEND=1"
if not exist "%ROOT%\frontend\package.json" set "HAS_FRONTEND=0"
if "%HAS_FRONTEND%"=="1" (
    where npm >nul 2>&1
    if errorlevel 1 set "HAS_FRONTEND=0"
)
if "%HAS_FRONTEND%"=="1" (
    if not exist "%ROOT%\frontend\node_modules" (
        echo WARN: frontend\node_modules missing - run "npm install" in frontend first.
        set "HAS_FRONTEND=0"
    )
)

rem ---- hidden launcher: wscript preferred, minimized window as fallback ----
set "LAUNCH_MODE=hidden"
where wscript >nul 2>&1
if errorlevel 1 set "LAUNCH_MODE=min"
if "%LAUNCH_MODE%"=="hidden" call :make_hide_vbs
if "%LAUNCH_MODE%"=="min" echo WARN: wscript unavailable, falling back to minimized windows.

echo.
echo Releasing old dev processes...
call :stop_all

del /q "%BACKEND_LOG%" "%BACKEND_ERR%" "%FRONTEND_LOG%" "%FRONTEND_ERR%" "%SCHED_LOG%" "%SCHED_ERR%" >nul 2>&1

echo.
echo Starting Django backend on :%BACKEND_PORT% ...
call :spawn backend "%ROOT%" ""%PYTHON_EXE%" manage.py runserver 0.0.0.0:%BACKEND_PORT%%RUNSERVER_ARGS%" "%BACKEND_LOG%" "%BACKEND_ERR%"

echo Starting scheduled task runner ^(every %SCHED_INTERVAL%s^) ...
call :spawn scheduler "%ROOT%" ""%PYTHON_EXE%" manage.py run_all_scheduled_tasks --interval %SCHED_INTERVAL%" "%SCHED_LOG%" "%SCHED_ERR%"

rem Brackets instead of parentheses: cmd's ^( ... ^) escaping is unreliable here.
echo Starting Celery worker [pipeline / async tasks] ...
call :spawn celery "%ROOT%" ""%PYTHON_EXE%" -m celery -A backend worker -l info --pool=solo --concurrency=1" "%CELERY_LOG%" "%CELERY_ERR%"

rem Long-run queue: perf_testing / security_testing tasks are routed to "longrun"
rem via CELERY_TASK_ROUTES. Isolated from the default queue below, so a long task
rem cannot starve app_automation / pipeline / the periodic health check.
rem NOTE: must use "python -m celery" -- venv\Scripts\celery.exe has a shebang
rem pointing at another project dir and fails with "No Python at ...".
rem NOTE: comments here are ASCII only -- cmd.exe parses this file as GBK, and
rem UTF-8 Chinese bytes get mangled into bogus commands (e.g. 'peline').
echo Starting Celery longrun worker [perf / security] ...
call :spawn celery_longrun "%ROOT%" ""%PYTHON_EXE%" -m celery -A backend worker -l info --pool=solo --concurrency=1 -Q longrun -n longrun@dev" "%CELERY_LONGRUN_LOG%" "%CELERY_LONGRUN_ERR%"

if "%HAS_FRONTEND%"=="1" (
    echo Starting Vite frontend on :%FRONTEND_PORT% ...
    call :spawn frontend "%ROOT%\frontend" "call npm run dev -- --host 0.0.0.0 --port %FRONTEND_PORT%" "%FRONTEND_LOG%" "%FRONTEND_ERR%"
) else (
    echo Skipping frontend.
)

echo.
echo Waiting for services to come up...
call :wait_http "http://127.0.0.1:%BACKEND_PORT%/admin/login/" "Backend " 40
if "%HAS_FRONTEND%"=="1" call :wait_http "http://127.0.0.1:%FRONTEND_PORT%/" "Frontend" 60

echo.
echo ==============================================
echo Frontend : http://localhost:%FRONTEND_PORT%
echo Backend  : http://localhost:%BACKEND_PORT%
echo Admin    : http://localhost:%BACKEND_PORT%/admin/
echo.
echo Logs     : %LOG_DIR%\dev_*.log
echo Stop     : start_dev.bat stop
echo Status   : start_dev.bat status
echo Tail log : start_dev.bat log
echo ==============================================
goto end_pause


rem ============================================================
:do_stop
echo ==============================================
echo TestHub dev stop
echo ==============================================
call :stop_all
echo Done.
goto end_pause


rem ============================================================
:do_status
echo ==============================================
echo TestHub dev status
echo ==============================================
call :port_state %BACKEND_PORT%  "Backend "
call :port_state %FRONTEND_PORT% "Frontend"
echo.
echo Running processes:
call :list_procs
goto end_pause


rem ============================================================
:do_log
call :tail_log "%BACKEND_ERR%"  "backend stderr"
call :tail_log "%BACKEND_LOG%"  "backend stdout"
call :tail_log "%FRONTEND_ERR%" "frontend stderr"
call :tail_log "%FRONTEND_LOG%" "frontend stdout"
call :tail_log "%SCHED_ERR%"    "scheduler stderr"
call :tail_log "%SCHED_LOG%"    "scheduler stdout"
call :tail_log "%CELERY_ERR%"   "celery stderr"
call :tail_log "%CELERY_LOG%"   "celery stdout"
call :tail_log "%CELERY_LONGRUN_ERR%" "celery longrun stderr"
call :tail_log "%CELERY_LONGRUN_LOG%" "celery longrun stdout"
goto end_pause


rem ============================================================
rem  subroutines
rem ============================================================

:make_hide_vbs
rem A tiny shim that runs a command with window style 0 (hidden), detached.
> "%HIDE_VBS%" echo Set ws = CreateObject("WScript.Shell")
>>"%HIDE_VBS%" echo ws.Run Chr(34) ^& WScript.Arguments(0) ^& Chr(34), 0, False
exit /b 0

:spawn
rem %1=tag  %2=workdir  %3=command  %4=stdout log  %5=stderr log
set "_TAG=%~1"
set "_WD=%~2"
set "_CMD=%~3"
set "_OUT=%~4"
set "_ERR=%~5"
set "_RUNNER=%LOG_DIR%\_dev_%_TAG%.cmd"

> "%_RUNNER%" echo @echo off
>>"%_RUNNER%" echo chcp 65001 ^>nul
>>"%_RUNNER%" echo set "DEBUG=True"
>>"%_RUNNER%" echo set "PYTHONUTF8=1"
>>"%_RUNNER%" echo set "PYTHONIOENCODING=utf-8"
>>"%_RUNNER%" echo set "NODE_OPTIONS=--max-old-space-size=8192"
>>"%_RUNNER%" echo cd /d "%_WD%"
>>"%_RUNNER%" echo %_CMD% ^>"%_OUT%" 2^>"%_ERR%"

if "%LAUNCH_MODE%"=="hidden" (
    wscript //nologo "%HIDE_VBS%" "%_RUNNER%"
) else (
    start "TestHub %_TAG%" /min cmd /c "%_RUNNER%"
)
if errorlevel 1 (
    echo   ERR failed to launch %_TAG%
) else (
    echo   OK  %_TAG% launched
)
exit /b 0

:stop_all
rem Match by command line so the Django auto-reload parent AND child are covered.
rem The Name filter keeps this query's own powershell.exe out of the kill list.
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','node.exe','cmd.exe') -and $_.CommandLine -and ($_.CommandLine -match 'manage\.py\s+runserver' -or $_.CommandLine -match 'run_all_scheduled_tasks' -or $_.CommandLine -match 'npm run dev' -or ($_.CommandLine -match 'vite' -and $_.CommandLine -match 'frontend') -or $_.CommandLine -match 'celery -A backend worker' -or $_.CommandLine -match '_dev_backend\.cmd|_dev_frontend\.cmd|_dev_scheduler\.cmd|_dev_celery\.cmd') } | ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; Write-Host ('  killed PID ' + $_.ProcessId) } catch {} }" 2>nul
call :kill_port %BACKEND_PORT%
call :kill_port %FRONTEND_PORT%
call :kill_port 5173
exit /b 0

:list_procs
powershell -NoProfile -Command "$r = Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','node.exe','cmd.exe') -and $_.CommandLine -and ($_.CommandLine -match 'manage\.py\s+runserver' -or $_.CommandLine -match 'run_all_scheduled_tasks' -or $_.CommandLine -match 'npm run dev' -or ($_.CommandLine -match 'vite' -and $_.CommandLine -match 'frontend') -or $_.CommandLine -match 'celery -A backend worker') }; if ($r) { $r | ForEach-Object { '  PID {0,-7} {1}' -f $_.ProcessId, ($_.CommandLine.Substring(0, [Math]::Min(95, $_.CommandLine.Length))) } } else { '  (none)' }" 2>nul
exit /b 0

:kill_port
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%~1 .*LISTENING"') do (
    echo   killed PID %%p on port %~1
    taskkill /PID %%p /F >nul 2>&1
)
exit /b 0

:port_state
netstat -ano | findstr /r /c:":%~1 .*LISTENING" >nul
if errorlevel 1 (echo   %~2 port %~1 : DOWN) else (echo   %~2 port %~1 : UP)
exit /b 0

:wait_http
setlocal enabledelayedexpansion
set "_URL=%~1"
set "_NAME=%~2"
set /a _MAX=%~3
set /a _I=0
:wait_http_loop
set /a _I+=1
curl.exe --silent --output nul --max-time 3 "%_URL%" >nul 2>&1
if not errorlevel 1 (
    endlocal
    echo   OK  %~2 is up.
    exit /b 0
)
if !_I! geq !_MAX! (
    endlocal
    echo   WARN %~2 did not respond - check its log.
    exit /b 1
)
timeout /t 1 /nobreak >nul
goto wait_http_loop

:tail_log
if exist "%~1" (
    echo ---- %~2 ----
    powershell -NoProfile -Command "Get-Content -Path '%~1' -Tail 20"
    echo.
)
exit /b 0

:end_pause
if defined CI exit /b 0
if /i "%TESTHUB_NONINTERACTIVE%"=="1" exit /b 0
echo.
pause
exit /b 0

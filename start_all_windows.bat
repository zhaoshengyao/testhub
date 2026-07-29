@echo off
setlocal enableextensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "VENV_DIR=%ROOT%\venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
set "FRONTEND_PORT=3000"
set "FRONTEND_URL=http://127.0.0.1:%FRONTEND_PORT%"
set "DEBUG=True"
set "LOG_DIR=%ROOT%\logs"
set "BACKEND_LOG=%LOG_DIR%\start_backend.log"
set "BACKEND_ERR_LOG=%LOG_DIR%\start_backend.err.log"
set "FRONTEND_LOG=%LOG_DIR%\start_frontend.log"
set "FRONTEND_ERR_LOG=%LOG_DIR%\start_frontend.err.log"
set "SCHEDULER_LOG=%LOG_DIR%\start_scheduler.log"
set "SCHEDULER_ERR_LOG=%LOG_DIR%\start_scheduler.err.log"
set "CELERY_LOG=%LOG_DIR%\start_celery.log"
set "CELERY_ERR_LOG=%LOG_DIR%\start_celery.err.log"

cd /d "%ROOT%"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1

echo ==============================================
echo TestHub one-click startup script ^(Windows^)
echo ROOT: %ROOT%
echo ==============================================

echo Running preflight checks...
set "BOOTSTRAP_PYTHON="
if exist "%PYTHON_EXE%" (
    set "BOOTSTRAP_PYTHON=%PYTHON_EXE%"
)
if not defined BOOTSTRAP_PYTHON (
    if exist "C:\Users\16509\AppData\Local\Programs\Python\Python312\python.exe" (
        set "BOOTSTRAP_PYTHON=C:\Users\16509\AppData\Local\Programs\Python\Python312\python.exe"
        goto :bootstrap_python_found
    )
    where python312 >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%P in ('where python312') do (
            set "BOOTSTRAP_PYTHON=%%P"
            goto :bootstrap_python_found
        )
    )
    where python >nul 2>&1
    if errorlevel 1 (
        echo ERROR: python not found in PATH, and venv python is also missing.
        pause
        exit /b 1
    )
    for /f "delims=" %%P in ('where python') do (
        set "BOOTSTRAP_PYTHON=%%P"
        goto :bootstrap_python_found
    )
)
:bootstrap_python_found

if not exist "%ROOT%\manage.py" (
    echo ERROR: manage.py not found. Please run this script in project root.
    pause
    exit /b 1
)

if not exist "%PYTHON_EXE%" (
    echo Creating virtual environment...
    "%BOOTSTRAP_PYTHON%" -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo ERROR: failed to create virtual environment.
        pause
        exit /b 1
    )
)

if not exist "%PYTHON_EXE%" (
    echo ERROR: python not found in venv: "%PYTHON_EXE%"
    pause
    exit /b 1
)

echo Checking backend dependencies...
"%PYTHON_EXE%" -m pip show Django >nul 2>&1
if errorlevel 1 (
    echo Installing backend dependencies...
    "%PYTHON_EXE%" -m pip install -r "%ROOT%\requirements.txt"
    if errorlevel 1 (
        echo ERROR: failed to install backend dependencies.
        pause
        exit /b 1
    )
)

set "HAS_NPM=0"
if exist "%ROOT%\frontend\package.json" (
    where npm >nul 2>&1
    if not errorlevel 1 (
        set "HAS_NPM=1"
        if not exist "%ROOT%\frontend\node_modules" (
            echo Installing frontend dependencies...
            pushd "%ROOT%\frontend"
            npm install
            if errorlevel 1 (
                popd
                echo ERROR: failed to install frontend dependencies.
                pause
                exit /b 1
            )
            popd
        )
    ) else (
        echo WARN: npm not found. Frontend service will be skipped.
    )
) else (
    echo WARN: frontend\package.json not found. Frontend service will be skipped.
)

set "PORT_WARN=0"
call :check_port 8000 "Django API"
if "%HAS_NPM%"=="1" (
    call :check_port %FRONTEND_PORT% "Vite dev server"
    call :check_port 5173 "Unexpected Vite fallback port"
)
if "%PORT_WARN%"=="1" (
    echo ERROR: one or more required ports are already in use.
    echo ERROR: please run stop_all_windows.bat first, confirm ports are released, then start again.
    call :maybe_pause
    exit /b 1
)

where redis-cli >nul 2>&1
if errorlevel 1 (
    echo WARN: redis-cli not found. If Redis is not running, Celery may fail.
) else (
    redis-cli ping >nul 2>&1
    if errorlevel 1 (
        echo WARN: redis not reachable. Celery may fail until Redis is started.
    )
)

echo ==============================================
echo Starting services...
echo ==============================================

del /q "%BACKEND_LOG%" "%BACKEND_ERR_LOG%" "%FRONTEND_LOG%" "%FRONTEND_ERR_LOG%" "%SCHEDULER_LOG%" "%SCHEDULER_ERR_LOG%" "%CELERY_LOG%" "%CELERY_ERR_LOG%" >nul 2>&1

echo Starting Django server...
call :start_python_process "Django Server" "manage.py runserver 0.0.0.0:8000 --noreload" "%BACKEND_LOG%" "%BACKEND_ERR_LOG%"
timeout /t 2 /nobreak >nul

if "%HAS_NPM%"=="1" (
    echo Starting Vue dev server...
    start "Vue Server" cmd /c "cd /d ""%ROOT%\frontend"" && npm run dev -- --host 0.0.0.0 --port %FRONTEND_PORT% 1>""%FRONTEND_LOG%"" 2>""%FRONTEND_ERR_LOG%"""
    timeout /t 2 /nobreak >nul
) else (
    echo Skipping Vue dev server
)

echo Starting scheduled task runner...
call :start_python_process "Scheduled Tasks" "manage.py run_all_scheduled_tasks --interval 60" "%SCHEDULER_LOG%" "%SCHEDULER_ERR_LOG%"
timeout /t 2 /nobreak >nul

echo Starting Celery worker ^(optional^)...
call :start_python_process "Celery Worker" "-m celery -A backend worker -l info" "%CELERY_LOG%" "%CELERY_ERR_LOG%"

echo Running health checks...
call :wait_http "http://127.0.0.1:8000/admin/login/" "Django Admin" 20
if "%HAS_NPM%"=="1" (
    call :wait_http "%FRONTEND_URL%" "Vue dev server" 20
)
call :check_bind_address 8000 "Django API"
call :show_log_tail "%BACKEND_LOG%" "Backend log"
call :show_log_tail "%BACKEND_ERR_LOG%" "Backend error log"
if "%HAS_NPM%"=="1" call :show_log_tail "%FRONTEND_LOG%" "Frontend log"
if "%HAS_NPM%"=="1" call :show_log_tail "%FRONTEND_ERR_LOG%" "Frontend error log"

echo ==============================================
echo Startup commands sent.
echo Frontend:  %FRONTEND_URL%
echo Backend:   http://localhost:8000
echo Admin:     http://localhost:8000/admin/
echo ==============================================
call :maybe_pause
exit /b 0

:check_port
set "_PORT=%~1"
set "_NAME=%~2"
netstat -ano | findstr /r /c:":%_PORT% .*LISTENING" >nul
if not errorlevel 1 (
    echo WARN: %_NAME% port %_PORT% is already in use.
    set "PORT_WARN=1"
)
exit /b 0

:wait_http
set "_URL=%~1"
set "_NAME=%~2"
set "_RETRIES=%~3"
setlocal enabledelayedexpansion
set /a _I=0
:wait_http_loop
set /a _I+=1
curl.exe --silent --output nul --max-time 3 "%_URL%" >nul 2>&1
if not errorlevel 1 (
    endlocal
    echo OK: %_NAME% is reachable ^(%_URL%^).
    exit /b 0
)
if !_I! geq %_RETRIES% (
    endlocal
    echo WARN: %_NAME% health check failed ^(%_URL%^).
    exit /b 1
)
timeout /t 1 /nobreak >nul
goto :wait_http_loop

:check_bind_address
set "_PORT=%~1"
set "_NAME=%~2"
netstat -ano | findstr /r /c:"0.0.0.0:%_PORT% .*LISTENING" >nul
if not errorlevel 1 (
    echo OK: %_NAME% is listening on 0.0.0.0:%_PORT%.
    exit /b 0
)
netstat -ano | findstr /r /c:"127.0.0.1:%_PORT% .*LISTENING" >nul
if not errorlevel 1 (
    echo WARN: %_NAME% is listening on 127.0.0.1:%_PORT% only.
    echo WARN: LAN clients cannot access this service.
    exit /b 1
)
echo WARN: %_NAME% listening check could not confirm port %_PORT%.
exit /b 1

:start_python_process
set "_TITLE=%~1"
set "_ARGS=%~2"
set "_OUT_LOG=%~3"
set "_ERR_LOG=%~4"
powershell -NoProfile -Command "$env:DEBUG='%DEBUG%'; Start-Process -WindowStyle Minimized -WorkingDirectory '%ROOT%' -FilePath '%PYTHON_EXE%' -ArgumentList '%_ARGS%' -RedirectStandardOutput '%_OUT_LOG%' -RedirectStandardError '%_ERR_LOG%'"
if errorlevel 1 (
    echo WARN: failed to launch %_TITLE%.
    exit /b 1
)
exit /b 0

:show_log_tail
set "_LOG_FILE=%~1"
set "_LOG_NAME=%~2"
if exist "%_LOG_FILE%" (
    echo ---- %_LOG_NAME% ----
    powershell -NoProfile -Command "Get-Content -Path '%_LOG_FILE%' -Tail 20"
)
exit /b 0

:maybe_pause
if defined CI exit /b 0
if /i "%CODEx_NONINTERACTIVE%"=="1" exit /b 0
echo Press any key to close this window...
pause
exit /b 0

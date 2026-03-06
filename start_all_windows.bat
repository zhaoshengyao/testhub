@echo off
setlocal enableextensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "VENV_DIR=%ROOT%\venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"

cd /d "%ROOT%"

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
    call :check_port 3000 "Vue dev server"
    call :check_port 5173 "Vite dev server"
)
if "%PORT_WARN%"=="1" (
    echo WARN: one or more ports are already in use.
    echo You can run stop_all_windows.bat first, then start again.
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

echo Starting Django server...
start "Django Server" /D "%ROOT%" "%PYTHON_EXE%" "manage.py" runserver 0.0.0.0:8000
timeout /t 2 /nobreak >nul

if "%HAS_NPM%"=="1" (
    echo Starting Vue dev server...
    start "Vue Server" cmd /k "cd /d ""%ROOT%\frontend"" && npm run dev"
    timeout /t 2 /nobreak >nul
) else (
    echo Skipping Vue dev server
)

echo Starting scheduled task runner...
start "Scheduled Tasks" /D "%ROOT%" "%PYTHON_EXE%" "manage.py" run_all_scheduled_tasks --interval 60
timeout /t 2 /nobreak >nul

echo Starting Celery worker ^(optional^)...
start "Celery Worker" /D "%ROOT%" "%PYTHON_EXE%" -m celery -A backend worker -l info

echo Running health checks...
call :wait_http "http://127.0.0.1:8000/api/docs/" "Django API Docs" 20
if "%HAS_NPM%"=="1" (
    call :wait_http "http://127.0.0.1:3000" "Vue dev server" 20
)
call :check_bind_address 8000 "Django API"

echo ==============================================
echo Startup commands sent.
echo Frontend:  http://localhost:3000
echo Backend:   http://localhost:8000
echo API Docs:  http://localhost:8000/api/docs/
echo Admin:     http://localhost:8000/admin/
echo ==============================================
echo Press any key to close this window...
pause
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
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%_URL%' -TimeoutSec 3; if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 500) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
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

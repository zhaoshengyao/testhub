@echo off
setlocal enableextensions
chcp 65001 >nul

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "LOG_DIR=%ROOT%\logs"
set "PYTHON_EXE=%ROOT%\venv\Scripts\python.exe"
set "BACKEND_LOG=%LOG_DIR%\simple_backend.log"
set "BACKEND_ERR_LOG=%LOG_DIR%\simple_backend.err.log"
set "FRONTEND_LOG=%LOG_DIR%\simple_frontend.log"
set "FRONTEND_ERR_LOG=%LOG_DIR%\simple_frontend.err.log"

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1

if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"

echo ==============================================
echo TestHub simple dev start
echo ROOT: %ROOT%
echo ==============================================

echo Stopping old backend/frontend ports...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8000 "') do taskkill /PID %%p /F >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":3000 "') do taskkill /PID %%p /F >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":5173 "') do taskkill /PID %%p /F >nul 2>&1

cd /d "%ROOT%"
set "DEBUG=True"

echo Starting backend...
start "TestHub Backend" cmd /c "cd /d ""%ROOT%"" && set DEBUG=True && ""%PYTHON_EXE%"" manage.py runserver 0.0.0.0:8000 --noreload 1>""%BACKEND_LOG%"" 2>""%BACKEND_ERR_LOG%"""

echo Starting frontend...
start "TestHub Frontend" cmd /c "cd /d ""%ROOT%\frontend"" && npm run dev -- --host 0.0.0.0 --port 3000 1>""%FRONTEND_LOG%"" 2>""%FRONTEND_ERR_LOG%"""

echo.
echo Frontend: http://localhost:3000
echo Backend:  http://localhost:8000
echo.
echo Logs:
echo   %BACKEND_LOG%
echo   %BACKEND_ERR_LOG%
echo   %FRONTEND_LOG%
echo   %FRONTEND_ERR_LOG%
echo ==============================================

exit /b 0

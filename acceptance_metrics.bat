@echo off
REM Acceptance metrics exporter (read-only). Usage:
REM   acceptance_metrics.bat            -> list recent pipeline runs (logs\acceptance_metrics_list.txt)
REM   acceptance_metrics.bat 12 13      -> dump JSON per run to logs\acceptance_metrics_run_<arg>.json
REM Run arg = uuid from pipeline UI, or the numeric # index shown by --list.
setlocal
cd /d %~dp0
if not exist logs mkdir logs
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if "%~1"=="" goto list

:loop
if "%~1"=="" goto done
set OUT=logs\acceptance_metrics_run_%~1
venv\Scripts\python.exe manage.py pipeline_acceptance_metrics --run %~1 --json "%OUT%.json" > "%OUT%.txt" 2>&1
echo run %~1 exit=%ERRORLEVEL% json=%CD%\logs\acceptance_metrics_run_%~1.json
shift
goto loop

:list
venv\Scripts\python.exe manage.py pipeline_acceptance_metrics --list > logs\acceptance_metrics_list.txt 2>&1
echo list exit=%ERRORLEVEL% output=%CD%\logs\acceptance_metrics_list.txt

:done
echo.
pause

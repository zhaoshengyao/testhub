@echo off
REM Smoke test: UI self-heal locator via configured LLM (Ollama only as fallback)
setlocal
cd /d %~dp0\..
call venv\Scripts\python.exe scripts\smoke_test_self_heal.py %*
endlocal

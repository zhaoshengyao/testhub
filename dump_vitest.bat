@echo off
cd /d %~dp0
set SRC=%~1
set DST=%~2
if "%SRC%"=="" set SRC=logs\vitest_all_out.txt
if "%DST%"=="" set DST=logs\vitest_all_out_utf8.txt
venv\Scripts\python.exe scripts\read_mixed_encoding.py "%SRC%" "%DST%"
echo Done. Output: %DST%
pause

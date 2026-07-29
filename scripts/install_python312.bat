@echo off
setlocal enableextensions
chcp 65001 >nul
set "URL=https://www.python.org/ftp/python/3.12.11/python-3.12.11-amd64.exe"
set "INSTALLER=%TEMP%\python-3.12.11-amd64.exe"
set "TARGET=C:\Dev\Python312"

echo Downloading Python 3.12.11...
curl.exe -L -o "%INSTALLER%" "%URL%"

if not exist "%INSTALLER%" (
  echo Failed to download installer.
  exit /b 1
)

echo Installing to %TARGET% ...
"%INSTALLER%" /quiet ^
  TargetDir="%TARGET%" ^
  PrependPath=0 ^
  AssociateFiles=0 ^
  Shortcuts=0 ^
  Include_pip=1 ^
  Include_test=0

echo Done.
endlocal
exit /b 0

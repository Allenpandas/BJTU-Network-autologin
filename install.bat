@echo off
setlocal
set "repair="
if /i "%~1"=="--repair" set "repair=-Repair"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0src\windows\install.ps1" %repair%
set "rc=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %rc%

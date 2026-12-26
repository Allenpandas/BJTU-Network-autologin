@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0src\windows\uninstall.ps1"
set "rc=%ERRORLEVEL%"
pause
exit /b %rc%

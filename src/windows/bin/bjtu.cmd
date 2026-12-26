@echo off
setlocal DisableDelayedExpansion
for %%I in (py.exe) do set "launcher=%%~$PATH:I"
if defined launcher (
    "%launcher%" -3 -I -X utf8 -B "%~dp0..\..\bjtu.py" %*
    goto done
)
for %%I in (python.exe) do set "python=%%~$PATH:I"
if not defined python (
    echo Python 3.7+ required. 1>&2
    exit /b 1
)
"%python%" -I -X utf8 -B "%~dp0..\..\bjtu.py" %*
:done
exit /b %ERRORLEVEL%

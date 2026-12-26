@echo off
setlocal
pushd "%~dp0\.." || exit /b 1
powershell.exe -NoProfile -File ".\launchers\run.ps1"
set "result=%errorlevel%"
popd
pause
exit /b %result%

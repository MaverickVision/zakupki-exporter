@echo off
setlocal

cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" -OpenBrowser -AutoPort

if errorlevel 1 (
  echo.
  echo Startup failed. Use the portable build with runtime\python\python.exe, install Python 3.11+, or set ZAKUPKI_PYTHON.
  pause
)

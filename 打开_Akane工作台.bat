@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap_akane_windows.ps1" -Mode Desktop -OpenWorkbench %*
if errorlevel 1 pause

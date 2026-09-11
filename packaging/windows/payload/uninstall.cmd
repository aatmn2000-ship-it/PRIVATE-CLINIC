@echo off
rem ------------------------------------------------------------------
rem Shifa Clinic Suite - uninstall entry point (Start Menu shortcut).
rem Patient data in C:\ProgramData\Shifa Clinic is NOT deleted unless
rem the user explicitly confirms it in uninstall.ps1.
rem ------------------------------------------------------------------
setlocal
set "DEST=%~1"
if "%DEST%"=="" set "DEST=%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%DEST%\_setup\uninstall.ps1" -InstallRoot "%DEST%"
exit /b 0

@echo off
rem ------------------------------------------------------------------
rem Shifa Clinic Suite - post-extract installer step.
rem Called by the setup stub with the install directory as argument %1.
rem Everything real happens in install.ps1 (Windows PowerShell is built
rem into Windows 10/11 - nothing extra to install).
rem ------------------------------------------------------------------
setlocal
set "DEST=%~1"
if "%DEST%"=="" set "DEST=%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%DEST%\_setup\install.ps1" -InstallRoot "%DEST%"
exit /b %ERRORLEVEL%

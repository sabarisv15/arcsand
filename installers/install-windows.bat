@echo off
setlocal
title ArcSand Production Sandbox - Windows Installer
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] Installation exited with code %EXIT_CODE%.
)
pause
exit /b %EXIT_CODE%

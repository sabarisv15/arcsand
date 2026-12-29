@echo off
setlocal
title ArcSand Production Sandbox - Stop
cd /d "%~dp0"
if not exist "docker-compose.yml" if not exist "docker-compose.offline.yml" cd /d "%~dp0.."

rem Offline bundles ship pre-built image archives and only the offline compose file.
set "COMPOSE_FILE_ARG="
if exist "docker-compose.offline.yml" if exist "images" set "COMPOSE_FILE_ARG=-f docker-compose.offline.yml"
if not exist "docker-compose.yml" set "COMPOSE_FILE_ARG=-f docker-compose.offline.yml"

echo Stopping ArcSand API...
docker compose %COMPOSE_FILE_ARG% down
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" echo [OK] ArcSand stopped.
if not "%EXIT_CODE%"=="0" echo [ERROR] docker compose down failed with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%

@echo off
setlocal
title ArcSand Production Sandbox - Stop
cd /d "%~dp0"
if not exist "docker-compose.yml" if not exist "docker-compose.offline.yml" cd /d "%~dp0.."

echo Stopping ArcSand API...
if exist "docker-compose.offline.yml" if exist "images" (
    docker compose -f docker-compose.offline.yml down
) else (
    docker compose down
)
echo [OK] ArcSand stopped.
pause

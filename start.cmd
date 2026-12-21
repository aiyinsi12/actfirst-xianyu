@echo off
setlocal
cd /d "%~dp0"
if not defined OPS_WEB_PORT set "OPS_WEB_PORT=5197"
docker info --format "{{.ServerVersion}}" >nul 2>&1
if errorlevel 1 (
  echo Start Docker Desktop and wait for the engine, then run start.cmd again.
  pause
  exit /b 1
)
docker compose up -d --build --wait
if errorlevel 1 (
  echo Startup failed. Check the output or run: docker compose logs --tail 80
  pause
  exit /b 1
)
start "" "http://127.0.0.1:%OPS_WEB_PORT%"

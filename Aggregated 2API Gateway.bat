@echo off
title Aggregated 2API Gateway
cd /d "%~dp0"
rem -- swap gateway binary if a newer build is waiting (locked = gateway still running)
if exist "wb2api-gateway\Aggregated 2API Gateway.exe.new" (
  copy /y "wb2api-gateway\Aggregated 2API Gateway.exe.new" "wb2api-gateway\Aggregated 2API Gateway.exe" >nul 2>&1
  if errorlevel 1 (
    color 4F
    echo [!] gateway binary swap FAILED - Aggregated 2API Gateway.exe is locked.
    echo     Close the OLD gateway terminal first, then start again.
    echo     Press any key to continue with OLD binary anyway ...
    pause >nul
    color
  ) else (
    del "wb2api-gateway\Aggregated 2API Gateway.exe.new" >nul 2>&1
    echo [ok] gateway binary updated.
  )
)
echo ============================================================
echo   Aggregated 2API Gateway  -  starting ALL services ...
echo   gw(7863) + trae(7867) + loomy(7870) + hub(7871)
echo   API entry : http://127.0.0.1:7863  + gateway api_key
echo   Hub page  : http://127.0.0.1:7871/
echo   STOP: press Ctrl+C here, or just CLOSE this window.
echo ============================================================
if not exist "forward-venv\Scripts\python.exe" (
  color 4F
  echo [!] Not set up yet - double-click setup.bat first.
  pause
  exit /b 1
)
if not exist "wb2api-gateway\config.json" (
  echo [first run] generating configs + keys ...
  "forward-venv\Scripts\python.exe" scripts\provision.py
)
"forward-venv\Scripts\python.exe" all2api.py
if errorlevel 1 (
  echo.
  echo [!] exited with error - check logs\all2api.log
  pause
)

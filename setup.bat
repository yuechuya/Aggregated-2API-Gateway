@echo off
title Aggregated 2API Gateway - Setup
cd /d "%~dp0"

rem ===== 首次准备: 建 venv + 装依赖 + 生成配置 (GBK/CRLF) =====

where python >nul 2>&1
if errorlevel 1 (
  color 4F
  echo [!] Python not found. Install Python 3.10+ first, then re-run this file:
  echo     winget install -e --id Python.Python.3.12
  echo     (install with "Add python.exe to PATH" checked)
  echo.
  pause
  exit /b 1
)

if not exist "forward-venv\Scripts\python.exe" (
  echo [1/3] creating venv ...
  python -m venv forward-venv
  if errorlevel 1 (
    color 4F
    echo [!] venv creation failed. Try: python -m pip install -U pip
    pause
    exit /b 1
  )
) else (
  echo [1/3] venv exists, skip.
)

echo [2/3] installing dependencies (aliyun mirror, ~30s) ...
"forward-venv\Scripts\python.exe" -m pip install -q -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
if errorlevel 1 (
  echo [!] mirror failed, retry default index ...
  "forward-venv\Scripts\python.exe" -m pip install -q -r requirements.txt
  if errorlevel 1 (
    color 4F
    echo [!] pip install failed. Check your network and re-run setup.bat
    pause
    exit /b 1
  )
)

echo [3/3] provisioning configs + keys ...
python scripts\provision.py
if errorlevel 1 "forward-venv\Scripts\python.exe" scripts\provision.py

color
echo.
echo ============================================================
echo  [ok] Setup complete.
echo  Next: double-click "Aggregated 2API Gateway.bat"
echo  Then open http://127.0.0.1:7871/  - fill cloud API keys in "Key 配置".
echo ============================================================
pause

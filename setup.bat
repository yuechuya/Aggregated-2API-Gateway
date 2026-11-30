@echo off
title Aggregated 2API Gateway - Setup
cd /d "%~dp0"

rem ===== 首次准备: 找到 Python3 + 建 venv + 装依赖 + 生成配置 (GBK/CRLF) =====
rem 注意: 裸 python 可能是 2.x (无 venv 模块), 所以逐个候选做版本门槛检查

set "PYEXE="
py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3"
if not defined PYEXE (
  python -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
  if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
  python3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
  if not errorlevel 1 set "PYEXE=python3"
)
if not defined PYEXE (
  color 4F
  echo [!] Python 3.9+ not found. Install it, then re-run setup.bat:
  echo     winget install -e --id Python.Python.3.12
  echo     ^(check "Add python.exe to PATH" during install^)
  echo.
  echo     note: a bare "python" that prints "Python 2.x" does NOT count.
  pause
  exit /b 1
)
echo [0/3] using interpreter: %PYEXE%

if not exist "forward-venv\Scripts\python.exe" (
  echo [1/3] creating venv ...
  %PYEXE% -m venv forward-venv
  if errorlevel 1 (
    color 4F
    echo [!] venv creation failed.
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
%PYEXE% scripts\provision.py
if errorlevel 1 "forward-venv\Scripts\python.exe" scripts\provision.py

color
echo.
echo ============================================================
echo  [ok] Setup complete.
echo  Next: double-click "Aggregated 2API Gateway.bat"
echo  Then open http://127.0.0.1:7871/  - fill cloud API keys in "Key 配置".
echo  note: ports must be free - close any OTHER running instance first.
echo ============================================================
pause

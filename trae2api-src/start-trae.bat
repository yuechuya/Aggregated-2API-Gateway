@echo off
rem trae2api 启动脚本（TRAE SOLO 反代 :7867）
cd /d "%~dp0"
rem API key is generated on first run into trae.key (all2api.py reads the same file)
if exist "%~dp0trae.key" (set /p TW2A_API_KEY=<"%~dp0trae.key") else set TW2A_API_KEY=sk-local-trae
echo [trae2api] starting on :7867 ...
trae2api.exe

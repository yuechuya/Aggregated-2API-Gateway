@echo off
rem loomy2api 启动脚本（讯飞 Loomy 反代 :7870，config.json 为准）
cd /d "%~dp0"
set LOOMY2API_CONFIG=%~dp0config.json
echo [loomy2api] starting on 127.0.0.1:7870 ...
"D:\wb\项目部署\forward-venv\Scripts\python.exe" app.py

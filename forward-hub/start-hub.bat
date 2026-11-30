@echo off
cd /d "%~dp0"
echo [forward-hub] starting on http://127.0.0.1:7871/ ...
"..\forward-venv\Scripts\python.exe" summary_server.py
pause

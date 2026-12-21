@echo off
cd /d "%~dp0"
if "%LIVEDUB_DATA%"=="" set "LIVEDUB_DATA=J:\HDS-WORKER-3\UserProfile\TA-LiveDub Data"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "run.py"
) else (
    ".venv\Scripts\python.exe" "run.py"
)


@echo off
setlocal
cd /d "%~dp0"
set "DEMO_PYTHON=%USERPROFILE%\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%DEMO_PYTHON%" set "DEMO_PYTHON=python"
"%DEMO_PYTHON%" -B demo.py %*
if errorlevel 1 (
    echo FileLab 06 did not complete successfully.
    pause
    exit /b 1
)

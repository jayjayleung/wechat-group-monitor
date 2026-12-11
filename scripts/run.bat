@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0.."

set "PYTHONPATH=%CD%\src"
set "PYTHONIOENCODING=utf-8"

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

echo ============================================
echo  wxmon 守护循环   %DATE% %TIME%
echo  解释器: %PY%
echo ============================================

:loop
echo.
echo [%DATE% %TIME%] 启动监控...
"%PY%" -m wxmon app --minimized --no-browser
set "CODE=%ERRORLEVEL%"
echo [%DATE% %TIME%] 进程退出 (code=%CODE%)，10 秒后自动重启...
timeout /t 10 /nobreak >nul
goto loop

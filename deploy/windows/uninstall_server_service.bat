@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Run as administrator.
    pause
    exit /b 1
)
set "REPO_ROOT=%~dp0..\.."
for %%I in ("%REPO_ROOT%") do set "REPO_ROOT=%%~fI"
set "SERVER_DIR=%REPO_ROOT%\aegis_server"
set "VENV_DIR=%REPO_ROOT%\.venv"

sc.exe stop AegisNodeServer >nul 2>&1
timeout /t 2 /nobreak >nul
if exist "%VENV_DIR%\Scripts\python.exe" (
    pushd "%SERVER_DIR%"
    "%VENV_DIR%\Scripts\python.exe" -m app.service_win remove
    popd
) else (
    sc.exe delete AegisNodeServer
)
echo [OK] AegisNodeServer service uninstalled.
pause

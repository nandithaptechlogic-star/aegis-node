@echo off
setlocal

echo === AegisNode Agent Windows Service Uninstaller ===

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Administrator privileges are required. Right-click and "Run as administrator".
    pause
    exit /b 1
)

set "BUNDLE_ROOT=%~dp0.."
for %%I in ("%BUNDLE_ROOT%") do set "BUNDLE_ROOT=%%~fI"
if exist "%BUNDLE_ROOT%\aegis_agent\agent\main.py" goto :layout_bundle
set "AGENT_DIR=%BUNDLE_ROOT%"
for %%I in ("%BUNDLE_ROOT%\..\.venv") do set "VENV_DIR=%%~fI"
goto :do_uninstall

:layout_bundle
set "AGENT_DIR=%BUNDLE_ROOT%\aegis_agent"
set "VENV_DIR=%BUNDLE_ROOT%\venv"

:do_uninstall

sc.exe stop AegisNodeAgent >nul 2>&1
timeout /t 2 /nobreak >nul

if exist "%VENV_DIR%\Scripts\python.exe" (
    pushd "%AGENT_DIR%"
    "%VENV_DIR%\Scripts\python.exe" -m agent.service_win remove
    popd
) else (
    sc.exe delete AegisNodeAgent
)
schtasks /end /tn "AegisNodeAgent" >nul 2>&1
schtasks /delete /tn "AegisNodeAgent" /f >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and ($_.CommandLine -like '*aegis_agent*' -or $_.CommandLine -like '*agent.main*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

echo [OK] AegisNodeAgent service stopped and uninstalled.
pause

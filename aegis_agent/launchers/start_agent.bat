@echo off
setlocal
set "BUNDLE_ROOT=%~dp0.."
for %%I in ("%BUNDLE_ROOT%") do set "BUNDLE_ROOT=%%~fI"

if exist "%BUNDLE_ROOT%\aegis_agent\agent\main.py" goto :layout_bundle
set "AGENT_DIR=%BUNDLE_ROOT%"
set "CFG_FILE=%BUNDLE_ROOT%\agent.json"
for %%I in ("%BUNDLE_ROOT%\..\.venv") do set "VENV_DIR=%%~fI"
goto :check_agent

:layout_bundle
set "AGENT_DIR=%BUNDLE_ROOT%\aegis_agent"
set "CFG_FILE=%BUNDLE_ROOT%\config\agent.json"
set "VENV_DIR=%BUNDLE_ROOT%\venv"

:check_agent
if not exist "%AGENT_DIR%\agent\main.py" (
    echo [ERROR] Cannot find agent\main.py in "%AGENT_DIR%".
    pause
    exit /b 1
)

if exist "%CFG_FILE%" (
    set "AEGIS_AGENT_CONFIG=%CFG_FILE%"
)

if not "%~1"=="" goto :prepare_python

sc.exe query AegisNodeAgent >nul 2>&1
if %errorlevel% equ 0 goto :start_service

schtasks /query /tn "AegisNodeAgent" >nul 2>&1
if %errorlevel% equ 0 goto :start_task

goto :prepare_python

:start_service
sc.exe query AegisNodeAgent | findstr /I "RUNNING" >nul 2>&1
if %errorlevel% equ 0 (
    echo [OK] AegisNodeAgent service is already running in the background.
    timeout /t 2 /nobreak >nul
    exit /b 0
)
sc.exe start AegisNodeAgent
if %errorlevel% neq 0 (
    echo [ERROR] Failed to start AegisNodeAgent service. Try right-clicking start_agent.bat -^> "Run as administrator".
    pause
    exit /b 1
)
echo [OK] AegisNodeAgent service started in the background.
timeout /t 2 /nobreak >nul
exit /b 0

:start_task
schtasks /run /tn "AegisNodeAgent"
if %errorlevel% neq 0 (
    echo [ERROR] Failed to start AegisNodeAgent scheduled task. Try right-clicking start_agent.bat -^> "Run as administrator".
    pause
    exit /b 1
)
echo [OK] AegisNodeAgent background task started.
timeout /t 2 /nobreak >nul
exit /b 0

:prepare_python
if exist "%VENV_DIR%\Scripts\python.exe" (
    set "RUN_PY=%VENV_DIR%\Scripts\python.exe"
    goto :have_runtime
)

set "PY_TMP=%TEMP%\aegis_start_py.txt"
set "PY_EXE="
py -3 -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" > "%PY_TMP%" 2>nul
set /p PY_EXE=<"%PY_TMP%"
del "%PY_TMP%" >nul 2>&1
if defined PY_EXE if exist "%PY_EXE%" goto :have_python

set "PY_EXE="
python -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" > "%PY_TMP%" 2>nul
set /p PY_EXE=<"%PY_TMP%"
del "%PY_TMP%" >nul 2>&1
if defined PY_EXE if exist "%PY_EXE%" goto :have_python

echo [ERROR] Python 3.10+ was not found on this machine.
echo Install Python 3.10+ from https://www.python.org/downloads/windows/ with "Add python.exe to PATH" checked,
echo or disable the Windows Store "python.exe" App Execution Alias in Settings ^> Apps ^> Advanced app settings.
pause
exit /b 1

:have_python
"%PY_EXE%" -c "import psutil, requests" >nul 2>&1
if %errorlevel% equ 0 (
    set "RUN_PY=%PY_EXE%"
    goto :have_runtime
)

echo [INFO] Dependencies not installed yet. Creating venv and installing requirements...
"%PY_EXE%" -m venv "%VENV_DIR%"
if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [ERROR] Failed to create virtual environment in "%VENV_DIR%".
    pause
    exit /b 1
)
"%VENV_DIR%\Scripts\pip.exe" install -r "%AGENT_DIR%\requirements.txt"
if %errorlevel% neq 0 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)
set "RUN_PY=%VENV_DIR%\Scripts\python.exe"

:have_runtime
if not "%~1"=="" goto :run_foreground

powershell -NoProfile -Command "if (Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and ($_.CommandLine -like '*aegis_agent*' -or $_.CommandLine -like '*agent.main*') }) { exit 0 } else { exit 1 }" >nul 2>&1
if %errorlevel% equ 0 (
    echo [OK] AegisNodeAgent is already running in the background.
    timeout /t 2 /nobreak >nul
    exit /b 0
)

for %%I in ("%RUN_PY%") do set "RUN_PYW=%%~dpIpythonw.exe"
cd /d "%AGENT_DIR%"
if exist "%RUN_PYW%" (
    start "" "%RUN_PYW%" "%AGENT_DIR%\agent\main.py"
) else (
    start /min "" "%RUN_PY%" "%AGENT_DIR%\agent\main.py"
)
echo [OK] AegisNodeAgent started in the background.
echo Logs: "%AGENT_DIR%\logs\aegis_agent.log"
timeout /t 2 /nobreak >nul
exit /b 0

:run_foreground
cd /d "%AGENT_DIR%"
"%RUN_PY%" -m agent.main %*
set "EXIT_CODE=%errorlevel%"
if %EXIT_CODE% neq 0 (
    echo.
    echo [ERROR] Agent exited with code %EXIT_CODE%.
    pause
    exit /b %EXIT_CODE%
)

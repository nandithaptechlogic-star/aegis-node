@echo off
setlocal

echo === AegisNode Agent Windows Service Installer ===

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Administrator privileges are required to install a Windows Service.
    echo Right-click install_windows.bat and select "Run as administrator".
    pause
    exit /b 1
)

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
    echo [ERROR] Cannot find aegis_agent files in "%AGENT_DIR%".
    pause
    exit /b 1
)

set "PY_TMP=%TEMP%\aegis_agent_py.txt"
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
echo [1/4] Creating Python virtual environment in "%VENV_DIR%"...
if not exist "%VENV_DIR%\Scripts\python.exe" (
    "%PY_EXE%" -m venv "%VENV_DIR%"
)
if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [ERROR] Failed to create virtual environment in "%VENV_DIR%".
    pause
    exit /b 1
)

echo [2/4] Installing AegisNode Agent dependencies...
"%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
"%VENV_DIR%\Scripts\pip.exe" install -r "%AGENT_DIR%\requirements.txt"
if %errorlevel% neq 0 (
    echo [ERROR] Dependency installation failed. Check internet/LAN access or pip cache.
    pause
    exit /b 1
)

"%VENV_DIR%\Scripts\python.exe" -c "import win32serviceutil" >nul 2>&1
if %errorlevel% equ 0 goto :have_pywin32
echo [INFO] Installing pywin32 for Windows Service support...
"%VENV_DIR%\Scripts\pip.exe" install "pywin32>=306"
if %errorlevel% neq 0 (
    echo [ERROR] Failed to install pywin32.
    pause
    exit /b 1
)

:have_pywin32
set "BASE_PY_DIR="
"%VENV_DIR%\Scripts\python.exe" -c "import sys; print(sys.base_prefix)" > "%PY_TMP%" 2>nul
set /p BASE_PY_DIR=<"%PY_TMP%"
del "%PY_TMP%" >nul 2>&1
if defined BASE_PY_DIR if exist "%BASE_PY_DIR%\python3*.dll" (
    copy /Y "%BASE_PY_DIR%\python3*.dll" "%VENV_DIR%\" >nul 2>&1
    copy /Y "%BASE_PY_DIR%\python3*.dll" "%VENV_DIR%\Scripts\" >nul 2>&1
)
if exist "%VENV_DIR%\Lib\site-packages\win32\pythonservice.exe" (
    copy /Y "%VENV_DIR%\Lib\site-packages\win32\pythonservice.exe" "%VENV_DIR%\pythonservice.exe" >nul 2>&1
    copy /Y "%VENV_DIR%\Lib\site-packages\win32\pythonservice.exe" "%VENV_DIR%\Scripts\pythonservice.exe" >nul 2>&1
)
if exist "%VENV_DIR%\Lib\site-packages\pywin32_system32\*.dll" (
    copy /Y "%VENV_DIR%\Lib\site-packages\pywin32_system32\*.dll" "%VENV_DIR%\" >nul 2>&1
    copy /Y "%VENV_DIR%\Lib\site-packages\pywin32_system32\*.dll" "%VENV_DIR%\Scripts\" >nul 2>&1
)
if exist "%VENV_DIR%\Scripts\pywin32_postinstall.py" (
    "%VENV_DIR%\Scripts\python.exe" "%VENV_DIR%\Scripts\pywin32_postinstall.py" -install >nul 2>&1
)
if exist "%CFG_FILE%" (
    set "AEGIS_AGENT_CONFIG=%CFG_FILE%"
)
if not exist "%AGENT_DIR%\logs" mkdir "%AGENT_DIR%\logs"
set "AEGIS_AGENT_LOG_DIR=%AGENT_DIR%\logs"

echo [3/4] Installing Windows Service "AegisNodeAgent" (Automatic Startup)...
pushd "%AGENT_DIR%"
"%VENV_DIR%\Scripts\python.exe" -m agent.service_win stop >nul 2>&1
"%VENV_DIR%\Scripts\python.exe" -m agent.service_win remove >nul 2>&1
"%VENV_DIR%\Scripts\python.exe" -m agent.service_win --startup auto install
if %errorlevel% neq 0 (
    popd
    echo [ERROR] Failed to register AegisNodeAgent service.
    pause
    exit /b 1
)
popd

sc.exe failure AegisNodeAgent reset= 86400 actions= restart/5000/restart/10000/restart/30000 >nul 2>&1

echo [4/4] Starting AegisNodeAgent service...
sc.exe start AegisNodeAgent
if %errorlevel% equ 0 (
    schtasks /delete /tn "AegisNodeAgent" /f >nul 2>&1
    goto :install_success
)

echo [WARN] Windows Service start returned an error; switching to silent background Scheduled Task...
pushd "%AGENT_DIR%"
"%VENV_DIR%\Scripts\python.exe" -m agent.service_win remove >nul 2>&1
popd
sc.exe delete AegisNodeAgent >nul 2>&1
schtasks /create /tn "AegisNodeAgent" /tr "\"%VENV_DIR%\Scripts\pythonw.exe\" \"%AGENT_DIR%\agent\main.py\"" /sc onlogon /rl highest /f >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Failed to register AegisNodeAgent background task. Check "%AGENT_DIR%\logs\aegis_agent.log".
    pause
    exit /b 1
)
schtasks /run /tn "AegisNodeAgent" >nul 2>&1
if %errorlevel% neq 0 (
    echo [WARN] Background task registered for auto-start on login, but immediate start returned an error.
    pause
    exit /b 1
)

:install_success
echo.
echo [SUCCESS] AegisNodeAgent is installed, set to Automatic startup, and running silently in the background.
echo Logs: "%AGENT_DIR%\logs\aegis_agent.log"
echo Config: "%CFG_FILE%"
pause

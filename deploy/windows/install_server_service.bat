@echo off
setlocal enabledelayedexpansion

echo === AegisNode Central Server Windows Service Installer ===

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Administrator privileges are required. Right-click and "Run as administrator".
    pause
    exit /b 1
)

set "REPO_ROOT=%~dp0..\.."
for %%I in ("%REPO_ROOT%") do set "REPO_ROOT=%%~fI"
set "SERVER_DIR=%REPO_ROOT%\aegis_server"
set "VENV_DIR=%REPO_ROOT%\.venv"

if not exist "%SERVER_DIR%\app\main.py" (
    echo [ERROR] Server entry point not found in "%SERVER_DIR%\app\main.py".
    pause
    exit /b 1
)

set "PY_TMP=%TEMP%\aegis_srv_py.txt"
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
echo [1/4] Preparing virtual environment in "%VENV_DIR%"...
if not exist "%VENV_DIR%\Scripts\python.exe" (
    "%PY_EXE%" -m venv "%VENV_DIR%"
)
if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [ERROR] Failed to create .venv in "%VENV_DIR%".
    pause
    exit /b 1
)

echo [2/4] Installing server dependencies...
"%VENV_DIR%\Scripts\pip.exe" install -r "%SERVER_DIR%\requirements.txt"
if %errorlevel% neq 0 (
    echo [ERROR] pip install failed.
    pause
    exit /b 1
)

if not exist "%REPO_ROOT%\.env" (
    if exist "%REPO_ROOT%\.env.example" (
        copy "%REPO_ROOT%\.env.example" "%REPO_ROOT%\.env" >nul
        echo [INFO] Created "%REPO_ROOT%\.env" from .env.example.
        echo [WARN] Review "%REPO_ROOT%\.env" and set strong AEGIS_ADMIN_PASSWORD, AEGIS_SECRET_KEY, and AEGIS_ENROLL_KEY!
    )
)

if not exist "%SERVER_DIR%\logs" mkdir "%SERVER_DIR%\logs"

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

echo [3/4] Installing Windows Service "AegisNodeServer" (Automatic Startup)...
pushd "%SERVER_DIR%"
"%VENV_DIR%\Scripts\python.exe" -m app.service_win stop >nul 2>&1
"%VENV_DIR%\Scripts\python.exe" -m app.service_win remove >nul 2>&1
"%VENV_DIR%\Scripts\python.exe" -m app.service_win --startup auto install
if %errorlevel% neq 0 (
    popd
    echo [ERROR] Service installation failed.
    pause
    exit /b 1
)
popd

sc.exe failure AegisNodeServer reset= 86400 actions= restart/5000/restart/10000/restart/30000 >nul 2>&1

echo [4/4] Opening firewall rule (TCP 8000 private/local) and starting service...
netsh advfirewall firewall show rule name="AegisNode Server 8000" >nul 2>&1
if %errorlevel% neq 0 (
    netsh advfirewall firewall add rule name="AegisNode Server 8000" dir=in action=allow protocol=TCP localport=8000 profile=private >nul 2>&1
)

sc.exe start AegisNodeServer
if %errorlevel% neq 0 (
    echo [ERROR] Service installed but failed to start. Check "%SERVER_DIR%\logs\aegis_server.log" and Windows Event Viewer.
    pause
    exit /b 1
)

echo.
echo [SUCCESS] AegisNodeServer is installed, set to Automatic startup on boot, and running!
echo Logs: "%SERVER_DIR%\logs\aegis_server.log"
echo Open your browser to http://127.0.0.1:8000 (or your LAN IP on port 8000).
pause

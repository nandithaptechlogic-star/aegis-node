@echo off
setlocal

echo === Stopping AegisNode Agent ===

sc.exe query AegisNodeAgent >nul 2>&1
if %errorlevel% equ 0 sc.exe stop AegisNodeAgent >nul 2>&1

schtasks /query /tn "AegisNodeAgent" >nul 2>&1
if %errorlevel% equ 0 schtasks /end /tn "AegisNodeAgent" >nul 2>&1

powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and ($_.CommandLine -like '*aegis_agent*' -or $_.CommandLine -like '*agent.main*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

timeout /t 1 /nobreak >nul
powershell -NoProfile -Command "if (Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and ($_.CommandLine -like '*aegis_agent*' -or $_.CommandLine -like '*agent.main*') }) { exit 1 } else { exit 0 }" >nul 2>&1
if %errorlevel% neq 0 (
    echo [WARN] Could not stop an elevated AegisNodeAgent process. Right-click stop_agent.bat -^> "Run as administrator".
    pause
    exit /b 1
)

echo [OK] AegisNodeAgent is stopped and will stay stopped until started again.
timeout /t 2 /nobreak >nul

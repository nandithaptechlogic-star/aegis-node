@echo off
sc.exe stop AegisNodeServer >nul 2>&1
timeout /t 3 /nobreak >nul
sc.exe start AegisNodeServer
if %errorlevel% neq 0 pause

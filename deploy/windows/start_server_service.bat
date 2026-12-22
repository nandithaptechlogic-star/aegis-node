@echo off
sc.exe start AegisNodeServer
if %errorlevel% neq 0 pause

@echo off
sc.exe stop AegisNodeServer
if %errorlevel% neq 0 pause

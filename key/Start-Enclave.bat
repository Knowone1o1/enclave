@echo off
rem Starts Enclave with no console window. Problems show as a small pop-up.
rem To see the details, use Enclave\Start-with-details.bat instead.
cd /d "%SystemRoot%"
start "" wscript.exe "%~dp0Enclave\start-hidden.vbs"

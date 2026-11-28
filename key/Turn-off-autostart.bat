@echo off
title Enclave autostart
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart.ps1" -Uninstall
pause

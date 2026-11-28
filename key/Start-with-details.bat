@echo off
rem Starts Enclave with its console visible, to see what went wrong.
title Enclave (details)
cd /d "%SystemRoot%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"

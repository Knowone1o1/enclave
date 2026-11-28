' Starts Enclave's launcher with no window (Start-Enclave.bat runs this).
' conhost --headless: with Windows Terminal as the default terminal, PowerShell's own
' -WindowStyle Hidden is ignored and a window shows; a headless console never does.
Dim here: here = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & here & "\start.ps1"" -Auto", 0, False

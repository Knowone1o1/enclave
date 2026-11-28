<#
  autostart.ps1 - start Enclave by itself when YOUR key is plugged into THIS laptop.

  Windows never runs programs from a USB drive on its own (that's how USB viruses
  used to spread), so this installs a tiny helper on this laptop, for this user only:
    %LOCALAPPDATA%\EnclaveLauncher\autostart.ps1   a copy of this script (the watcher)
    %LOCALAPPDATA%\EnclaveLauncher\paired.txt      fingerprints (SHA-256) of the keys you paired
    Startup folder\Enclave autostart.vbs           starts the watcher, hidden, when you sign in
  No admin rights, no personal data, nothing else is changed.

  The watcher only starts Enclave from a drive whose Enclave\key-id.txt matches a paired
  fingerprint, so a random USB stick with an "Enclave" folder on it is ignored.
  Plug the key in (or sign in with it plugged in) -> Enclave opens.
  Pull the key out -> its window and everything started from it are closed.

  Turn on:   double-click Enclave\Turn-on-autostart.bat on the key
  Turn off:  double-click Enclave\Turn-off-autostart.bat (or run this with -Uninstall)
#>
param([switch]$Install, [switch]$Uninstall, [switch]$Watch)

$ErrorActionPreference = "Stop"
$Home_   = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "EnclaveLauncher"
$Paired  = Join-Path $Home_ "paired.txt"
$Watcher = Join-Path $Home_ "autostart.ps1"
$Startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Enclave autostart.vbs"

function Get-Fingerprint([string]$file) {
    $bytes = [IO.File]::ReadAllBytes($file)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace "-", "").ToLower() }
    finally { $sha.Dispose() }
}

function Stop-Watchers {
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*EnclaveLauncher*autostart.ps1*-Watch*" -and $_.ProcessId -ne $PID } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

# ------------------------------------------------------------------ turn on
if ($Install) {
    $keyRoot = Split-Path -Parent $MyInvocation.MyCommand.Path       # ...\Enclave on the key
    $idFile  = Join-Path $keyRoot "key-id.txt"
    if (!(Test-Path $idFile)) {
        # a random id for this key; only its fingerprint is kept on the laptop
        $rnd = New-Object byte[] 32
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($rnd); $rng.Dispose()
        [IO.File]::WriteAllText($idFile, ([BitConverter]::ToString($rnd) -replace "-", "").ToLower())
        (Get-Item $idFile).Attributes = "Hidden"
    }
    $fp = Get-Fingerprint $idFile

    New-Item -ItemType Directory -Force $Home_ | Out-Null
    Stop-Watchers
    Copy-Item $MyInvocation.MyCommand.Path $Watcher -Force          # the watcher runs from the laptop, never from a drive
    $known = @(); if (Test-Path $Paired) { $known = @(Get-Content $Paired | Where-Object { $_ }) }
    if ($known -notcontains $fp) { Add-Content $Paired $fp }

    # conhost --headless: no window even when Windows Terminal is the default terminal
    $cmd = "conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File ""$Watcher"" -Watch"
    Set-Content $Startup ('CreateObject("WScript.Shell").Run "' + $cmd.Replace('"', '""') + '", 0, False') -Encoding ASCII
    Start-Process wscript.exe -ArgumentList "`"$Startup`""

    Write-Host ""
    Write-Host "Autostart is on for this key on this laptop." -ForegroundColor Green
    Write-Host "Enclave opens now, and from now on every time you plug this key in."
    Write-Host "Pulling the key out closes Enclave."
    Write-Host "To stop it: double-click Turn-off-autostart.bat in the Enclave folder on the key."
    exit 0
}

# ------------------------------------------------------------------ turn off
if ($Uninstall) {
    Stop-Watchers
    Remove-Item $Startup -Force -ErrorAction SilentlyContinue
    Remove-Item $Home_ -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "Autostart is off. Nothing of it is left on this laptop." -ForegroundColor Green
    exit 0
}

# ------------------------------------------------------------------ the watcher
if ($Watch) {
    $created = $false
    $mutex = New-Object Threading.Mutex($true, "Local\EnclaveAutostart", [ref]$created)
    if (!$created) { exit 0 }                                        # already running

    function Get-Roots { @([IO.DriveInfo]::GetDrives() | Where-Object { $_.IsReady } | ForEach-Object { $_.RootDirectory.FullName }) }
    function Test-PairedKey([string]$root) {
        $idFile = Join-Path $root "Enclave\key-id.txt"
        if (!(Test-Path $idFile) -or !(Test-Path (Join-Path $root "Enclave\start.ps1"))) { return $false }
        if ((Get-Item $idFile -Force).Length -gt 1024) { return $false }
        if (!(Test-Path $Paired)) { return $false }
        $fp = Get-Fingerprint $idFile
        return @(Get-Content $Paired) -contains $fp
    }
    function Get-KeyProcesses([string]$root) {
        # everything started from the key: the engine and Python (run from the key), the
        # Enclave window (its profile lives on the key) and the launcher console
        $dir = Join-Path $root "Enclave"
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessId -ne $PID -and (
                ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($dir, [StringComparison]::OrdinalIgnoreCase)) -or
                ($_.CommandLine -and $_.CommandLine.IndexOf($dir, [StringComparison]::OrdinalIgnoreCase) -ge 0))
        }
    }
    function Test-Running([string]$root) {
        # Enclave itself: the engine/Python on the key, or its launcher (not this setup script)
        [bool](Get-KeyProcesses $root | Where-Object {
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith((Join-Path $root "Enclave"), [StringComparison]::OrdinalIgnoreCase)) -or
            ($_.CommandLine -and $_.CommandLine -like "*\Enclave\start.ps1*") })
    }
    function Start-Key([string]$root) {
        $start = Join-Path $root "Enclave\start.ps1"
        Start-Process conhost.exe -WindowStyle Hidden -WorkingDirectory $env:SystemRoot -ArgumentList @(
            "--headless", "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$start`"", "-Auto")
    }
    function Stop-Key([string]$root) {
        # the key was pulled out: close its window and anything left from it (unplug = gone)
        Get-KeyProcesses $root | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }

    $seen = @{}      # drives we've looked at
    $keys = @{}      # paired keys plugged in now -> rounds they've been missing
    while ($true) {
        try {
            $now = Get-Roots
            foreach ($r in @($keys.Keys)) {
                if ($now -contains $r) { $keys[$r] = 0; continue }
                $keys[$r]++
                if ($keys[$r] -ge 2) {                               # gone for 2 checks, not a hiccup
                    Stop-Key $r; $keys.Remove($r); $seen.Remove($r)
                }
            }
            foreach ($r in @($seen.Keys)) { if ($now -notcontains $r -and !$keys.ContainsKey($r)) { $seen.Remove($r) } }
            foreach ($r in $now) {
                if ($seen.ContainsKey($r)) { continue }
                $seen[$r] = $true
                if (Test-PairedKey $r) {
                    $keys[$r] = 0
                    if (!(Test-Running $r)) { Start-Key $r }          # not already running from it
                }
            }
        } catch { }                                                   # a drive vanished mid-check: try again next round
        Start-Sleep -Seconds 2
    }
}

Write-Host "Use -Install, -Uninstall or -Watch."

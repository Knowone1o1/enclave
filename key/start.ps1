# Enclave launcher - runs entirely from the key.
# Started by Start-Enclave.bat in the key's root folder (hidden, -Auto) or by
# Enclave\Start-with-details.bat (console visible, for troubleshooting).
# Everything (engine, models, temp files, memory vault) stays on the key;
# when you quit, the engine is stopped and temp files are deleted.

param([switch]$Auto)   # -Auto: started by the plug-in helper (console hidden, closes by itself)

# With -Auto the console is hidden, so anything the user must see goes to a small pop-up
# instead of waiting for Enter in a window nobody can see.
function Tell-User([string]$msg, [switch]$Problem) {
    if ($Auto) {
        $icon = if ($Problem) { 48 } else { 64 }     # warning / info
        try { (New-Object -ComObject WScript.Shell).Popup($msg, 0, "Enclave", $icon) | Out-Null } catch {}
    } else {
        Read-Host "Press Enter to close"
    }
}

# How many prompts the engine keeps ready at once ("slots"). With 2, chat and agent mode each
# keep their own cached prompt, so switching between them doesn't start from zero (task 41).
# Read from "ollama_parallel" in config.json; missing or odd values fall back to 1 (Ollama's
# own default), and at most 4 because every slot needs its own memory.
function Get-OllamaParallel([string]$ConfigPath) {
    try {
        $c = Get-Content $ConfigPath -Raw -ErrorAction Stop | ConvertFrom-Json
        $n = 0
        if ($null -ne $c.ollama_parallel -and $c.ollama_parallel -isnot [bool] -and
            [int]::TryParse([string]$c.ollama_parallel, [ref]$n) -and $n -ge 1) {
            return [Math]::Min($n, 4)
        }
    } catch {}
    return 1
}

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path      # ...\Enclave on the key
$t0 = Get-Date

# ---- pick the right engine for this computer
$arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "amd64" }
$py     = Join-Path $Root "runtime\python-$arch\python.exe"
$ollama = Join-Path $Root "runtime\ollama-$arch\ollama.exe"
if (!(Test-Path $py) -or !(Test-Path $ollama)) {
    Write-Host "This Enclave key doesn't support this kind of Windows PC yet ($arch)." -ForegroundColor Yellow
    Write-Host "Rebuild the key with make_key.ps1 -IncludeX64 to add it."
    Tell-User "This Enclave key doesn't support this kind of Windows PC yet ($arch). Rebuild the key with make_key.ps1 -IncludeX64." -Problem
    exit 1
}

# ---- already running from this key (window was closed)? Just show the window again.
$tmp = Join-Path $Root "tmp"
$runFile = Join-Path $tmp "enclave-running.json"
if (Test-Path $runFile) {
    try {
        $run = Get-Content $runFile -Raw | ConvertFrom-Json
        Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$($run.port)/api/wake" -TimeoutSec 5 `
            -Headers @{ "X-Enclave-Wake" = $run.wake } -ContentType "application/json" -Body "{}" | Out-Null
        exit 0
    } catch {
        Remove-Item $runFile -Force -ErrorAction SilentlyContinue   # left over from a crash: start fresh
    }
}

# ---- remember what the host looked like, to prove we left no traces
$realHome  = [Environment]::GetFolderPath("UserProfile")
$realLocal = [Environment]::GetFolderPath("LocalApplicationData")
$watch = @("$realHome\.ollama", "$realLocal\Ollama", "$realLocal\Temp\ollama*")
function Snapshot { $watch | ForEach-Object { (Get-Item $_ -ErrorAction SilentlyContinue | ForEach-Object { "$($_.FullName)|$($_.LastWriteTimeUtc.Ticks)" }) } }
$before = Snapshot

# ---- keep every file the engine writes on the key
$keyHome = Join-Path $Root "home"
New-Item -ItemType Directory -Force $tmp, $keyHome, "$keyHome\AppData\Local", "$keyHome\AppData\Roaming" | Out-Null

$port = 11435   # not Ollama's usual 11434, so we never clash with an Ollama on this PC
$env:OLLAMA_HOST        = "127.0.0.1:$port"
$env:OLLAMA_MODELS      = Join-Path $Root "models"
$env:OLLAMA_KEEP_ALIVE  = "24h"   # stays loaded while Enclave runs in the background
$env:TEMP = $tmp; $env:TMP = $tmp
$env:USERPROFILE  = $keyHome
$env:HOME         = $keyHome
$env:LOCALAPPDATA = "$keyHome\AppData\Local"
$env:APPDATA      = "$keyHome\AppData\Roaming"
$env:KEYSTONE_HOME        = Join-Path $Root "data"
$env:KEYSTONE_ON_KEY      = "1"   # the window offers "Eject key"
$env:KEYSTONE_CONFIG      = Join-Path $Root "config.json"
$env:KEYSTONE_OLLAMA_HOST = "http://127.0.0.1:$port"
$env:OLLAMA_NUM_PARALLEL  = [string](Get-OllamaParallel $env:KEYSTONE_CONFIG)
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONNOUSERSITE        = "1"

function Eject-Key {
    # Settings -> Eject key: everything from the key has stopped; now let Windows finish writing
    # and eject it, so it isn't marked "damaged" when pulled out.
    $drive = Split-Path -Qualifier $Root                     # e.g. D:
    Set-Location $env:SystemRoot
    [Environment]::CurrentDirectory = $env:SystemRoot        # nothing of ours may keep the key busy
    Start-Sleep -Milliseconds 800
    try { (New-Object -ComObject Shell.Application).Namespace(17).ParseName($drive).InvokeVerb("Eject") } catch {}
    for ($i = 0; $i -lt 10 -and (Test-Path "$drive\"); $i++) { Start-Sleep -Milliseconds 500 }
    $msg = if (Test-Path "$drive\") {
        "Couldn't eject the key: something else is using it (close File Explorer windows showing $drive). Then eject it from the taskbar."
    } else { "Safe to unplug your Enclave key." }
    # shown by a separate process, so it stays up after the key (and this script) are gone
    $cmd = "(New-Object -ComObject WScript.Shell).Popup('" + $msg.Replace("'", "''") + "', 10, 'Enclave', 64) | Out-Null"
    Start-Process conhost.exe -WindowStyle Hidden -WorkingDirectory $env:SystemRoot `
        -ArgumentList @("--headless", "powershell.exe", "-NoProfile", "-Command", $cmd)
}

function Stop-Engine {
    # stop the engine and any helper processes it started from the key
    Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force -ErrorAction SilentlyContinue
}

Write-Host "Starting Enclave engine..." -ForegroundColor Cyan
$engine = Start-Process -FilePath $ollama -ArgumentList "serve" -NoNewWindow -PassThru `
    -RedirectStandardOutput "$tmp\engine.out.log" -RedirectStandardError "$tmp\engine.err.log"

try {
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        try { Invoke-RestMethod "http://127.0.0.1:$port/api/tags" -TimeoutSec 2 | Out-Null; $ready = $true; break }
        catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $ready) {
        Write-Host "The engine didn't start. Details are in $tmp\engine.err.log" -ForegroundColor Red
        Tell-User "Enclave's engine didn't start. Double-click Start-with-details.bat in the Enclave folder on the key to see the details." -Problem; exit 1
    }
    $secs = [int]((Get-Date) - $t0).TotalSeconds
    Write-Host "Engine ready after $secs s." -ForegroundColor Cyan

    # tray icon at the bottom right of the taskbar (closes itself when Enclave stops)
    $trayScript = Join-Path $Root "tray.ps1"
    if (Test-Path $trayScript) {
        try {
            Start-Process conhost.exe -WindowStyle Hidden -WorkingDirectory $env:SystemRoot -ArgumentList @(
                "--headless", "powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                "-File", "`"$trayScript`"", "-Root", "`"$Root`"")
        } catch {}
    }

    Set-Location (Join-Path $Root "app")
    & $py -m keystone
    $appExit = $LASTEXITCODE
}
finally {
    Write-Host "`nShutting down..." -ForegroundColor Cyan
    Stop-Engine
    Start-Sleep -Milliseconds 500
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

    $after = Snapshot
    $clean = (@($before) -join ";") -eq (@($after) -join ";")
    if (!$clean) {
        Write-Host "Warning: Ollama-related folders on this PC changed while Enclave ran:" -ForegroundColor Yellow
        @($after) | ForEach-Object { Write-Host "  $_" }
    } else {
        Write-Host "No traces left on this PC. You can unplug the key." -ForegroundColor Green
    }
    if ($appExit -eq 75) { Eject-Key; exit 0 }                    # Settings -> Eject key
    if (!$Auto) { Read-Host "Press Enter to close" }
    elseif (!$clean) {                 # plug-in start: close quietly when all is well
        Tell-User ("Enclave closed, but these folders on this PC changed while it ran:`n" + (@($after) -join "`n")) -Problem
    } elseif ($appExit) {
        Tell-User "Enclave stopped with an error. Double-click Start-with-details.bat in the Enclave folder on the key to see the details." -Problem
    }
}

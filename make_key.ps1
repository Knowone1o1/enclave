<#
  make_key.ps1 - turn a USB drive (or any folder) into an Enclave key.

  Run once from the keystone project folder:
    powershell -ExecutionPolicy Bypass -File .\make_key.ps1 -Target E:\
  To test without a USB drive, use a folder:
    powershell -ExecutionPolicy Bypass -File .\make_key.ps1 -Target C:\EnclaveKeyTest

  What ends up on the key:
    Start-Enclave.bat          double-click this to start
    Enclave\app\               the assistant's code
    Enclave\runtime\           portable Python + portable Ollama (per Windows type)
    Enclave\models\            the language model + memory-search model
    Enclave\data\              your encrypted memory vault, calendar, files
    Enclave\config.json
    Enclave\Turn-on-autostart.bat   optional: open Enclave by itself when this key is plugged in

  Options:
    -IncludeX64      also add support for regular Intel/AMD Windows PCs (~2 GB extra download)
    -NoData          start the key with an empty vault instead of copying yours
#>
param(
    [Parameter(Mandatory = $true)][string]$Target,
    [switch]$IncludeX64,
    [switch]$NoData,
    [string]$Model = "qwen3:4b-instruct-2507-q4_K_M",
    [string]$EmbedModel = "nomic-embed-text",
    [string]$PythonVersion = "3.12.10"
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"          # makes downloads much faster in PowerShell 5
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Src = Split-Path -Parent $MyInvocation.MyCommand.Path   # the keystone project folder
$K = Join-Path $Target "Enclave"
$dl = Join-Path $env:TEMP "enclave-build"
New-Item -ItemType Directory -Force $K, "$K\app", "$K\runtime", "$K\models", "$K\data", $dl | Out-Null

function Step($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }
function Fetch($url, $file) {
    if (!(Test-Path $file)) {
        Write-Host "   downloading $url"
        Invoke-WebRequest $url -OutFile $file -UseBasicParsing
    }
}

# ---------------------------------------------------------------- 0. Enclave must be closed
# Rebuilding replaces python.exe / ollama.exe on the key; Windows can't do that while they run
# (e.g. autostart opened Enclave when the key was plugged in).
$keyFull = [IO.Path]::GetFullPath($K).TrimEnd('\') + '\'
$running = Get-Process -ErrorAction SilentlyContinue | Where-Object {
    try { $_.Path -and $_.Path.StartsWith($keyFull, [StringComparison]::OrdinalIgnoreCase) } catch { $false } }
if ($running) {
    $names = ($running | Select-Object -ExpandProperty ProcessName -Unique) -join ", "
    Write-Host "`nEnclave is still running from this key ($names)." -ForegroundColor Yellow
    Write-Host "Open Enclave, go to Settings -> Quit Enclave (closing the window keeps it running), wait a few seconds, then run this again." -ForegroundColor Yellow
    exit 1
}

# ---------------------------------------------------------------- 1. app
Step "Copying the Enclave app"
Remove-Item "$K\app\keystone" -Recurse -Force -ErrorAction SilentlyContinue
Copy-Item "$Src\keystone" "$K\app\keystone" -Recurse
Get-ChildItem "$K\app" -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

$cfg = Get-Content "$Src\config.json" -Raw | ConvertFrom-Json
$cfg.models.fast = $Model; $cfg.models.smart = $Model; $cfg.models.vision = $Model
$cfg.embed_model = $EmbedModel
$cfg.backend = "ollama"
$cfg.files_root = ""
$cfg | ConvertTo-Json -Depth 5 | Set-Content "$K\config.json" -Encoding ASCII

Copy-Item "$Src\key\start.ps1" "$K\start.ps1" -Force
Copy-Item "$Src\key\autostart.ps1", "$Src\key\Turn-on-autostart.bat", "$Src\key\Turn-off-autostart.bat", "$Src\key\start-hidden.vbs", "$Src\key\Start-with-details.bat", "$Src\key\tray.ps1" $K -Force
Copy-Item "$Src\key\Start-Enclave.bat" (Join-Path $Target "Start-Enclave.bat") -Force
# Mac launcher (task 12): works once the Mac engine is on the key, see docs/MAC.md
Copy-Item "$Src\key\start.command" "$K\start.command" -Force
Copy-Item "$Src\key\Start-Enclave-Mac.command" (Join-Path $Target "Start-Enclave-Mac.command") -Force

# exFAT/FAT32 has no change journal: pulled out without ejecting, Windows then calls it damaged
# and asks to "Scan and fix". NTFS recovers by itself. Only a warning; we never reformat.
try {
    $fs = (Get-Volume -FilePath $Target -ErrorAction Stop).FileSystemType
    if ($fs -match "FAT") {
        Write-Host "`n   Note: this key is formatted $fs. Pulling it out without 'Eject key' makes Windows" -ForegroundColor Yellow
        Write-Host "   say it's damaged. Use Settings -> Eject key, or reformat it as NTFS (see README)." -ForegroundColor Yellow
    }
} catch {}

# ---------------------------------------------------------------- 2. runtimes
$archs = @("arm64"); if ($IncludeX64) { $archs += "amd64" }
$pyTag = ($PythonVersion.Split(".")[0..1] -join "")       # 3.12.10 -> 312

foreach ($a in $archs) {
    Step "Portable Python for $a Windows"
    $zip = "$dl\python-$PythonVersion-embed-$a.zip"
    Fetch "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-$a.zip" $zip
    $pyDir = "$K\runtime\python-$a"
    Remove-Item $pyDir -Recurse -Force -ErrorAction SilentlyContinue
    Expand-Archive $zip $pyDir -Force
    # tell the embedded Python where the app and its libraries live
    @("python$pyTag.zip", ".", "..\lib-$a", "..\..\app") | Set-Content "$pyDir\python$pyTag._pth" -Encoding ASCII

    Step "Python libraries for $a Windows"
    $plat = if ($a -eq "arm64") { "win_arm64" } else { "win_amd64" }
    $libDir = "$K\runtime\lib-$a"
    Remove-Item $libDir -Recurse -Force -ErrorAction SilentlyContinue
    & python -m pip install --quiet --target $libDir --platform $plat --only-binary=:all: `
        --python-version ($PythonVersion.Split(".")[0..1] -join ".") --implementation cp `
        -r "$Src\requirements.txt"
    if ($LASTEXITCODE -ne 0) { throw "Couldn't download the Python libraries for $a." }

    Step "Portable Ollama engine for $a Windows"
    $ozip = "$dl\ollama-windows-$a.zip"
    Fetch "https://github.com/ollama/ollama/releases/latest/download/ollama-windows-$a.zip" $ozip
    $oDir = "$K\runtime\ollama-$a"
    Remove-Item $oDir -Recurse -Force -ErrorAction SilentlyContinue
    Expand-Archive $ozip $oDir -Force
}

# ---------------------------------------------------------------- 3. models
Step "Copying models from this PC's Ollama (no re-download needed)"
$store = if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { "$env:USERPROFILE\.ollama\models" }

function Copy-Model($name) {
    $parts = $name.Split(":"); $repo = $parts[0]; $tag = if ($parts.Count -gt 1) { $parts[1] } else { "latest" }
    $ns = if ($repo.Contains("/")) { $repo } else { "library/$repo" }
    $rel = "manifests\registry.ollama.ai\$($ns.Replace('/', '\'))\$tag"
    if (!(Test-Path "$store\$rel")) {
        Write-Host "   $name isn't downloaded on this PC yet - pulling it first"
        & ollama pull $name
        if ($LASTEXITCODE -ne 0) { throw "Couldn't download $name" }
    }
    $man = Get-Content "$store\$rel" -Raw | ConvertFrom-Json
    $digests = @($man.config.digest) + @($man.layers | ForEach-Object { $_.digest })
    New-Item -ItemType Directory -Force "$K\models\blobs", (Split-Path "$K\models\$rel") | Out-Null
    foreach ($d in $digests) {
        $blob = $d.Replace(":", "-")
        if (!(Test-Path "$K\models\blobs\$blob")) {
            Write-Host "   copying $blob"
            Copy-Item "$store\blobs\$blob" "$K\models\blobs\$blob"
        }
    }
    Copy-Item "$store\$rel" "$K\models\$rel" -Force
    Write-Host "   $name ready"
}
Copy-Model $Model
Copy-Model $EmbedModel

# ---------------------------------------------------------------- 4. your data
if ($NoData) {
    Step "Starting with an empty vault (you'll create a PIN on first launch)"
} elseif (Test-Path "$K\data\vault.db") {
    Step "Keeping the memory vault that's already on the key (not overwritten)"
} elseif (Test-Path "$Src\data\vault.db") {
    Step "Copying your memory vault, calendar and files"
    Copy-Item "$Src\data\*" "$K\data" -Recurse -Force
    Write-Host "   Same PIN as before. The copy on this PC stays where it is."
}

# ---------------------------------------------------------------- done
$size = (Get-ChildItem $Target -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum / 1GB
Step ("Enclave key ready: {0:N1} GB on {1}" -f $size, $Target)
Write-Host "   To start: open $Target and double-click Start-Enclave.bat"

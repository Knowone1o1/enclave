# Enclave tray icon: a small "E" at the bottom right of the taskbar while Enclave runs from the key.
# Click = open the window. Right-click = Open / Eject key / Quit Enclave.
# Started by start.ps1 (hidden). It talks to Enclave only with the wake secret from
# tmp\enclave-running.json (reopen the window, quit or eject; no vault access) and closes
# itself when Enclave stops. Its working folder is on the PC, so it never keeps the key busy.
param([Parameter(Mandatory = $true)][string]$Root)

Set-Location $env:SystemRoot
[Environment]::CurrentDirectory = $env:SystemRoot
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$runFile = Join-Path $Root "tmp\enclave-running.json"
for ($i = 0; $i -lt 120 -and !(Test-Path $runFile); $i++) { Start-Sleep -Milliseconds 500 }
if (!(Test-Path $runFile)) { exit 0 }

function Send([string]$do) {
    try {
        $run = Get-Content $runFile -Raw | ConvertFrom-Json
        Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$($run.port)/api/wake" -TimeoutSec 5 `
            -Headers @{ "X-Enclave-Wake" = $run.wake } -ContentType "application/json" `
            -Body (@{ do = $do } | ConvertTo-Json) | Out-Null
        return $true
    } catch { return $false }
}

# the icon: Enclave's blue rounded square with a white "E", drawn here (no file on the PC)
$bmp = New-Object System.Drawing.Bitmap 32, 32
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = "AntiAlias"; $g.TextRenderingHint = "AntiAliasGridFit"
$path = New-Object System.Drawing.Drawing2D.GraphicsPath
$r = 8
$path.AddArc(0, 0, $r * 2, $r * 2, 180, 90); $path.AddArc(31 - $r * 2, 0, $r * 2, $r * 2, 270, 90)
$path.AddArc(31 - $r * 2, 31 - $r * 2, $r * 2, $r * 2, 0, 90); $path.AddArc(0, 31 - $r * 2, $r * 2, $r * 2, 90, 90)
$path.CloseFigure()
$g.FillPath((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(0, 102, 204))), $path)
$font = New-Object System.Drawing.Font "Segoe UI", 17, ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
$fmt = New-Object System.Drawing.StringFormat; $fmt.Alignment = "Center"; $fmt.LineAlignment = "Center"
$g.DrawString("E", $font, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF 0, 1, 32, 32), $fmt)
$g.Dispose()

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
$tray.Text = "Enclave - click to open"
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$open  = $menu.Items.Add("Open Enclave")
$open.Font = New-Object System.Drawing.Font $open.Font, ([System.Drawing.FontStyle]::Bold)
[void]$menu.Items.Add("-")
$eject = $menu.Items.Add("Eject key")
$quit  = $menu.Items.Add("Quit Enclave")
$tray.ContextMenuStrip = $menu
$tray.Visible = $true

$done = { $tray.Visible = $false; $tray.Dispose(); [System.Windows.Forms.Application]::Exit() }
$open.add_Click({ [void](Send "open") })
$eject.add_Click({ [void](Send "eject"); & $done })
$quit.add_Click({ [void](Send "quit"); & $done })
$tray.add_MouseClick({ param($s, $e) if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) { [void](Send "open") } })

# close the icon when Enclave stops (quit, eject, key pulled out, crash)
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 2000
$timer.add_Tick({ if (!(Test-Path $runFile)) { & $done } })
$timer.Start()

[System.Windows.Forms.Application]::Run()

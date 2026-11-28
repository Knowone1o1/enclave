"""The key's PowerShell scripts must parse, and autostart must only trust paired keys."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = [ROOT / "make_key.ps1", ROOT / "key" / "start.ps1", ROOT / "key" / "autostart.ps1", ROOT / "key" / "tray.ps1"]
PS = shutil.which("powershell") or shutil.which("pwsh")


@pytest.mark.skipif(PS is None, reason="PowerShell only on Windows CI")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_powershell_parses(script):
    cmd = ("$e=$null; [System.Management.Automation.Language.Parser]::ParseFile("
           f"'{script}', [ref]$null, [ref]$e) | Out-Null; "
           "if ($e) { $e | ForEach-Object { $_.ToString() }; exit 1 }")
    r = subprocess.run([PS, "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_autostart_only_runs_paired_keys_from_a_laptop_copy():
    s = (ROOT / "key" / "autostart.ps1").read_text(encoding="utf-8")
    assert "Test-PairedKey" in s and "paired.txt" in s and "SHA256" in s
    assert "Copy-Item $MyInvocation.MyCommand.Path $Watcher" in s   # watcher never runs from a drive


def test_make_key_ships_autostart_and_keeps_key_vault():
    s = (ROOT / "make_key.ps1").read_text(encoding="utf-8")
    assert "Turn-on-autostart.bat" in s and "autostart.ps1" in s
    assert s.index('Test-Path "$K\\data\\vault.db"') < s.index('Copy-Item "$Src\\data\\*"')


def test_autostart_closes_enclave_when_the_key_is_pulled():
    s = (ROOT / "key" / "autostart.ps1").read_text(encoding="utf-8")
    assert "function Stop-Key" in s and "Stop-Key $r" in s
    assert "-ge 2" in s                       # missing twice in a row, not a one-off hiccup
    assert '"-Auto"' in s and "-WindowStyle Hidden" in s    # no terminal on screen


def test_start_ps1_closes_quietly_when_started_by_autostart():
    s = (ROOT / "key" / "start.ps1").read_text(encoding="utf-8")
    assert s.lstrip().splitlines()[0].startswith("#")
    assert "param([switch]$Auto)" in s
    assert 'if (!$Auto) { Read-Host' in s                    # double-click start waits for Enter
    assert "function Tell-User" in s and "Popup(" in s       # hidden start: problems show as a pop-up

"""Task 41: the key's launcher gives Ollama 2 slots so chat and agent mode keep their own cache."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
START = ROOT / "key" / "start.ps1"
PS = shutil.which("powershell") or shutil.which("pwsh")


def test_config_asks_for_two_slots():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    assert cfg["ollama_parallel"] == 2


def test_start_ps1_sets_slots_from_config_before_the_engine_starts():
    s = START.read_text(encoding="utf-8")
    assert "function Get-OllamaParallel" in s
    set_env = s.index("$env:OLLAMA_NUM_PARALLEL  = [string](Get-OllamaParallel $env:KEYSTONE_CONFIG)")
    assert s.index("function Get-OllamaParallel") < set_env          # defined before it's used
    assert s.index("$env:KEYSTONE_CONFIG      =") < set_env           # config path known by then
    assert set_env < s.index('Start-Process -FilePath $ollama -ArgumentList "serve"')


def _function_source():
    m = re.search(r"^function Get-OllamaParallel.*?^}\s*$", START.read_text(encoding="utf-8"),
                  re.S | re.M)
    assert m, "Get-OllamaParallel not found in start.ps1"
    return m.group(0)


def _run(tmp_path, config_path):
    """Run just the launcher's function (not the launcher) on a test config file."""
    script = tmp_path / "slots.ps1"
    script.write_text(_function_source() + f"\n[string](Get-OllamaParallel '{config_path}')\n",
                      encoding="utf-8")
    return subprocess.run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True)


CASES = [
    ({"ollama_parallel": 2}, "2"),
    ({"ollama_parallel": 1}, "1"),
    ({"ollama_parallel": 9}, "4"),        # capped: every slot needs its own memory
    ({"ollama_parallel": 0}, "1"),
    ({"ollama_parallel": -3}, "1"),
    ({"ollama_parallel": "two"}, "1"),
    ({"ollama_parallel": True}, "1"),
    ({}, "1"),                            # older keys without the setting keep Ollama's default
    (None, "1"),                          # broken config.json
]


@pytest.mark.skipif(PS is None, reason="PowerShell only on Windows CI")
@pytest.mark.parametrize("cfg,expected", CASES, ids=[str(c[0]) for c in CASES])
def test_get_ollama_parallel(tmp_path, cfg, expected):
    path = tmp_path / "config.json"
    path.write_text("{not json" if cfg is None else json.dumps(cfg), encoding="utf-8")
    r = _run(tmp_path, path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == expected


@pytest.mark.skipif(PS is None, reason="PowerShell only on Windows CI")
def test_get_ollama_parallel_missing_file(tmp_path):
    r = _run(tmp_path, tmp_path / "nope.json")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1"

"""Task 12: the Mac launcher (key/start.command) keeps "unplug = gone": it never writes outside
the key folder, and when Enclave quits the engine is stopped and the key's temp folder is gone."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from keystone import web

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "key" / "start.command"
STUB = ROOT / "key" / "Start-Enclave-Mac.command"
BASH = shutil.which("bash")
KEY_VARS = ("$ROOT", "$TMP_DIR", "$KEY_HOME", '"$ROOT', '"$TMP_DIR', '"$KEY_HOME')


def code_lines():
    for line in SCRIPT.read_text(encoding="utf-8").splitlines():
        line = line.split(" #")[0].strip()
        if line and not line.startswith("#"):
            yield line


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("script", [SCRIPT, STUB], ids=lambda p: p.name)
def test_mac_scripts_parse(script):
    r = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_mac_scripts_have_unix_line_endings():
    for p in (SCRIPT, STUB):
        assert b"\r\n" not in p.read_bytes()
        assert p.read_text(encoding="utf-8").startswith("#!/bin/bash")
    assert "*.command text eol=lf" in (ROOT / ".gitattributes").read_text(encoding="utf-8")


def test_launcher_only_writes_inside_the_key_folder():
    """grep check: every file the script writes, creates or deletes is on the key (or /dev/null)."""
    targets = []
    for line in code_lines():
        targets += re.findall(r"\d?>>?\s*([^\s=\d&][^\s;|)]*)", line)                # redirections
        for cmd in ("mkdir -p", "rm -rf", "rm -f", "touch", "cp", "mv", "tee"):
            m = re.search(rf"(?:^|[;&|]\s*){cmd}\s+(.+)", line)
            if m:
                targets += m.group(1).split()
    targets = [t for t in targets if t not in ("&1", "&2") and not t.startswith("&")]
    assert targets, "the check found nothing to check"
    for t in targets:
        assert t == "/dev/null" or t.startswith(KEY_VARS), f"writes outside the key: {t}"


def test_launcher_points_every_writable_folder_at_the_key():
    s = SCRIPT.read_text(encoding="utf-8")
    for var in ("OLLAMA_MODELS", "TMPDIR", "HOME", "XDG_CACHE_HOME", "KEYSTONE_HOME", "KEYSTONE_CONFIG"):
        m = re.search(rf'^\s*export {var}="([^"]+)"', s, re.M)
        assert m and m.group(1).startswith(("$ROOT", "$TMP_DIR", "$KEY_HOME")), var
    assert 'export PYTHONDONTWRITEBYTECODE="1"' in s and 'export PYTHONNOUSERSITE="1"' in s
    assert 'rm -rf "$TMP_DIR"' in s and "trap cleanup EXIT" in s
    assert "11435" in s                                 # never Ollama's usual port
    assert 'APP_EXIT" = 75' in s and web.EJECT_EXIT == 75


def test_make_key_ships_the_mac_launchers():
    s = (ROOT / "make_key.ps1").read_text(encoding="utf-8")
    assert '"$Src\\key\\start.command" "$K\\start.command"' in s
    assert "Start-Enclave-Mac.command" in s


def test_mac_window_uses_an_app_browser_with_its_own_profile(monkeypatch):
    monkeypatch.setattr(web.sys, "platform", "darwin")
    chrome = web.MAC_APP_BROWSERS[1]
    monkeypatch.setattr(web.os.path, "exists", lambda p: p == chrome)
    assert web._find_edge() == chrome
    monkeypatch.setattr(web.os.path, "exists", lambda p: False)
    assert web._find_edge() is None                     # falls back to the default browser


# ---------------------------------------------------------------- a real run with a fake key
FAKE_ENGINE = """#!{py}
import http.server, os, sys
host, port = os.environ["OLLAMA_HOST"].split(":")
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{{"models": []}}')
    def log_message(self, *a): pass
http.server.HTTPServer((host, int(port)), H).serve_forever()
"""

FAKE_APP = """import json, os, sys, tempfile
keep = ("HOME", "TMPDIR", "OLLAMA_MODELS", "OLLAMA_HOST", "OLLAMA_NUM_PARALLEL", "KEYSTONE_HOME",
        "KEYSTONE_CONFIG", "XDG_CACHE_HOME", "PYTHONNOUSERSITE")
fd, tmp_file = tempfile.mkstemp(); os.close(fd)
env = {k: os.environ.get(k) for k in keep}
env["temp_file"] = tmp_file
with open(os.path.join(os.environ["KEYSTONE_HOME"], "env.json"), "w") as fh:
    json.dump(env, fh)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(BASH is None or sys.platform == "win32" or not shutil.which("curl"),
                    reason="needs bash + curl (Mac/Linux)")
def test_run_from_a_fake_key_leaves_nothing_behind(tmp_path):
    key = tmp_path / "KEY" / "Enclave"
    arch = "arm64" if os.uname().machine == "arm64" else "x64"
    (key / f"runtime/python-mac-{arch}/bin").mkdir(parents=True)
    os.symlink(sys.executable, key / f"runtime/python-mac-{arch}/bin/python3")
    (key / "runtime/ollama-mac").mkdir(parents=True)
    engine = key / "runtime/ollama-mac/ollama"
    engine.write_text(FAKE_ENGINE.format(py=sys.executable))
    engine.chmod(0o755)
    (key / "app/keystone").mkdir(parents=True)
    (key / "app/keystone/__main__.py").write_text(FAKE_APP)
    (key / "data").mkdir()
    (key / "config.json").write_text(json.dumps({"ollama_parallel": 9}))
    shutil.copy(SCRIPT, key / "start.command")
    shutil.copy(STUB, tmp_path / "KEY" / "Start-Enclave-Mac.command")
    host_home = tmp_path / "host"
    host_home.mkdir()

    port = free_port()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(host_home),
           "ENCLAVE_ENGINE_PORT": str(port)}
    r = subprocess.run([BASH, str(tmp_path / "KEY" / "Start-Enclave-Mac.command")], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "No traces left on this Mac" in r.stdout

    seen = json.loads((key / "data" / "env.json").read_text())
    real_key = str(key.resolve())
    for k in ("HOME", "TMPDIR", "OLLAMA_MODELS", "KEYSTONE_HOME", "KEYSTONE_CONFIG", "XDG_CACHE_HOME", "temp_file"):
        assert seen[k].startswith(real_key), k
    assert seen["OLLAMA_HOST"] == f"127.0.0.1:{port}"
    assert seen["OLLAMA_NUM_PARALLEL"] == "4"           # 9 in config.json -> capped at 4
    assert seen["PYTHONNOUSERSITE"] == "1"
    assert not (key / "tmp").exists()                  # temp files (logs, the app's temp file) gone
    assert list(host_home.iterdir()) == []             # nothing written on "the Mac"
    with socket.socket() as s:                         # the engine was stopped
        assert s.connect_ex(("127.0.0.1", port)) != 0


@pytest.mark.skipif(BASH is None or sys.platform == "win32", reason="needs bash")
def test_key_without_the_mac_engine_says_what_to_do(tmp_path):
    key = tmp_path / "Enclave"
    key.mkdir()
    shutil.copy(SCRIPT, key / "start.command")
    r = subprocess.run([BASH, str(key / "start.command")], capture_output=True, text=True, timeout=20,
                       env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)})
    assert r.returncode == 1 and "docs/MAC.md" in r.stdout
    assert sorted(p.name for p in key.iterdir()) == ["start.command"]

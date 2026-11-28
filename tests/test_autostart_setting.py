"""Settings switch for autostart: same pairing check and scripts as Turn-on/off-autostart.bat."""
import hashlib
import os
import types

import keystone.web as web


def _key(tmp, monkeypatch):
    key = os.path.join(tmp, "Enclave"); os.makedirs(os.path.join(key, "data"))
    open(os.path.join(key, "autostart.ps1"), "w").close()
    with open(os.path.join(key, "key-id.txt"), "w") as fh:
        fh.write("abc123")
    local = os.path.join(tmp, "local")
    monkeypatch.setenv("KEYSTONE_ON_KEY", "1")
    monkeypatch.setenv("KEYSTONE_HOME", os.path.join(key, "data"))
    monkeypatch.setenv("LOCALAPPDATA", local)
    monkeypatch.setattr(web.os, "name", "nt")
    return key, local


def test_not_available_off_the_key(monkeypatch):
    monkeypatch.delenv("KEYSTONE_ON_KEY", raising=False)
    assert web.autostart_status() == {"available": False, "on": False}
    assert web.set_autostart(True)[0] is False


def test_status_follows_the_paired_fingerprint(tmp, monkeypatch):
    key, local = _key(tmp, monkeypatch)
    assert web.autostart_status() == {"available": True, "on": False}
    os.makedirs(os.path.join(local, "EnclaveLauncher"))
    fp = hashlib.sha256(b"abc123").hexdigest()
    with open(os.path.join(local, "EnclaveLauncher", "paired.txt"), "w") as fh:
        fh.write("someotherkey\n" + fp + "\n")
    assert web.autostart_status()["on"] is True


def test_switch_runs_the_keys_script_with_no_window(tmp, monkeypatch):
    key, _ = _key(tmp, monkeypatch)
    calls = []
    def run(cmd, **kw):
        calls.append((cmd, kw)); return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(web.subprocess, "run", run)
    monkeypatch.setattr(web.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    ok, msg = web.set_autostart(True)
    assert ok and "plug in" in msg
    cmd, kw = calls[0]
    assert cmd[-2:] == [os.path.join(key, "autostart.ps1"), "-Install"]
    assert kw["creationflags"] == 0x08000000
    assert web.set_autostart(False)[0] and calls[1][0][-1] == "-Uninstall"


def test_settings_has_the_switch():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "keystone", "ui", "index.html"), encoding="utf-8").read()
    assert 'id="prefAutostart"' in html and "/api/autostart" in html

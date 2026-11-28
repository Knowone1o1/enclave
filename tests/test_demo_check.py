"""Task 77: `python -m keystone.demo check` tells Sam the laptop is ready for a demo.

A fake Ollama (a tiny http.server on a free 127.0.0.1 port) stands in for the real one.
No real model, no network beyond this laptop, and the real vault is never opened.
"""
import datetime as dt
import http.server
import json
import os
import socket
import threading

import pytest

from keystone import demo

MODEL = "qwen3:4b-instruct-2507-q4_K_M"
CFG = {"models": {"fast": MODEL, "smart": MODEL, "vision": MODEL}}
NOW = dt.datetime.combine(dt.date.today(), dt.time(7, 0))


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(autouse=True)
def phone_port(monkeypatch):
    """Never depend on whether 8443 happens to be free on the test machine."""
    port = _free_port()
    monkeypatch.setattr(demo.phone, "DEFAULT_PORT", port)
    return port


def _fake_ollama(models):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"models": [{"name": m} for m in models]}).encode()
            self.send_response(200 if self.path == "/api/tags" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture
def ollama():
    servers = []

    def start(models):
        srv, url = _fake_ollama(models)
        servers.append(srv)
        return url
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _free_port_url():
    srv, url = _fake_ollama([])
    srv.server_close()                  # nothing listens there any more
    return url


def _run(tmp, host, cfg=CFG):
    key = os.path.join(tmp, "key")
    os.makedirs(key, exist_ok=True)
    return key, demo.check(cfg, host=host, where=key, now=NOW,
                           real_home=os.path.join(key, "data"))


def test_all_good(tmp, ollama):
    key, steps = _run(tmp, ollama([MODEL, "nomic-embed-text:latest"]))
    assert [ok for ok, _ in steps] == [True, True, True, True, True, True], steps
    assert os.listdir(key) == []                     # the throw-away demo folder is gone


def test_ollama_down(tmp):
    _, steps = _run(tmp, _free_port_url())
    assert [ok for ok, _ in steps] == [False, False, True, True, True, True]
    assert "ollama serve" in steps[0][1]


def test_model_missing(tmp, ollama):
    _, steps = _run(tmp, ollama(["llama3:8b"]))
    assert [ok for ok, _ in steps] == [True, False, True, True, True, True]
    assert f"ollama pull {MODEL}" in steps[1][1]


def test_latest_tag_counts_as_pulled(tmp, ollama):
    _, steps = _run(tmp, ollama(["mymodel:latest"]), cfg={"models": {"fast": "mymodel"}})
    assert steps[1][0] is True


def test_only_this_laptop_is_asked():
    with pytest.raises(ValueError):
        demo._ollama_models("http://example.com:11434")


def test_story_finds_both_ideas_and_leaves_nothing(tmp):
    ideas = demo.story_ideas(tmp, NOW, real_home=os.path.join(tmp, "data"))
    assert ideas["recovery"]["tool"]
    move = ideas["short_sleep_tomorrow"]["tool"]
    assert move["name"] == "move_event" and move["arguments"]["new_start"].endswith("T10:00")
    assert os.listdir(tmp) == []


def test_real_vault_and_own_demo_folder_untouched(tmp, ollama, monkeypatch):
    key = os.path.join(tmp, "key")
    real, own = os.path.join(key, "data"), os.path.join(key, "demo")
    demo.reset(own, NOW, real_home=real)              # Sam's own demo folder
    os.makedirs(real)
    demo.Vault(os.path.join(real, "vault.db"), "9999").close()
    before = {p: open(p, "rb").read() for p in (os.path.join(real, "vault.db"),
                                                os.path.join(own, "vault.db"),
                                                os.path.join(own, "calendar.ics"))}
    opened = []
    real_vault = demo.Vault

    def spy(path, pin, *a, **kw):
        opened.append(os.path.abspath(path))
        return real_vault(path, pin, *a, **kw)
    monkeypatch.setattr(demo, "Vault", spy)
    monkeypatch.setenv("KEYSTONE_DEMO_HOME", own)

    steps = demo.check(CFG, host=ollama([MODEL]), now=NOW, real_home=real)
    assert all(ok for ok, _ in steps), steps
    assert opened and not any(p.startswith(os.path.abspath(real)) or
                              p.startswith(os.path.abspath(own)) for p in opened)
    for p, data in before.items():
        assert open(p, "rb").read() == data
    assert sorted(os.listdir(key)) == ["data", "demo"]   # the throw-away folder is gone


def test_main_exit_codes(tmp, ollama, monkeypatch, capsys):
    key = os.path.join(tmp, "key")
    monkeypatch.setenv("KEYSTONE_DEMO_HOME", os.path.join(key, "demo"))
    monkeypatch.setattr(demo, "load_config", lambda: CFG)
    monkeypatch.setattr(demo, "HOME", os.path.join(key, "data"))
    monkeypatch.setattr(demo, "OLLAMA", ollama([MODEL]))
    os.makedirs(key)
    with pytest.raises(SystemExit) as e:
        demo.main(["check"])
    assert e.value.code == 0 and "Ready for the demo." in capsys.readouterr().out

    monkeypatch.setattr(demo, "OLLAMA", _free_port_url())
    with pytest.raises(SystemExit) as e:
        demo.main(["check"])
    assert e.value.code == 1 and "Not ready yet" in capsys.readouterr().out


def test_phone_port_free(tmp, ollama, phone_port):
    _, steps = _run(tmp, ollama([MODEL]))
    assert steps[-1] == (True, f"Phone link port {phone_port} is free.")
    held = socket.socket()                 # and the check let go of it again
    held.bind(("127.0.0.1", phone_port))
    held.close()


def test_phone_port_busy(tmp, ollama, phone_port):
    held = socket.socket()
    held.bind(("127.0.0.1", phone_port))
    held.listen(1)
    try:
        _, steps = _run(tmp, ollama([MODEL]))
    finally:
        held.close()
    ok, line = steps[-1]
    assert not ok and f"Port {phone_port} is in use" in line and "Fix: close it" in line


def test_phone_port_from_config(tmp, ollama):
    port = _free_port()
    held = socket.socket()
    held.bind(("127.0.0.1", port))
    held.listen(1)
    try:
        _, steps = _run(tmp, ollama([MODEL]), cfg={**CFG, "phone_port": port})
    finally:
        held.close()
    assert steps[-1][0] is False and str(port) in steps[-1][1]

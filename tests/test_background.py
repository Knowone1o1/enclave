"""Closing the window keeps Enclave running; Start-Enclave reopens it; Settings quits or ejects."""
import json
import os
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import keystone.web as web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _server(app):
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    app.server = srv
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _post(app, path, headers):
    req = urllib.request.Request(f"http://{app.host}{path}", data=b"{}", method="POST",
                                 headers=dict({"Content-Type": "application/json"}, **headers))
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_wake_needs_the_secret_and_only_reopens_the_window(monkeypatch):
    app = web.App({"models": {"fast": "mock"}})
    opened = []
    monkeypatch.setattr(web, "open_window", lambda a, url: opened.append(url))
    app.url = "http://x/#t=secret"
    srv = _server(app)
    try:
        assert _post(app, "/api/wake", {})[0] == 403
        assert _post(app, "/api/wake", {"X-Enclave-Wake": "wrong"})[0] == 403
        code, body = _post(app, "/api/wake", {"X-Enclave-Wake": app.wake_secret})
        assert code == 200 and body == {"window": "opened"} and opened == [app.url]
        # the wake secret is not a window token: nothing else works with it
        assert _post(app, "/api/state", {"X-Enclave-Wake": app.wake_secret})[0] == 403
    finally:
        srv.shutdown()


def test_quit_and_eject_set_the_exit_code(monkeypatch):
    app = web.App({"models": {"fast": "mock"}})
    monkeypatch.setattr(app, "stop", lambda: None)
    app.quit(eject=True)
    assert app.exit_code == web.EJECT_EXIT == 75
    app.quit()
    assert app.exit_code == 0


def test_running_file_holds_port_and_wake_only(tmp, monkeypatch):
    monkeypatch.setattr(web.tempfile, "gettempdir", lambda: tmp)
    path = web.write_running_file(5555, "wakey")
    data = json.load(open(path))
    assert data["port"] == 5555 and data["wake"] == "wakey" and set(data) == {"port", "wake", "pid"}


def test_key_scripts_reopen_eject_and_keep_the_model_loaded():
    start = open(os.path.join(ROOT, "key", "start.ps1"), encoding="utf-8").read()
    assert "/api/wake" in start and "enclave-running.json" in start
    assert "Eject-Key" in start and "$appExit -eq 75" in start and 'InvokeVerb("Eject")' in start
    assert 'OLLAMA_KEEP_ALIVE  = "24h"' in start and "KEYSTONE_ON_KEY" in start
    bat = open(os.path.join(ROOT, "key", "Start-Enclave.bat"), encoding="utf-8").read()
    assert 'cd /d "%SystemRoot%"' in bat        # the console must not keep the key busy
    assert "start-hidden.vbs" in bat            # no console window (user, 2026-11-23)
    vbs = open(os.path.join(ROOT, "key", "start-hidden.vbs"), encoding="utf-8").read()
    assert ", 0, False" in vbs and "-Auto" in vbs
    # Windows Terminal ignores -WindowStyle Hidden; a headless console never shows a window
    assert "conhost.exe --headless powershell.exe" in vbs
    auto = open(os.path.join(ROOT, "key", "autostart.ps1"), encoding="utf-8").read()
    assert auto.count("--headless") >= 2 and "-WindowStyle Hidden -File" not in auto
    mk = open(os.path.join(ROOT, "make_key.ps1"), encoding="utf-8").read()
    assert "start-hidden.vbs" in mk and "Start-with-details.bat" in mk
    html = open(os.path.join(ROOT, "keystone", "ui", "index.html"), encoding="utf-8").read()
    assert 'id="ejectBtn"' in html and 'id="quitBtn"' in html

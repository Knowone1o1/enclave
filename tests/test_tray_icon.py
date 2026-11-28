"""Tray icon (bottom right of the taskbar): open / eject / quit with the wake secret only."""
import json
import os
import threading
import time
import urllib.request

import keystone.web as web
from tests.test_background import _server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _post(app, body, secret):
    req = urllib.request.Request(f"http://{app.host}/api/wake", data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json",
                                                         "X-Enclave-Wake": secret})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_tray_quit_and_eject_need_the_secret(monkeypatch):
    app = web.App({"models": {"fast": "mock"}})
    quits = []
    monkeypatch.setattr(app, "quit", lambda eject=False: quits.append(eject))
    monkeypatch.setattr(web, "open_window", lambda a, url: None)
    app.url = "http://x/#t=s"
    srv = _server(app)
    try:
        assert _post(app, {"do": "quit"}, "wrong") == 403 and quits == []
        assert _post(app, {"do": "eject"}, app.wake_secret) == 200
        assert _post(app, {"do": "quit"}, app.wake_secret) == 200
        end = time.monotonic() + 2
        while len(quits) < 2 and time.monotonic() < end:
            time.sleep(0.01)
        assert sorted(quits) == [False, True]
        assert _post(app, {"do": "open"}, app.wake_secret) == 200
        assert _post(app, ["odd"], app.wake_secret) == 200        # junk body = just open
    finally:
        srv.shutdown()


def test_tray_script_is_started_and_copied_to_the_key():
    start = open(os.path.join(ROOT, "key", "start.ps1"), encoding="utf-8").read()
    assert "tray.ps1" in start and "--headless" in start and "-STA" in start
    mk = open(os.path.join(ROOT, "make_key.ps1"), encoding="utf-8").read()
    assert "tray.ps1" in mk
    tray = open(os.path.join(ROOT, "key", "tray.ps1"), encoding="utf-8").read()
    assert "NotifyIcon" in tray and "enclave-running.json" in tray and "X-Enclave-Wake" in tray
    assert "Set-Location $env:SystemRoot" in tray           # never keeps the key busy
    for word in ("open", "eject", "quit"):
        assert f'Send "{word}"' in tray

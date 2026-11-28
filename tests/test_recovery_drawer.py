"""Task 6b-2c: PIN & recovery code in Settings + the once-a-day "Create a recovery code" card."""
import datetime as dt
import json
import os
import re
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone.llm import MockLLM
from keystone.vault import Vault

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "keystone", "ui", "index.html")


def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def _server(tmp, monkeypatch):
    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(web, "make_backend", lambda cfg: MockLLM([{"content": "", "tool_calls": []}] * 20))
    app = web.App({"models": {"fast": "mock"}, "files_root": os.path.join(tmp, "files")})
    app.use_home(tmp)
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(path, body=None, token=None):
        req = urllib.request.Request(
            f"http://{app.host}{path}", method="GET" if body is None else "POST",
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-Enclave-Token": app.token if token is None else token,
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return app, srv, call


def _new_vault(tmp, code=False):
    v = Vault(os.path.join(tmp, "vault.db"), "1234")
    if code:
        v.new_recovery_code()
    v.close()


# ---- backend
def test_state_says_whether_there_is_a_code(tmp_path, monkeypatch):
    tmp = str(tmp_path)
    _new_vault(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        assert call("/api/state")[1]["has_recovery"] is None          # locked: not told
        assert call("/api/unlock", {"pin": "1234"})[0] == 200
        assert call("/api/state")[1]["has_recovery"] is False
        status, r = call("/api/recovery/new", {"pin": "1234"})
        assert status == 200 and len(r["words"]) == 24
        assert call("/api/state")[1]["has_recovery"] is True
    finally:
        app.stop(); srv.shutdown()


def test_nudge_once_a_day_and_gone_once_there_is_a_code(tmp_path, monkeypatch):
    tmp = str(tmp_path)
    _new_vault(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        call("/api/unlock", {"pin": "1234"})
        assert call("/api/suggestions")[1]["recovery_nudge"] is True
        assert call("/api/recovery/later", {}) == (200, {"ok": True})
        assert call("/api/suggestions")[1]["recovery_nudge"] is False      # not again today
        assert app.recovery_nudge(dt.date.today() + dt.timedelta(days=1)) is True   # back tomorrow
        call("/api/recovery/new", {"pin": "1234"})
        assert app.recovery_nudge(dt.date.today() + dt.timedelta(days=1)) is False  # has a code now
    finally:
        app.stop(); srv.shutdown()


def test_no_nudge_with_a_code_or_when_locked(tmp_path, monkeypatch):
    tmp = str(tmp_path)
    _new_vault(tmp, code=True)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        assert app.recovery_nudge() is False                            # locked
        assert call("/api/recovery/later", {})[0] == 409                 # locked
        call("/api/unlock", {"pin": "1234"})
        assert call("/api/suggestions")[1]["recovery_nudge"] is False
    finally:
        app.stop(); srv.shutdown()


def test_later_needs_the_token(tmp_path, monkeypatch):
    tmp = str(tmp_path)
    _new_vault(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        call("/api/unlock", {"pin": "1234"})
        assert call("/api/recovery/later", {}, token="wrong")[0] == 403
        assert call("/api/suggestions")[1]["recovery_nudge"] is True
    finally:
        app.stop(); srv.shutdown()


# ---- window (static checks on index.html)
def test_section_is_in_settings():
    html = _html()
    panel = html[html.index('id="settingsDrawer"'):html.index('id="drawer"')]
    for el in ("secPinBtn", "secCodeBtn", "secRotateBtn", "secCard", "secPin", "secNew", "secRepeat",
               "secWords", "secWordList", "secWordsDone", "secMsg"):
        assert f'id="{el}"' in panel


def test_ids_are_unique():
    ids = re.findall(r'\bid="([^"]+)"', _html())
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})


def test_uses_the_6b2a_endpoints_and_the_reminder_routes():
    html = _html()
    for path in ("/api/pin/change", "/api/recovery/new", "/api/vault/rotate"):
        assert f'path: "{path}"' in html
    assert 'api("/api/recovery/later", {})' in html
    assert "r.recovery_nudge" in html


def test_words_are_not_kept_or_copied():
    html = _html()
    js = html[html.index("// ---------- PIN & recovery code in Settings"):html.index("// ---------- standing rules")]
    for bad in ("localStorage", "sessionStorage", "navigator.clipboard", "window.print", "console."):
        assert bad not in js
    assert '$("secWordList").addEventListener("copy"' in js
    assert "secReset();" in html.split("const closeDrawer")[1].split("\n")[0]   # wiped on close/lock
    assert "loadSec();" in html.split("const openSettings")[1].split("\n")[0]

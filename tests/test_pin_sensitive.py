"""PIN for chosen kinds of action (off by default; the user ticks e.g. payments in the memory panel).

Kinds: payments/ordering, sending, deleting, locks/alarms, saving rules. Was: a
standing rule. Turning the option off needs the PIN; turning it on doesn't.
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone.tools import Tool
from keystone.vault import Vault


def test_check_pin_and_settings(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    assert v.check_pin("1234") and not v.check_pin("1235") and not v.check_pin("")
    assert v.get_setting("pin_sensitive") is None
    v.set_setting("pin_sensitive", "0")
    v.close()
    v = Vault(os.path.join(tmp, "v.db"), "1234")                  # survives a restart
    assert v.get_setting("pin_sensitive") == "0"
    v.close()


class _Agent:
    def __init__(self):
        noop = lambda **a: "ok"
        self.tools = {"add_event": Tool("add_event", "", {}, [], noop, needs_approval=True),
                      "delete_event": Tool("delete_event", "", {}, [], noop,
                                           needs_approval=True, never_auto=True)}


def _server(tmp, monkeypatch):
    monkeypatch.setattr(web, "HOME", tmp)
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(path, body=None):
        req = urllib.request.Request(
            f"http://{app.host}{path}", method="POST" if body is not None else "GET",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Enclave-Token": app.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return app, srv, call


def _ask(app, tool):
    """Start an approval like a chat turn would; returns (event, result holder)."""
    import queue
    app.events = queue.Queue()
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("ok", app._approve(tool, {"x": 1})), daemon=True)
    t.start()
    ev = app.events.get(timeout=5)
    return ev, out, t


def test_sensitive_approval_needs_pin(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.agent = _Agent()

        ev, out, t = _ask(app, "delete_event")       # default: no PIN for anything
        assert ev["pin"] is False
        assert call("/api/approve", {"id": ev["id"], "ok": True})[0] == 200
        t.join(5); assert out["ok"] is True

        app.vault.set_setting("pin_for", "delete")   # user chose: deleting needs the PIN
        ev, out, t = _ask(app, "add_event")          # other changes: still one tap
        assert ev["pin"] is False
        assert call("/api/approve", {"id": ev["id"], "ok": True})[0] == 200
        t.join(5); assert out["ok"] is True

        ev, out, t = _ask(app, "delete_event")
        assert ev["pin"] is True
        assert call("/api/approve", {"id": ev["id"], "ok": True})[0] == 401
        code, body = call("/api/approve", {"id": ev["id"], "ok": True, "pin": "0000"})
        assert code == 401 and "3 tries left" in body["error"]
        assert t.is_alive()                          # still waiting: user can try again
        assert call("/api/approve", {"id": ev["id"], "ok": True, "pin": "1234"})[0] == 200
        t.join(5); assert out["ok"] is True

        ev, out, t = _ask(app, "delete_event")       # Don't allow never needs the PIN
        assert call("/api/approve", {"id": ev["id"], "ok": False})[0] == 200
        t.join(5); assert out["ok"] is False
    finally:
        srv.shutdown()
        app.vault.close()


def test_too_many_wrong_pins_refuses_the_action(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.agent = _Agent()
        app.vault.set_setting("pin_for", "delete")
        ev, out, t = _ask(app, "delete_event")
        for _ in range(web.MAX_PIN_TRIES - 1):
            assert call("/api/approve", {"id": ev["id"], "ok": True, "pin": "0000"})[0] == 401
        assert call("/api/approve", {"id": ev["id"], "ok": True, "pin": "0000"})[0] == 429
        t.join(5); assert out["ok"] is False         # refused, not left hanging
        ev, out, t = _ask(app, "delete_event")       # even the right PIN waits out the lockout
        assert call("/api/approve", {"id": ev["id"], "ok": True, "pin": "1234"})[0] == 429
        t.join(5); assert out["ok"] is False
    finally:
        srv.shutdown()
        app.vault.close()


def test_settings_endpoint(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        assert call("/api/settings")[0] == 409                       # locked
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        K = web.PIN_KINDS
        r = call("/api/settings")[1]
        assert r["pin_for"] == [] and r["kinds"] == K                     # off by default
        assert call("/api/state")[1]["pin_for_sensitive"] is False
        code, body = call("/api/settings", {"pin_for": ["pay", "bogus"]})  # adding: no PIN
        assert code == 200 and body["pin_for"] == ["pay"]
        assert call("/api/settings", {"pin_for": []})[0] == 401          # removing needs it
        assert call("/api/settings", {"pin_for": [], "pin": "9"})[0] == 401
        assert call("/api/settings")[1]["pin_for"] == ["pay"]
        code, body = call("/api/settings", {"pin_for": [], "pin": "1234"})
        assert code == 200 and body["pin_for"] == []
        assert call("/api/settings", {"pin_for": "pay"})[0] == 400
    finally:
        srv.shutdown()
        app.vault.close()


def test_pin_kinds_by_tool_name():
    assert web.pin_kind("order_food") == "pay" and web.pin_kind("pay_invoice") == "pay"
    assert web.pin_kind("send_message") == "send" and web.pin_kind("send_email") == "send"
    assert web.pin_kind("delete_event") == "delete"
    assert web.pin_kind("lock_door") == "home" and web.pin_kind("set_alarm") == "home"
    for t in ("add_event", "move_event", "change_event", "write_file", "set_activity", "name_this_place"):
        assert web.pin_kind(t) is None

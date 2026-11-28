"""Task 53 (P5 + K5): locked means locked everywhere.

Lock, a closed window, Quit, Eject and an unplugged key each close the phone's LAN listener and
forget the phone's token, and a phone request that still gets in while locked is answered
"Enclave is locked - plug in your key." Everything runs on 127.0.0.1: no model, no network."""
import json
import os
import socket
import time
import types
import urllib.error
import urllib.request

import pytest

import keystone.web as web
from keystone import phone_link
from keystone.vault import Vault

from test_phone_link import _client_ctx


@pytest.fixture
def paired(tmp, monkeypatch):
    """An unlocked App with the LAN listener running and one paired phone."""
    monkeypatch.setattr(web, "close_window", lambda app: None)   # no real browser here
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.phone.ensure_cert()
    app.phone_link.workdir = tmp
    port = app.phone_link.start("127.0.0.1", 0)
    token = app.phone.redeem(app.phone.offer(host="127.0.0.1", port=port)["code"])
    assert token and app.phone.check(token)
    try:
        yield app, port, token
    finally:
        app.phone_link.stop()
        if app.vault:
            app.vault.close()


def phone_get(port, path, token=None):
    """One HTTPS request like the phone app. Returns (status, json body)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10, context=_client_ctx()) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def assert_phone_link_gone(app, port, token):
    assert not app.phone_link.running
    assert not app.phone.check(token)                    # the phone has to pair again
    with pytest.raises(OSError):                         # nothing listens on the port any more
        socket.create_connection(("127.0.0.1", port), timeout=2).close()


def wait_for(cond, secs=3.0):
    end = time.time() + secs
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_lock_closes_the_phone_link(paired):
    app, port, token = paired
    assert phone_get(port, "/api/phone/status", token)[0] == 200
    app.lock()
    assert_phone_link_gone(app, port, token)


def test_closed_window_closes_the_phone_link(paired):
    app, port, token = paired
    app.keep_running = True                              # Enclave stays, the vault locks
    assert app.window_gone("Window closed") is False
    assert app.vault is None
    assert_phone_link_gone(app, port, token)


def test_closed_window_without_keep_running_closes_the_phone_link(paired):
    app, port, token = paired
    app.keep_running = False                             # closing the window stops Enclave
    assert app.window_gone("Window closed") is True
    assert_phone_link_gone(app, port, token)
    assert wait_for(lambda: app.vault is None)


def test_eject_closes_the_phone_link(paired):
    app, port, token = paired
    app.quit(eject=True)
    assert app.exit_code == web.EJECT_EXIT
    assert_phone_link_gone(app, port, token)
    assert wait_for(lambda: app.vault is None)


def test_unplugged_key_closes_the_phone_link(paired, tmp, monkeypatch):
    app, port, token = paired
    home = os.path.join(tmp, "key-data")
    os.makedirs(home)
    monkeypatch.setattr(web, "HOME", home)

    def pull_the_key(secs):                              # the watchdog's 3 s wait: key pulled out
        if os.path.isdir(home):
            os.rmdir(home)
    monkeypatch.setattr(web, "time", types.SimpleNamespace(sleep=pull_the_key, time=time.time))
    app.watchdog()
    assert app.stopping
    assert_phone_link_gone(app, port, token)


def test_a_request_that_gets_in_while_locked_is_told_locked(tmp):
    """Even a phone whose token was just forgotten gets "locked", not "pair again"."""
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})   # never unlocked
    app.phone.ensure_cert()
    app.phone_link.workdir = tmp
    port = app.phone_link.start("127.0.0.1", 0)
    try:
        for token in ("old-token", None):
            code, body = phone_get(port, "/api/phone/ideas", token)
            assert code == 409 and body["locked"] is True
            assert body["error"] == phone_link.LOCKED == "Enclave is locked — plug in your key."
        assert phone_get(port, "/api/chat")[0] == 404    # window routes are still never served
    finally:
        app.phone_link.stop()

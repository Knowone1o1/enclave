"""Task 50a: the phone's LAN listener (HTTPS with the pairing certificate, phone API only).

Everything runs on 127.0.0.1 with a free port; no real network, no model."""
import hashlib
import json
import os
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import keystone.web as web
from keystone import phone, phone_link
from keystone.vault import Vault


def _client_ctx(fingerprint: str = "") -> ssl.SSLContext:
    """Like the phone: don't trust any CA, check the certificate's fingerprint instead."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def call(port, path, fp, body=None, token=None, method=None):
    """One HTTPS request to the phone listener. Returns (status, json or None)."""
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", data=data, headers=headers,
                                 method=method or ("POST" if data is not None else "GET"))
    ctx = _client_ctx(fp)
    try:
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def peer_fingerprint(port) -> str:
    ctx = _client_ctx("")
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
        with ctx.wrap_socket(raw) as s:
            return hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest().upper()


@pytest.fixture
def link(tmp):
    p = phone.Pairing()
    lk = phone_link.PhoneLink(p, tmp)
    p.ensure_cert()
    lk.start("127.0.0.1", 0)
    offer = p.offer(host="127.0.0.1", port=lk.port)
    yield lk, offer
    lk.stop()


def test_nothing_listens_before_an_offer(tmp):
    lk = phone_link.PhoneLink(phone.Pairing(), tmp)
    assert not lk.running and lk.port is None
    with pytest.raises(RuntimeError):                       # no certificate -> can't start
        lk.start("127.0.0.1", 0)
    assert not lk.running
    app = web.App({"models": {"fast": "m", "smart": "m"}, "files_root": tmp})
    assert not app.phone_link.running                       # a fresh window: no LAN socket


def test_tls_uses_the_certificate_in_the_qr(link):
    lk, offer = link
    assert peer_fingerprint(lk.port) == offer["fingerprint"]


def test_right_code_gives_a_token_over_tls(link):
    lk, offer = link
    code, body = call(lk.port, "/api/phone/pair", offer["fingerprint"], {"code": offer["code"]})
    assert code == 200 and lk.pairing.check(body["token"])
    assert call(lk.port, "/api/phone/status", offer["fingerprint"], token=body["token"]) == \
        (200, {"paired": True})


def test_wrong_code_is_refused(link):
    lk, offer = link
    wrong = f"{(int(offer['code']) + 1) % 1_000_000:06d}"
    assert call(lk.port, "/api/phone/pair", offer["fingerprint"], {"code": wrong})[0] == 403
    assert call(lk.port, "/api/phone/pair", offer["fingerprint"], {})[0] == 403
    assert not lk.pairing.paired()


def test_missing_or_wrong_token_is_401(link):
    lk, offer = link
    fp = offer["fingerprint"]
    assert call(lk.port, "/api/phone/status", fp)[0] == 401
    assert call(lk.port, "/api/phone/status", fp, token="not-a-token")[0] == 401
    assert call(lk.port, "/api/phone/chat", fp, {"text": "hi"})[0] == 401


def test_window_routes_are_not_served_on_the_lan(link):
    lk, offer = link
    fp = offer["fingerprint"]
    token = call(lk.port, "/api/phone/pair", fp, {"code": offer["code"]})[1]["token"]
    for path in ("/api/chat", "/api/unlock", "/api/state", "/api/phone/offer"):
        assert call(lk.port, path, fp, {}, token=token)[0] == 404, path
    assert call(lk.port, "/", fp, token=token)[0] == 404    # no window page either


def test_no_certificate_or_key_left_on_disk(link, tmp):
    assert os.listdir(tmp) == []                            # the temp TLS folder is gone again


def test_stop_if_idle_keeps_listening_while_paired(tmp):
    clock = [1000.0]
    p = phone.Pairing(clock=lambda: clock[0])
    lk = phone_link.PhoneLink(p, tmp)
    p.ensure_cert()
    lk.start("127.0.0.1", 0)
    try:
        code = p.offer(host="127.0.0.1", port=lk.port)["code"]
        assert not lk.stop_if_idle()                        # code still shown
        clock[0] += phone.CODE_SECS + 1
        assert lk.stop_if_idle() and not lk.running         # ran out, nobody paired -> stop
        lk.start("127.0.0.1", 0)
        assert p.redeem(p.offer(host="127.0.0.1", port=lk.port)["code"])
        clock[0] += phone.CODE_SECS + 1
        assert not lk.stop_if_idle() and lk.running         # a phone is paired -> keep going
    finally:
        lk.stop()


def _window(tmp, monkeypatch):
    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(phone, "lan_address", lambda: "127.0.0.1")
    app = web.App({"models": {"fast": "m", "smart": "m"}, "files_root": tmp, "phone_port": 0})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return app, srv


def _offer(app):
    req = urllib.request.Request(f"http://{app.host}/api/phone/offer", data=b"{}",
                                 headers={"X-Enclave-Token": app.token,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def test_pair_phone_starts_the_listener_and_lock_closes_it(tmp, monkeypatch):
    app, srv = _window(tmp, monkeypatch)
    try:
        assert not app.phone_link.running
        offer = _offer(app)
        port = offer["port"]
        assert app.phone_link.running and port == app.phone_link.port
        code, body = call(port, "/api/phone/pair", offer["fingerprint"], {"code": offer["code"]})
        assert code == 200 and app.phone.check(body["token"])
        assert _offer(app)["port"] == port                  # New code: same listener
        app.lock()
        assert not app.phone_link.running
        with pytest.raises(OSError):                        # socket closed: nothing answers
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
    finally:
        app.phone_link.stop()
        srv.shutdown()
        srv.server_close()


def test_listener_stops_when_the_code_runs_out_unpaired(tmp, monkeypatch):
    app, srv = _window(tmp, monkeypatch)
    try:
        _offer(app)
        app.phone._code_until = 0                           # pretend 2 minutes passed
        app.phone_link.check_later(0.05)
        for _ in range(100):
            if not app.phone_link.running:
                break
            time.sleep(0.02)
        assert not app.phone_link.running
    finally:
        app.phone_link.stop()
        if app.vault:
            app.vault.close()
        srv.shutdown()
        srv.server_close()

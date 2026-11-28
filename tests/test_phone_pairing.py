"""Phone pairing, laptop side (backlog task 49a, P1a). No network: nothing listens here."""
import hashlib
import os
import re

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from keystone import phone
from keystone.vault import Vault


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _pairing():
    clock = Clock()
    return phone.Pairing(clock=clock), clock


def test_offer_has_code_address_and_fingerprint():
    p, _ = _pairing()
    o = p.offer(host="192.168.1.20", port=8443)
    assert re.fullmatch(r"\d{6}", o["code"])
    assert re.fullmatch(r"[0-9A-F]{64}", o["fingerprint"])
    assert o["expires_in"] == 120
    assert o["qr"] == f"enclave://pair?h=192.168.1.20&p=8443&c={o['code']}&f={o['fingerprint']}"
    assert "key" not in " ".join(o)                       # the private key never leaves phone.py


def test_fingerprint_matches_the_certificate():
    p, _ = _pairing()
    o = p.offer(host="10.0.0.2")
    cert = x509.load_pem_x509_certificate(p.cert_pem)
    der = cert.public_bytes(serialization.Encoding.DER)
    assert hashlib.sha256(der).hexdigest().upper() == o["fingerprint"]
    assert p.offer(host="10.0.0.2")["fingerprint"] == o["fingerprint"]   # same cert all session


def test_right_code_gives_a_token():
    p, _ = _pairing()
    code = p.offer(host="10.0.0.2")["code"]
    token = p.redeem(code)
    assert token and len(token) >= 40
    assert p.check(token) and p.paired()
    assert not p.check("nope") and not p.check("") and not p.check(None)


def test_wrong_code_is_refused():
    p, _ = _pairing()
    code = p.offer(host="10.0.0.2")["code"]
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    assert p.redeem(wrong) is None
    assert p.redeem(123456) is None and p.redeem(None) is None
    assert not p.paired()
    assert p.redeem(code)                                  # one wrong try doesn't burn it


def test_expired_code_is_refused():
    p, clock = _pairing()
    code = p.offer(host="10.0.0.2")["code"]
    clock.t += phone.CODE_SECS + 1
    assert p.redeem(code) is None and not p.code_active()


def test_code_works_only_once():
    p, _ = _pairing()
    code = p.offer(host="10.0.0.2")["code"]
    assert p.redeem(code)
    assert p.redeem(code) is None


def test_too_many_wrong_codes_burn_the_code():
    p, _ = _pairing()
    code = p.offer(host="10.0.0.2")["code"]
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    for _ in range(phone.MAX_TRIES):
        assert p.redeem(wrong) is None
    assert p.redeem(code) is None                          # guessing stopped it


def test_new_offer_replaces_the_old_code():
    p, _ = _pairing()
    old = p.offer(host="10.0.0.2")["code"]
    new = p.offer(host="10.0.0.2")["code"]
    if old != new:                                         # 1-in-a-million they match
        assert p.redeem(old) is None
    assert p.redeem(new)


def test_end_forgets_tokens_code_and_cert():
    p, _ = _pairing()
    o = p.offer(host="10.0.0.2")
    token = p.redeem(o["code"])
    code2 = p.offer(host="10.0.0.2")["code"]
    p.end()
    assert not p.check(token) and not p.paired()
    assert p.redeem(code2) is None
    assert p.cert_pem is None and p.key_pem is None and p.fingerprint is None
    assert p.offer(host="10.0.0.2")["fingerprint"] != o["fingerprint"]   # fresh cert next time


def test_lan_address_is_an_ipv4():
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", phone.lan_address())


def test_lock_ends_phone_sessions_and_writes_nothing(tmp, monkeypatch):
    import keystone.web as web
    monkeypatch.setattr(web, "HOME", tmp)
    app = web.App({"models": {"fast": "m", "smart": "m"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    before = set(os.listdir(tmp))
    token = app.phone.redeem(app.phone.offer(host="10.0.0.2")["code"])
    assert app.phone.check(token)
    assert set(os.listdir(tmp)) == before                  # cert and key stay in RAM
    app.lock()
    assert not app.phone.check(token) and app.phone.fingerprint is None


def test_offer_endpoint_needs_window_token_and_unlock(tmp, monkeypatch):
    import json, threading, urllib.error, urllib.request
    from http.server import ThreadingHTTPServer
    import keystone.web as web

    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(phone, "lan_address", lambda: "127.0.0.1")
    app = web.App({"models": {"fast": "m", "smart": "m"}, "files_root": tmp, "phone_port": 0})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def post(token):
        req = urllib.request.Request(f"http://{app.host}/api/phone/offer", data=b"{}",
                                     headers={"X-Enclave-Token": token,
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    try:
        assert post("wrong")[0] == 403
        assert post(app.token)[0] == 409                   # locked: no pairing
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        code, body = post(app.token)
        assert code == 200 and body["host"] == "127.0.0.1" and body["port"] == app.phone_link.port
        assert app.phone.redeem(body["code"])
    finally:
        app.phone_link.stop()
        srv.shutdown()
        srv.server_close()
        if app.vault:
            app.vault.close()

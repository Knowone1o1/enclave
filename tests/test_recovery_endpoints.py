"""Recovery key: window endpoints + CLI "Forgot your PIN?" (task 6b-2a, docs/RECOVERY_KEY.md)."""
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import keystone.cli as cli
import keystone.web as web
from keystone.llm import MockLLM
from keystone.recovery_words import make_words
from keystone.vault import Vault, WrongRecoveryCode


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

    def call(path, body, token=None, host=None):
        headers = {"X-Enclave-Token": app.token if token is None else token,
                   "Content-Type": "application/json"}
        if host:
            headers["Host"] = host
        req = urllib.request.Request(f"http://{app.host}{path}", method="POST",
                                     data=json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return app, srv, call


def _vault_with_code(tmp):
    v = Vault(os.path.join(tmp, "vault.db"), "1234")
    v.add("I live in Leiden")
    words = v.new_recovery_code()
    v.close()
    return words


def _fails(tmp):
    try:
        with open(os.path.join(tmp, "pin_attempts.json")) as fh:
            return json.load(fh)["fails"]
    except OSError:
        return 0


def _no_words_anywhere(tmp, words):
    needle = " ".join(words).encode()
    for root, _, files in os.walk(tmp):
        for name in files:
            with open(os.path.join(root, name), "rb") as fh:
                data = fh.read()
            assert needle not in data and words[0].encode() + b" " + words[1].encode() not in data, name


def test_recover_right_words_unlocks_with_new_pin(tmp, monkeypatch, capsys):
    words = _vault_with_code(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        status, out = call("/api/recover", {"words": " ".join(w[:4].upper() for w in words),
                                            "pin": "5678"})
        assert status == 200 and out["locked"] is False and out["rotate_offer"] is True
        assert app.vault.check_pin("5678") and not app.vault.check_pin("1234")
        assert [m.text for m in app.vault.items()] == ["I live in Leiden"]
        assert call("/api/recover", {"words": words, "pin": "9999"})[0] == 409   # already open
        app.lock()
    finally:
        srv.shutdown()
    with pytest.raises(Exception):
        Vault(os.path.join(tmp, "vault.db"), "1234").close()
    Vault(os.path.join(tmp, "vault.db"), "5678").close()
    out = capsys.readouterr()
    assert words[0] + " " + words[1] not in out.out + out.err
    _no_words_anywhere(tmp, words)


def test_recover_typo_and_wrong_words(tmp, monkeypatch):
    words = _vault_with_code(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        typo = list(words)
        typo[6] = "zzzz"
        status, out = call("/api/recover", {"words": typo, "pin": "5678"})
        assert status == 400 and "Word 7" in out["error"] and _fails(tmp) == 0   # typo: not counted
        status, out = call("/api/recover", {"words": words[:5], "pin": "5678"})
        assert status == 400 and _fails(tmp) == 0

        other = make_words()                                   # well-formed, other vault
        status, out = call("/api/recover", {"words": other, "pin": "5678"})
        assert status == 401 and "4 tries left" in out["error"] and _fails(tmp) == 1
        assert app.vault is None
        status, out = call("/api/recover", {"words": words, "pin": "12"})          # short PIN
        assert status == 400 and app.vault is None
        for _ in range(4):
            status, out = call("/api/recover", {"words": other, "pin": "5678"})
        assert status == 429
        status, out = call("/api/recover", {"words": words, "pin": "5678"})        # locked out
        assert status == 429 and app.vault is None
        status, _ = call("/api/unlock", {"pin": "1234"})                          # shared counter
        assert status == 429
    finally:
        srv.shutdown()
    Vault(os.path.join(tmp, "vault.db"), "1234").close()       # nothing changed


def test_recovery_routes_refuse_wrong_token_host_or_locked(tmp, monkeypatch):
    words = _vault_with_code(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        for path in ("/api/recover", "/api/recovery/new", "/api/pin/change", "/api/vault/rotate"):
            assert call(path, {"words": words, "pin": "1234"}, token="nope")[0] == 403
            assert call(path, {"words": words, "pin": "1234"}, host="evil.example")[0] == 403
        for path in ("/api/recovery/new", "/api/pin/change", "/api/vault/rotate"):
            assert call(path, {"pin": "1234", "new_pin": "5678"})[0] == 409          # locked
    finally:
        srv.shutdown()
    Vault(os.path.join(tmp, "vault.db"), "1234").close()


def test_new_code_change_pin_and_rotate(tmp, monkeypatch):
    old_words = _vault_with_code(tmp)
    app, srv, call = _server(tmp, monkeypatch)
    try:
        assert call("/api/unlock", {"pin": "1234"})[0] == 200
        status, out = call("/api/recovery/new", {"pin": "0000"})
        assert status == 401 and _fails(tmp) == 1
        status, out = call("/api/recovery/new", {"pin": "1234"})
        assert status == 200 and len(out["words"]) == 24 and _fails(tmp) == 0
        words = out["words"]
        with pytest.raises(WrongRecoveryCode):
            Vault.open_with_recovery(os.path.join(tmp, "vault.db"), old_words, "1111")

        assert call("/api/pin/change", {"pin": "1234", "new_pin": "12"})[0] == 400
        assert call("/api/pin/change", {"pin": "9999", "new_pin": "4321"})[0] == 401
        assert call("/api/pin/change", {"pin": "1234", "new_pin": "4321"}) == (200, {"ok": True})
        assert app.vault.check_pin("4321") and not app.vault.check_pin("1234")

        status, out = call("/api/vault/rotate", {"pin": "4321", "words": old_words})
        assert status == 401 and app.vault.check_pin("4321")       # old code: refused
        status, out = call("/api/vault/rotate", {"pin": "4321", "words": ["x"]})
        assert status == 400
        status, out = call("/api/vault/rotate", {"pin": "4321", "words": words})
        assert status == 200 and out["words"] is None              # same code keeps working
        status, out = call("/api/vault/rotate", {"pin": "4321"})
        assert status == 200 and len(out["words"]) == 24           # new code shown once
        assert [m.text for m in app.vault.items()] == ["I live in Leiden"]
        newest = out["words"]
        app.lock()
    finally:
        srv.shutdown()
    Vault.open_with_recovery(os.path.join(tmp, "vault.db"), newest, "2468").close()
    _no_words_anywhere(tmp, words)
    _no_words_anywhere(tmp, newest)


def test_cli_forgot_pin(tmp, capsys):
    words = _vault_with_code(tmp)
    path = os.path.join(tmp, "vault.db")
    typo = list(words)
    typo[0] = "zzzz"
    answers = iter([" ".join(typo), " ".join(words), "5678", "5678"])
    v = cli.forgot_pin(path, ask=lambda prompt: next(answers))
    assert v.check_pin("5678") and [m.text for m in v.items()] == ["I live in Leiden"]
    v.close()
    out = capsys.readouterr().out
    assert "Word 1" in out and words[1] not in out.split()

    answers = iter([" ".join(make_words()), "1111", "1111"])
    with pytest.raises(WrongRecoveryCode):
        cli.forgot_pin(path, ask=lambda prompt: next(answers))
    answers = iter(["nope"] * 3)
    with pytest.raises(SystemExit):
        cli.forgot_pin(path, ask=lambda prompt: next(answers))

"""The memory panel works while Enclave is answering (Sam 2026-11-22)."""
import os
import threading

from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.vault import Vault
from test_pin_sensitive import _server


def test_memory_panel_while_answering(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.agent = Agent(MockLLM([]), app.vault, {"fast": "mock"}, [], lambda t, a: True)
        app.vault.add("Is vegetarian.", "fact")
        assert app.busy.acquire(timeout=1)          # an answer is being written
        try:
            code, body = call("/api/memories")
            assert code == 200 and [m["text"] for m in body["memories"]] == ["Is vegetarian."]
            assert call("/api/remember", {"text": "Lives in Leiden."})[1] == {"ok": True}
            mid = body["memories"][0]["id"]
            assert call("/api/forget", {"id": mid})[1] == {"ok": True}
            assert [m["text"] for m in call("/api/memories")[1]["memories"]] == ["Lives in Leiden."]
            assert call("/api/rules")[0] == 200
        finally:
            app.busy.release()
    finally:
        srv.shutdown()
        app.vault.close()


def test_vault_reads_and_writes_from_many_threads(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    errors = []

    def work(n):
        try:
            for i in range(30):
                v.add(f"fact {n}-{i}", "fact")
                v.items()
        except Exception as e:      # e.g. "recursive use of cursors" without the lock
            errors.append(e)
    ts = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors and len(v.items()) == 120
    v.close()

"""Task 57: fix a memory in place (Edit button in the memory drawer)."""
import json
import os
import sqlite3
import time

from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.vault import Vault
from test_pin_sensitive import _server
from test_tool_list_size import _app, _bytes


def _setup(tmp, monkeypatch, embed_model=None, llm=None):
    app, srv, call = _server(tmp, monkeypatch)
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.agent = Agent(llm or MockLLM([]), app.vault, {"fast": "mock"}, [], lambda t, a: True,
                      embed_model=embed_model)
    return app, srv, call


def test_edit_saves_new_text_encrypted_under_same_id(tmp, monkeypatch):
    app, srv, call = _setup(tmp, monkeypatch)
    try:
        mid = app.vault.add("Training for a 10K.", "fact")
        code, body = call("/api/memory/edit", {"id": mid, "text": "  Training for a half marathon.  "})
        assert code == 200 and body == {"ok": True, "id": mid, "text": "Training for a half marathon."}
        mems = call("/api/memories")[1]["memories"]
        assert mems == [{"id": mid, "text": "Training for a half marathon."}]
        # on disk the text is encrypted: neither the old nor the new words are readable
        raw = sqlite3.connect(os.path.join(tmp, "v.db")).execute(
            "SELECT kind, blob FROM items WHERE id=?", (mid,)).fetchone()
        assert raw[0] == "fact"
        assert b"marathon" not in raw[1] and b"10K" not in raw[1]
    finally:
        srv.shutdown()
        app.vault.close()


def test_edit_a_note_works_too(tmp, monkeypatch):
    app, srv, call = _setup(tmp, monkeypatch)
    try:
        nid = app.vault.add("Bike is in the basement.", "note")
        assert call("/api/memory/edit", {"id": nid, "text": "Bike is at the station."})[0] == 200
        assert [m.text for m in app.vault.items(("note",))] == ["Bike is at the station."]
    finally:
        srv.shutdown()
        app.vault.close()


def test_edit_refused_when_locked(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        assert app.vault is None
        code, body = call("/api/memory/edit", {"id": 1, "text": "Anything."})
        assert code == 409 and body["error"] == "Locked."
    finally:
        srv.shutdown()


def test_empty_text_is_refused_and_nothing_changes(tmp, monkeypatch):
    app, srv, call = _setup(tmp, monkeypatch)
    try:
        mid = app.vault.add("Is vegetarian.", "fact")
        for text in ("", "   ", None):
            code, body = call("/api/memory/edit", {"id": mid, "text": text or ""})
            assert code == 400 and "Forget" in body["error"]
        assert [m.text for m in app.vault.items()] == ["Is vegetarian."]
    finally:
        srv.shutdown()
        app.vault.close()


def test_unknown_id_or_other_kind_is_404(tmp, monkeypatch):
    app, srv, call = _setup(tmp, monkeypatch)
    try:
        chat = app.vault.add(json.dumps({"title": "x", "messages": []}), "chat")
        assert call("/api/memory/edit", {"id": 9999, "text": "New."})[0] == 404
        # a saved conversation (or any kind other than fact/note) can't be edited from here
        assert call("/api/memory/edit", {"id": chat, "text": "New."})[0] == 404
        assert "messages" in app.vault.all("chat")[0].text
        assert call("/api/memory/edit", {"id": "abc", "text": "New."})[0] == 400
    finally:
        srv.shutdown()
        app.vault.close()


def test_edited_memory_gets_a_new_search_embedding(tmp, monkeypatch):
    class EmbedLLM(MockLLM):
        def embed(self, model, text):
            return [float(len(text)), 1.0]
    app, srv, call = _setup(tmp, monkeypatch, embed_model="emb", llm=EmbedLLM([]))
    try:
        mid = app.vault.add("Short.", "fact", [6.0, 1.0])
        assert call("/api/memory/edit", {"id": mid, "text": "Much longer text."})[0] == 200
        for _ in range(50):                         # re-embedding runs in the background
            emb = app.vault.items()[0].embedding
            if emb:
                break
            time.sleep(0.05)
        assert emb == [17.0, 1.0]
    finally:
        srv.shutdown()
        app.vault.close()


def test_tool_list_unchanged(tmp, monkeypatch):
    """No new tool for the model: the list stays byte-identical (prefix caching)."""
    app, _ = _app(tmp, monkeypatch)
    try:
        names = [s["function"]["name"] for s in app.agent._schemas()]
        assert not any("edit" in n and "memor" in n for n in names)
        before = _bytes(app.agent._schemas())
        mid = app.vault.add("Is vegetarian.", "fact")
        assert app.edit_memory({"id": mid, "text": "Eats fish now."})[0] == 200
        assert _bytes(app.agent._schemas()) == before
    finally:
        app.lock()

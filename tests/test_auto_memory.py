"""Facts the user mentions are saved automatically (no need for the model to pick `remember`)."""
import os

from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.vault import Vault


def _agent(tmp, script):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    return Agent(MockLLM(script), v, {"fast": "mock"}, [], lambda t, a: True), v


def test_learns_facts_from_a_chat_message(tmp):
    a, v = _agent(tmp, [{"content": "- Name is Sam.\n- Is vegetarian.", "tool_calls": []}])
    saved = a.learn("hey, I'm Sam btw and I don't eat meat")
    assert saved == ["Name is Sam.", "Is vegetarian."]
    assert [m.text for m in v.all("fact")] == saved
    assert a.llm.calls[0]["tools"] is None                # one plain call, no tools
    v.close()


def test_skips_messages_not_about_the_user(tmp):
    a, v = _agent(tmp, [])
    assert a.learn("what's the capital of France?") == []
    assert a.llm.calls == []                               # no model call at all
    v.close()


def test_none_and_duplicates_save_nothing(tmp):
    a, v = _agent(tmp, [{"content": "NONE", "tool_calls": []},
                        {"content": "- Is vegetarian.", "tool_calls": []},
                        {"content": "- is vegetarian", "tool_calls": []}])
    assert a.learn("I'm tired today") == []
    assert a.learn("I'm vegetarian") == ["Is vegetarian."]
    assert a.learn("I am vegetarian, remember") == []      # already known
    assert len(v.all("fact")) == 1
    v.close()


def test_skips_when_remember_already_ran(tmp):
    a, v = _agent(tmp, [])
    assert a.learn("my name is Sam", [{"tool": "remember", "args": {}, "result": "Saved."}]) == []
    assert a.llm.calls == []
    v.close()


def test_chat_turn_saves_and_tells_the_window(tmp, monkeypatch):
    import queue
    import keystone.web as web
    app = web.App.__new__(web.App)
    app.vault = Vault(os.path.join(tmp, "v2.db"), "1234")
    app.agent = Agent(MockLLM([{"content": "Nice to meet you, Sam!", "tool_calls": []},
                               {"content": "- Name is Sam.", "tool_calls": []}]),
                      app.vault, {"fast": "mock"}, [], lambda t, a: True)
    app.events, app.checking, app.chat_id, app.llm = None, False, None, app.agent.llm
    import threading
    app.busy = threading.Lock(); app.busy.acquire()
    monkeypatch.setattr(app, "_save_chat", lambda *a, **k: None, raising=False)
    q = app.start_chat("Hi, my name is Sam", False)
    evs = []
    while (e := q.get(timeout=5)) is not None:
        evs.append(e)
    kinds = [e["type"] for e in evs]
    assert "done" in kinds and kinds.index("done") < kinds.index("learned")
    assert evs[kinds.index("learned")]["facts"] == ["Name is Sam."]
    assert [m.text for m in app.vault.all("fact")] == ["Name is Sam."]
    app.vault.close()                         # Windows can't delete an open file

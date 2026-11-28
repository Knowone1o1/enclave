"""Task 79: an Allow card that times out says so.

No answer within APPROVE_TIMEOUT still means "Don't allow" (the tool never runs), but now the
window is told ({"type": "approve_expired", "id"}), a late Allow gets 410 instead of a bare 404,
and the Agent log says "timed-out" instead of "refused". No real model, no network.
"""
import os
import queue
import threading

import keystone.web as web
from keystone import action_log
from keystone.agent import DECLINED, Agent
from keystone.llm import MockLLM
from keystone.tools import Tool
from keystone.vault import Vault

TIMEOUT = 0.2


def _app(tmp, monkeypatch, llm=None):
    """An App with an open vault, a real Agent wired to App._approve, and an event queue.
    Returns (app, queue, ran) where ran lists every add_event that really ran."""
    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(web, "APPROVE_TIMEOUT", TIMEOUT)
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    ran = []
    tools = [Tool("add_event", "", {}, [], lambda **a: ran.append(a) or "Added.",
                  needs_approval=True)]
    app.agent = Agent(llm or MockLLM([]), app.vault, {"fast": "m", "smart": "s"}, tools, app._approve,
                      approve_many=app._approve_many)
    app.events = queue.Queue()
    return app, app.events, ran


def _events(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


ADD = {"name": "add_event", "arguments": {"title": "Run", "start": "2026-11-27T07:00"}}


def test_single_card_times_out(tmp, monkeypatch):
    app, q, ran = _app(tmp, monkeypatch)
    try:
        assert app.agent._run(ADD) == DECLINED
        assert ran == []                                          # the gate held: nothing ran
        card, expired = _events(q)
        assert card["type"] == "approve"
        assert expired == {"type": "approve_expired", "id": card["id"]}
        assert app.pending == {}
        # a late tap, from the window or the phone (both use api_approve)
        assert app.api_approve({"id": card["id"], "ok": True}) == \
            (410, {"error": "This card timed out, nothing changed."})
        assert ran == []
        [entry] = action_log.entries(app.vault)
        assert entry["outcome"] == "timed-out" and entry["summary"] == "Add ‘Run’ at 07:00"
        # an id that never existed is still a plain 404
        assert app.api_approve({"id": "nope", "ok": True})[0] == 404
    finally:
        app.vault.close()


def test_list_card_times_out(tmp, monkeypatch):
    calls = [{"name": "add_event", "arguments": {"title": "Easy run", "start": "2026-11-27T07:00"}},
             {"name": "add_event", "arguments": {"title": "Long run", "start": "2026-11-28T08:00"}}]
    llm = MockLLM([{"content": "", "tool_calls": calls},
                   {"content": "Nothing changed.", "tool_calls": []}])
    app, q, ran = _app(tmp, monkeypatch, llm)
    try:
        app.agent.ask("plan my week in the calendar")
        assert ran == []
        evs = [e for e in _events(q) if e and e.get("type", "").startswith("approve")]
        card, expired = evs
        assert len(card["items"]) == 2
        assert expired == {"type": "approve_expired", "id": card["id"]}
        assert app.api_approve({"id": card["id"], "ok": True, "picks": [0, 1]})[0] == 410
        assert [e["outcome"] for e in action_log.entries(app.vault)] == ["timed-out", "timed-out"]
    finally:
        app.vault.close()


def test_allow_in_time_still_works_and_refuse_is_still_refused(tmp, monkeypatch):
    app, q, ran = _app(tmp, monkeypatch)
    monkeypatch.setattr(web, "APPROVE_TIMEOUT", 5)

    def answer(ok):
        card = q.get(timeout=5)
        assert app.api_approve({"id": card["id"], "ok": ok}) == (200, {"ok": True})

    try:
        t = threading.Thread(target=answer, args=(True,))
        t.start()
        assert app.agent._run(ADD) == "Added."
        t.join()
        t = threading.Thread(target=answer, args=(False,))
        t.start()
        assert app.agent._run(ADD) == DECLINED
        t.join()
        assert len(ran) == 1 and q.empty()                       # no approve_expired sent
        assert [e["outcome"] for e in action_log.entries(app.vault)] == ["refused", "allowed"]
    finally:
        app.vault.close()


def test_a_timeout_does_not_mark_the_next_refusal(tmp, monkeypatch):
    app, q, ran = _app(tmp, monkeypatch)
    try:
        app.agent._run(ADD)                                       # times out
        _events(q)
        app.events = None                                         # no window: refused, no card
        assert app.agent._run(ADD) == DECLINED
        assert [e["outcome"] for e in action_log.entries(app.vault)] == ["refused", "timed-out"]
    finally:
        app.vault.close()


def test_window_greys_the_card():
    html = open(web.UI_FILE, encoding="utf-8").read()
    assert 'ev.type === "approve_expired"' in html
    assert "Timed out after 5 min — nothing changed. Ask again if you still want it." in html
    assert '"timed-out":' in html                               # Agent log label
    assert web.APPROVE_TIMEOUT == 300

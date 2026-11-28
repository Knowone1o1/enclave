"""Task 50b: chat, ideas, "Do it" and approve over the phone's LAN listener.

The phone routes call the same App methods as the window, so they share its busy lock and
approval gate. Everything runs on 127.0.0.1 with MockLLM: no real model, no network."""
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

import keystone.web as web
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

from test_phone_link import _client_ctx, call

MOVE = {"id": "s1", "kind": "sleep", "text": "Short night - move Standup to 10:00?",
        "tool": {"name": "move_event",
                 "arguments": {"title_or_id": "Standup", "new_start": "2026-11-24T10:00"}}}
ADD = {"name": "add_event", "arguments": {"title": "Run", "start": "2026-11-25T07:00"}}


@pytest.fixture
def phone_app(tmp):
    """An unlocked App (minus Ollama) with the LAN listener running and one paired phone."""
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.calendar.add_event("Standup", "2026-11-24T08:00", 30)
    app.llm = MockLLM([])
    app.agent = Agent(app.llm, app.vault, {"fast": "mock"}, app.calendar.tools(), app._approve,
                      approve_many=app._approve_many)
    app.ready = True
    app.suggestions = [dict(MOVE, tool=dict(MOVE["tool"]))]
    app.phone.ensure_cert()
    app.phone_link.workdir = tmp
    port = app.phone_link.start("127.0.0.1", 0)
    offer = app.phone.offer(host="127.0.0.1", port=port)
    token = app.phone.redeem(offer["code"])
    try:
        yield app, port, token
    finally:
        app.phone_link.stop()
        app.vault.close()


def stream(port, path, body, token, on_approve=None):
    """POST to a streamed phone route; answer approval cards with on_approve(event)."""
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {token}"})
    events = []
    with urllib.request.urlopen(req, timeout=10, context=_client_ctx()) as r:
        assert r.headers["Content-Type"] == "application/x-ndjson"
        for line in r:
            ev = json.loads(line)
            events.append(ev)
            if ev["type"] == "approve":
                assert on_approve is not None, "nothing should ask for approval here"
                on_approve(ev)
    return events


def titles(app):
    return sorted(e["SUMMARY"] for e in app.calendar._events())


def test_chat_change_goes_through_the_approval_gate(phone_app):
    app, port, token = phone_app
    app.llm.script = [{"content": "", "tool_calls": [ADD]},
                       {"content": "Added your run.", "tool_calls": []}]
    seen = []

    def allow(ev):
        seen.append(ev)
        assert titles(app) == ["Standup"]                    # nothing ran before Allow
        assert call(port, "/api/phone/approve", "", {"id": ev["id"], "ok": True},
                    token=token)[0] == 200

    events = stream(port, "/api/phone/chat", {"text": "add a run tomorrow"}, token, allow)
    assert seen and seen[0]["tool"] == "add_event"
    assert titles(app) == ["Run", "Standup"]
    assert any(e["type"] == "token" for e in events)        # same events as the window
    assert not app.busy.locked()


def test_dont_allow_on_the_phone_changes_nothing(phone_app):
    app, port, token = phone_app
    app.llm.script = [{"content": "", "tool_calls": [ADD]},
                       {"content": "OK, I left it.", "tool_calls": []}]
    stream(port, "/api/phone/chat", {"text": "add a run"}, token,
           lambda ev: call(port, "/api/phone/approve", "", {"id": ev["id"], "ok": False},
                           token=token))
    assert titles(app) == ["Standup"]
    assert not app.busy.locked()


def test_pin_protected_action_needs_the_pin_from_the_phone_too(phone_app):
    app, port, token = phone_app
    app.vault.set_setting("pin_for", "delete")
    app.llm.script = [{"content": "", "tool_calls": [
                           {"name": "delete_event", "arguments": {"title_or_id": "Standup"}}]},
                       {"content": "Deleted.", "tool_calls": []}]
    codes = []

    def allow(ev):
        assert ev["pin"] is True
        codes.append(call(port, "/api/phone/approve", "", {"id": ev["id"], "ok": True},
                          token=token)[0])
        assert titles(app) == ["Standup"]                    # no PIN -> still waiting
        codes.append(call(port, "/api/phone/approve", "",
                          {"id": ev["id"], "ok": True, "pin": "1234"}, token=token)[0])

    stream(port, "/api/phone/chat", {"text": "delete standup"}, token, allow)
    assert codes == [401, 200]
    assert titles(app) == []


def test_ideas_and_do_it(phone_app):
    app, port, token = phone_app
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200 and out["ready"] is True
    assert [s["id"] for s in out["suggestions"]] == ["s1"]
    events = stream(port, "/api/phone/do", {"id": "s1"}, token)   # "Do it" is the OK
    assert events[-1]["type"] == "done" and events[-1]["ok"] is True
    assert call(port, "/api/phone/do", "", {"id": "s1"}, token=token)[0] == 409  # done already
    sneaky = {"id": "s1", "tool": {"name": "delete_event", "arguments": {}}}
    assert call(port, "/api/phone/do", "", sneaky, token=token)[0] == 400
    assert not app.busy.locked()


def test_busy_gives_409(phone_app):
    app, port, token = phone_app
    app.busy.acquire()
    try:
        assert call(port, "/api/phone/chat", "", {"text": "hi"}, token=token)[0] == 409
        assert call(port, "/api/phone/do", "", {"id": "s1"}, token=token)[0] == 409
    finally:
        app.busy.release()


def test_no_or_wrong_token_gives_401(phone_app):
    app, port, token = phone_app
    for path, body in [("/api/phone/chat", {"text": "hi"}), ("/api/phone/do", {"id": "s1"}),
                       ("/api/phone/approve", {"id": "x", "ok": True}),
                       ("/api/phone/ideas", None)]:
        assert call(port, path, "", body)[0] == 401
        assert call(port, path, "", body, token="wrong")[0] == 401
    assert "done" not in app.suggestions[0]


def test_approve_for_an_unknown_card_runs_nothing(phone_app):
    app, port, token = phone_app
    assert call(port, "/api/phone/approve", "", {"id": "nope", "ok": True}, token=token)[0] == 404


def test_locked_vault_gives_409(phone_app):
    app, port, token = phone_app
    vault, app.vault = app.vault, None
    try:
        assert call(port, "/api/phone/ideas", "", token=token)[0] == 409
        assert call(port, "/api/phone/chat", "", {"text": "hi"}, token=token)[0] == 409
    finally:
        app.vault = vault


def test_window_routes_still_work_the_same(phone_app):
    """The window's /api/approve now calls the shared App.api_approve: unknown id -> 404."""
    app, _, _ = phone_app
    assert app.api_approve({"id": "nope", "ok": True}) == (404, {"ok": False})
    assert app.api_chat({"text": ""}) == (400, {"error": "Empty message."})

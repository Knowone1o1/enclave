"""Task 71: a Stop button for a running chat or agent turn.

Stop sets a threading.Event the chat worker checks between streamed pieces and before every
tool call. Stopped -> no more tool calls, a waiting Allow card counts as Don't allow, the reply
so far stays with "(stopped)", `busy` is released. A tool that is already running finishes.
No real model, no network: a slow MockLLM.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone import action_log
from keystone.agent import STOPPED, Agent
from keystone.llm import MockLLM
from keystone.tools import Tool
from keystone.vault import Vault

LONG = "Here is a long plan for your week with many words in it " * 6


class SlowLLM(MockLLM):
    """MockLLM that streams one word every 20 ms, like a slow laptop."""

    def chat(self, model, messages, tools=None, max_tokens=None, on_token=None):
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        reply = self.script.pop(0) if self.script else {"content": "ok", "tool_calls": []}
        if on_token and reply["content"]:
            for word in reply["content"].split(" "):
                time.sleep(0.02)
                on_token(word + " ")
        return reply


def _app(tmp, script, ran):
    """An App with a slow mock model and two tools: add_event (asks first) and a read tool."""
    app = web.App.__new__(web.App)
    app.cfg, app.engine = {}, "key"
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    tools = [
        Tool("add_event", "Add an event.", {"title": {"type": "string"}}, ["title"],
             lambda title: (ran.append(("add_event", title)), f"Added {title}.")[1],
             needs_approval=True),
        Tool("read_notes", "Read notes.", {}, [],
             lambda: (ran.append(("read_notes",)), app.stop_chat(), "Notes: none.")[2]),
    ]
    app.agent = Agent(SlowLLM(script), app.vault, {"fast": "mock", "smart": "mock"}, tools,
                      app._approve, approve_many=app._approve_many)
    app.events, app.checking, app.chat_id, app.llm = None, False, None, app.agent.llm
    app.pending, app.preapproved, app.calendar = {}, None, None
    app.tool_needs_pin = lambda tool: False
    app.busy = threading.Lock()
    app._save_chat = lambda *a, **k: None
    return app


def _chat(app, text, agent=True, on_event=None):
    assert app.busy.acquire(blocking=False)
    q = app.start_chat(text, agent)
    evs = []
    while (e := q.get(timeout=10)) is not None:
        evs.append(e)
        if on_event:
            on_event(app, e, evs)
    return next(e for e in evs if e["type"] == "done"), evs


def _stop_after_tokens(n):
    def on_event(app, e, evs):
        if e["type"] == "token" and sum(x["type"] == "token" for x in evs) == n:
            assert app.stop_chat() is True
    return on_event


def _stop_on_card(app, e, evs):
    if e["type"] == "approve":
        assert app.stop_chat() is True


def test_stop_during_streaming_cuts_the_reply_and_runs_no_tool(tmp):
    ran = []
    app = _app(tmp, [{"content": LONG, "tool_calls": [
        {"name": "add_event", "arguments": {"title": "Run"}}]}], ran)
    done, evs = _chat(app, "plan my week", on_event=_stop_after_tokens(3))
    assert done["stopped"] is True
    assert done["reply"].endswith(STOPPED)
    tokens = sum(e["type"] == "token" for e in evs)
    assert 3 <= tokens < len(LONG.split(" ")) // 2           # cut well before the end
    assert ran == [] and not any(e["type"] == "approve" for e in evs)
    assert app.agent.history[-1] == {"role": "assistant", "content": done["reply"]}
    assert app.busy.acquire(blocking=False)                   # busy released
    app.vault.close()


def test_stop_while_allow_card_waits_changes_nothing(tmp):
    ran = []
    app = _app(tmp, [{"content": "", "tool_calls": [
        {"name": "add_event", "arguments": {"title": "Run"}}]}], ran)
    done, evs = _chat(app, "add a run", on_event=_stop_on_card)
    assert done["stopped"] is True and ran == []
    assert [e["outcome"] for e in action_log.entries(app.vault)] == ["refused"]
    assert app.pending == {}
    assert len(app.agent.llm.calls) == 1                      # no model call after Stop
    app.vault.close()


def test_stop_on_a_list_card_changes_nothing(tmp):
    ran = []
    app = _app(tmp, [{"content": "", "tool_calls": [
        {"name": "add_event", "arguments": {"title": "Run"}},
        {"name": "add_event", "arguments": {"title": "Swim"}}]}], ran)
    done, evs = _chat(app, "add two", on_event=_stop_on_card)
    assert done["stopped"] is True and ran == []
    assert [e["outcome"] for e in action_log.entries(app.vault)] == ["refused"]
    app.vault.close()


def test_running_tool_finishes_but_no_next_call(tmp):
    ran = []        # read_notes presses Stop while it runs (as if the user tapped then)
    app = _app(tmp, [{"content": "", "tool_calls": [
        {"name": "read_notes", "arguments": {}},
        {"name": "add_event", "arguments": {"title": "Run"}}]}], ran)
    done, evs = _chat(app, "read my notes, then add a run")
    assert ran == [("read_notes",)]                           # finished; add_event never ran
    assert done["stopped"] is True and [a["tool"] for a in done["actions"]] == ["read_notes"]
    assert not any(e["type"] == "approve" for e in evs)
    app.vault.close()


def test_next_chat_works_normally_after_stop(tmp):
    ran = []
    app = _app(tmp, [{"content": LONG, "tool_calls": []},
                     {"content": "", "tool_calls": [
                         {"name": "add_event", "arguments": {"title": "Run"}}]},
                     {"content": "Added your run.", "tool_calls": []}], ran)
    _chat(app, "plan my week", on_event=_stop_after_tokens(2))
    assert not app.agent.stop.is_set()                        # cleared when the turn ended

    def allow(app, e, evs):
        if e["type"] == "approve":
            app.answer(e["id"], True)
    done, _ = _chat(app, "add a run", on_event=allow)
    assert not done["stopped"] and done["reply"] == "Added your run."
    assert ran == [("add_event", "Run")]
    roles = [m["role"] for m in app.agent.history]
    assert roles == ["user", "assistant", "user", "assistant"]
    app.vault.close()


def test_chat_mode_stop_keeps_the_text_so_far(tmp):
    app = _app(tmp, [{"content": LONG, "tool_calls": []}], [])
    done, evs = _chat(app, "tell me about my week", agent=False,
                      on_event=_stop_after_tokens(4))
    shown = "".join(e["text"] for e in evs if e["type"] == "token")
    assert done["stopped"] and done["reply"] == f"{shown.strip()}\n\n{STOPPED}"
    app.vault.close()


def test_stop_with_nothing_running_does_nothing(tmp):
    app = _app(tmp, [], [])
    assert app.stop_chat() is False
    assert not app.agent.stop.is_set()
    app.vault.close()


def test_stop_endpoint_needs_the_token_and_host(tmp):
    app = _app(tmp, [], [])
    app.token, app.wake_secret = "tok", "wake"
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def post(token):
        req = urllib.request.Request(f"http://{app.host}/api/chat/stop", method="POST",
                                     data=b"{}", headers={"X-Enclave-Token": token,
                                                          "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        assert post("wrong")[0] == 403
        assert post("tok") == (200, {"ok": False})            # nothing running
    finally:
        srv.shutdown()
        app.vault.close()


def test_window_has_the_stop_button():
    with open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"), encoding="utf-8") as fh:
        ui = fh.read()
    assert "/api/chat/stop" in ui and "stopMode(true)" in ui and "ev.stopped" in ui

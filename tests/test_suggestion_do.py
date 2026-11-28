"""Task 4e: POST /api/suggestion/do runs a suggestion's own tool call, after approval."""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools, FileTools
from keystone.vault import Vault

MOVE = {"id": "s1", "kind": "sleep", "text": "Short night - move Standup to 10:00?",
        "tool": {"name": "move_event",
                 "arguments": {"title_or_id": "Standup", "new_start": "2026-11-24T10:00"}}}
PREP = {"id": "s3", "kind": "prep", "text": "Open your notes for Standup?",
        "tool": {"name": "read_file", "arguments": {"path": "standup.txt"}}}
ASK = {"id": "s2", "kind": "dinner", "text": "Dinner idea?", "ask": "Suggest a dinner."}


@pytest.fixture
def server(tmp):
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield app
    finally:
        srv.shutdown()
        if app.vault:
            app.vault.close()


def _unlock(app, tmp):
    """What App.unlock does, minus Ollama: vault + calendar + agent wired to _approve."""
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.calendar.add_event("Standup", "2026-11-24T08:00", 30)
    app.llm = MockLLM([])
    with open(os.path.join(tmp, "standup.txt"), "w", encoding="utf-8") as f:
        f.write("Standup notes: " + "x" * 300)
    tools = FileTools(tmp).tools() + app.calendar.tools()
    app.agent = Agent(app.llm, app.vault, {"fast": "mock"}, tools, app._approve)
    app.ready = True
    app.suggestions = [dict(MOVE, tool=dict(MOVE["tool"])), dict(ASK), dict(PREP)]


def _do(app, body, answer=None, token=None):
    """POST and read the NDJSON stream; answer approval cards with `answer`."""
    req = urllib.request.Request(f"http://{app.host}/api/suggestion/do",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"X-Enclave-Token": token or app.token,
                                          "Content-Type": "application/json"})
    events = []
    with urllib.request.urlopen(req, timeout=10) as r:
        for line in r:
            ev = json.loads(line)
            events.append(ev)
            if ev["type"] == "approve":
                assert answer is not None, "nothing should ask for approval here"
                app.answer(ev["id"], answer)
    return events


def _status(app, body, token=None):
    with pytest.raises(urllib.error.HTTPError) as e:
        _do(app, body, token=token)
    return e.value.code


def _standup_start(app):
    return [line for line in open(app.calendar.path, encoding="utf-8").read().splitlines()
            if line.startswith("DTSTART")][0]


def test_do_it_runs_without_a_second_ok(server, tmp):
    """Pressing "Do it" is the OK: a normal change runs straight away (user's rule)."""
    _unlock(server, tmp)
    events = _do(server, {"id": "s1"})                         # fails if an approval card shows
    assert [e["type"] for e in events] == ["done"]
    assert events[0]["ok"] is True and events[0]["result"].startswith("Moved 'Standup'")
    assert _standup_start(server) == "DTSTART:20261124T100000"
    assert server.suggestions[0]["done"].startswith("Moved")   # no second "Do it"
    assert len(server.suggestions[0]["done"]) <= 200
    assert _status(server, {"id": "s1"}) == 409
    assert server.preapproved is None                          # the OK is used up
    assert not server.busy.locked()


def test_read_only_tool_shows_full_result_and_stays_available(server, tmp):
    _unlock(server, tmp)
    for _ in range(2):                                         # can open the notes again
        events = _do(server, {"id": "s3"})                     # no approval card for reading
        assert [e["type"] for e in events] == ["done"]
        done = events[0]
        assert done["ok"] is True and done["read_only"] is True
        assert done["result"] == ("[Source: your Enclave files folder]\n"
                                      "Standup notes: " + "x" * 300)  # the whole note, not cut off
        assert "done" not in server.suggestions[2]
    assert not server.busy.locked()


def test_sensitive_do_it_still_asks_and_deny_changes_nothing(server, tmp):
    """Deleting (never_auto) still shows the approval card even after "Do it"."""
    _unlock(server, tmp)
    server.suggestions.append({"id": "s9", "kind": "clash", "text": "Delete Standup?",
                               "tool": {"name": "delete_event", "arguments": {"title_or_id": "Standup"}}})
    before = _standup_start(server)
    events = _do(server, {"id": "s9"}, answer=False)
    assert [e["type"] for e in events] == ["approve", "done"]
    assert events[0]["tool"] == "delete_event"
    assert events[-1] == {"type": "done", "id": "s9", "ok": False,
                          "result": "The user declined this action.", "read_only": False}
    assert _standup_start(server) == before
    assert "done" not in server.suggestions[-1]                # can still try again later
    assert server.preapproved is None
    assert not server.busy.locked()


def test_bad_requests_run_nothing(server, tmp):
    _unlock(server, tmp)
    before = open(server.calendar.path, encoding="utf-8").read()
    assert _status(server, {"index": 5}) == 404                # out of range
    assert _status(server, {"index": -1}) == 404
    assert _status(server, {"id": "nope"}) == 404
    assert _status(server, {"index": 1}) == 400                # "ask" suggestion: nothing to run
    # a tool sent by the browser is refused, even next to a valid index
    sneaky = {"name": "delete_event", "arguments": {"title_or_id": "Standup"}}
    assert _status(server, {"index": 0, "tool": sneaky}) == 400
    assert _status(server, dict(sneaky, index=0)) == 400
    assert _status(server, {"index": 0}, token="wrong") == 403
    assert open(server.calendar.path, encoding="utf-8").read() == before


def test_busy_and_locked(server, tmp):
    assert _status(server, {"index": 0}) == 409                # locked
    _unlock(server, tmp)
    server.busy.acquire()                                       # a chat is running
    try:
        assert _status(server, {"index": 0}) == 409
    finally:
        server.busy.release()
    assert "done" not in server.suggestions[0]


def test_ui_has_do_it():
    html = open(web.UI_FILE, encoding="utf-8").read()
    assert "/api/suggestion/do" in html and "Do it" in html
    assert "http://" not in html and "https://" not in html

"""Task 70: the Agent log — what the agent changed and what you allowed or refused.

Every call through the approval gate (Allow card, "Do it", a list card) and every rule run adds
one {at, tool, summary, outcome} entry to the vault (kind "action_log"); newest 200 kept.
No real model, no network: the demo story harness from test_demo_story.
"""
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone import action_log, demo, rules
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import Tool
from keystone.vault import Vault
from test_demo_story import (NOW, TOMORROW, _ask_move, _drain, _events_on, _ready,  # noqa: F401
                             _start_demo, story)
from test_move_back import _move_with_do_it


def _log(app):
    return action_log.entries(app.vault)


def _files(folder):
    return sorted(os.listdir(folder))


# ---- the plain lines, built in Python
def test_summary_lines():
    label = {"gcal:1": "Team sync (Thu 26 Nov 09:00, Google)"}.get
    assert action_log.summary("move_event", {"title_or_id": "gcal:1",
                                             "new_start": "2026-11-26T10:00"}, label) \
        == "Move ‘Team sync’ to 10:00"
    assert action_log.summary("add_event", {"title": "Run", "start": "2026-11-26T07:00"}) \
        == "Add ‘Run’ at 07:00"
    assert action_log.summary("add_events", {"events": [{}, {}, {}]}) == "Add 3 events"
    assert action_log.summary("delete_event", {"title_or_id": "Dentist"}) == "Delete ‘Dentist’"
    assert action_log.summary("write_file", {"path": "notes/a.txt", "content": "secret"}) \
        == "Write the file a.txt"                                  # never the content
    assert action_log.summary("ha_light", {"x": 1}) == "Use ha_light"
    assert len(action_log.summary("add_event", {"title": "x" * 500})) == action_log.MAX_LINE


def test_only_the_newest_200_are_kept_and_clear_empties_it(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        for i in range(201):
            action_log.record(v, "add_event", f"Add ‘E{i}’", "allowed")
        got = action_log.entries(v)
        assert len(got) == 200
        assert got[0]["summary"] == "Add ‘E200’" and got[-1]["summary"] == "Add ‘E1’"
        assert set(got[0]) == {"at", "tool", "summary", "outcome"}
        assert v.items() == []                                    # not shown as memories
        assert action_log.clear(v) == 200 and action_log.entries(v) == []
    finally:
        v.close()


def test_a_tool_error_is_logged_as_failed_and_read_only_tools_are_not_logged(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        def boom(**a):
            raise RuntimeError("calendar file is busy")
        tools = [Tool("add_event", "", {}, [], boom, needs_approval=True),
                 Tool("list_events", "", {}, [], lambda **a: "nothing")]
        agent = Agent(MockLLM([]), v, {"fast": "m"}, tools, lambda t, a: True)
        agent._run({"name": "add_event", "arguments": {"title": "Run", "start": "2026-11-26T07:00"}})
        [e] = action_log.entries(v)
        assert e == {"at": e["at"], "tool": "add_event", "summary": "Add ‘Run’ at 07:00",
                     "outcome": "failed"}
        agent._run({"name": "list_events", "arguments": {}})     # read-only: not logged
        assert len(action_log.entries(v)) == 1
    finally:
        v.close()


# ---- through the app, on demo data
def test_allow_adds_one_allowed_entry(story):
    app = story
    _start_demo(app)
    demo_dir = os.path.dirname(app.vault.path)
    before = _files(demo_dir)
    assert _log(app) == []
    _ask_move(app, allow=True)
    [e] = _log(app)
    assert e["outcome"] == "allowed" and e["tool"] == "move_event"
    assert e["summary"] == "Move ‘Project meeting’ to 10:00"
    assert _files(demo_dir) == before                    # nothing new next to vault.db


def test_dont_allow_adds_one_refused_entry_and_changes_nothing(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=False)
    assert ("Project meeting", "09:00") in _events_on(app, TOMORROW)
    [e] = _log(app)
    assert e["outcome"] == "refused" and e["summary"] == "Move ‘Project meeting’ to 10:00"


def test_do_it_on_an_idea_counts_as_allowed(story):
    app = story
    _start_demo(app)
    _move_with_do_it(app)
    [e] = _log(app)
    assert e["outcome"] == "allowed" and e["summary"] == "Move ‘Project meeting’ to 10:00"


def test_a_rule_run_is_done_by_rule(story):
    app = story
    _start_demo(app)
    rules.save_rule(app.vault, rules.parse_rule("if I sleep under 6h, block my first hour", NOW),
                    app.calendar.tools())
    app.lock()
    app.unlock(demo.DEMO_PIN, None)
    _ready(app)
    [e] = _log(app)
    assert e["outcome"] == "done-by-rule" and e["summary"] == "Add ‘Slow start’ at 08:00"


def test_no_chat_text_or_model_output_in_the_log(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    [raw] = [m.text for m in app.vault.items((action_log.KIND,))]
    assert set(json.loads(raw)) == {"at", "tool", "summary", "outcome", "prev"}   # prev: task 95
    assert json.loads(raw)["prev"] == ""                             # a hash, never chat text
    assert "Done: your meeting" not in raw and "T10:00" not in raw   # no reply, no raw args


def _http(app):
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(path, body=None):
        req = urllib.request.Request(
            f"http://{app.host}{path}", method="POST" if body is not None else "GET",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Enclave-Token": app.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return srv, call


def test_api_lists_newest_first_and_clear_needs_the_pin(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=False)
    _ask_move(app, allow=True)
    app.pin_failed = lambda: 4      # the lockout counter (own tests) would add a file to HOME
    srv, call = _http(app)
    try:
        code, out = call("/api/agentlog")
        assert code == 200 and [e["outcome"] for e in out["entries"]] == ["allowed", "refused"]
        assert out["check"] == "Log checked: 2 entries" and out["check_ok"] is True   # task 95
        assert call("/api/agentlog/clear", {"pin": "0000"})[0] == 401   # wrong PIN: kept
        assert len(_log(app)) == 2
        assert call("/api/agentlog/clear", {})[0] == 401
        assert call("/api/agentlog/clear", {"pin": demo.DEMO_PIN}) == (200, {"ok": True, "cleared": 2})
        assert call("/api/agentlog") == (200, {"entries": [], "check": "Log checked: 0 entries",
                                               "check_ok": True})
        app.lock()
        assert call("/api/agentlog")[0] == 409                      # locked: nothing to read
    finally:
        srv.shutdown()


def test_tool_list_is_unchanged(story):
    app = story
    _start_demo(app)
    before = sorted(app.agent.tools)
    _ask_move(app, allow=True)
    assert sorted(app.agent.tools) == before
    assert not any("log" in name for name in before)

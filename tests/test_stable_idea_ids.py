"""Task 27: ideas keep the same id between check rounds, a done idea stays done,
and a dismissed idea stays hidden (also after a window refresh) until lock."""
import datetime as dt
import json
import os
import threading
import urllib.request

import pytest
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone import proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 7, 30)


def _setup(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    v.add(json.dumps({"date": "2026-11-24", "sleep_hours": 5.0, "steps": 4000}), kind="health")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Standup", "2026-11-24T08:00", 30)
    cal.add_event("Lab", "2026-11-24T10:00", 60)
    cal.add_event("Tutor", "2026-11-24T10:30", 60)          # clashes with Lab
    cal.add_event("Evening class", "2026-11-24T19:00", 60)
    return v, cal


def _check(v, cal, wording):
    return proactive.run_check(v, cal, MockLLM([{"content": wording, "tool_calls": []}] * 9),
                               "fast", now=NOW)


def test_same_calendar_gives_same_ids_even_with_new_wording(tmp):
    v, cal = _setup(tmp)
    first = _check(v, cal, "Move it to 09:00?")
    second = _check(v, cal, "Shall I move it, 09:00?")
    assert first and [s["id"] for s in first] == [s["id"] for s in second]
    assert len({s["id"] for s in first}) == len(first)      # no two ideas share an id
    v.close()


def test_id_depends_on_what_the_idea_is_about():
    day = NOW.date()
    a = {"kind": "clash", "tool": {"name": "move_event", "arguments": {"title_or_id": "Tutor"}}}
    b = {"kind": "clash", "tool": {"name": "move_event", "arguments": {"title_or_id": "Lab"}}}
    assert proactive.idea_id(a, day) == proactive.idea_id(dict(a, fact="other words"), day)
    assert proactive.idea_id(a, day) != proactive.idea_id(b, day)
    assert proactive.idea_id(a, day) != proactive.idea_id(a, day + dt.timedelta(days=1))
    br = {"kind": "break", "tool": {"name": "add_event",
                                    "arguments": {"title": "Break", "start": "2026-11-24T11:00"}}}
    later = {"kind": "break", "tool": {"name": "add_event",
                                       "arguments": {"title": "Break", "start": "2026-11-24T15:00"}}}
    assert proactive.idea_id(br, day) != proactive.idea_id(later, day)


def test_two_ideas_about_the_same_thing_get_different_ids(tmp, monkeypatch):
    same = {"kind": "clash", "fact": "x 10:00",
            "tool": {"name": "move_event", "arguments": {"title_or_id": "Tutor"}}}
    monkeypatch.setattr(proactive, "find_issues", lambda *a, **k: [dict(same), dict(same)])
    v, cal = _setup(tmp)
    out = _check(v, cal, "x 10:00")
    assert len({s["id"] for s in out}) == 2
    v.close()


# ---- App side: done carries over, dismissed stays hidden until lock

@pytest.fixture
def app(tmp, monkeypatch):
    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault = Vault(os.path.join(tmp, "app.db"), "1234")
    a.ready = True
    rounds = [[{"id": "aaa", "kind": "clash", "text": "Move Tutor?",
                "tool": {"name": "move_event", "arguments": {"title_or_id": "Tutor"}}},
               {"id": "bbb", "kind": "focus", "text": "Block focus?",
                "tool": {"name": "add_event", "arguments": {"title": "Focus: Essay"}}}]]
    monkeypatch.setattr(web, "run_check", lambda *x, **k: [dict(s) for s in rounds[0]])
    a.check()
    web.Handler.app = a
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    a.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield a
    finally:
        srv.shutdown()
        if a.vault:
            a.vault.close()


def _call(a, path, body=None):
    req = urllib.request.Request(f"http://{a.host}{path}",
                                 data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST",
                                 headers={"X-Enclave-Token": a.token,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def test_done_idea_stays_done_after_next_round(app):
    app.suggestions[0]["done"] = "Moved 'Tutor' to 11:00."
    app.check()                                  # the 20-min round makes fresh dicts
    ideas = {s["id"]: s for s in app.suggestions}
    assert ideas["aaa"]["done"] == "Moved 'Tutor' to 11:00."
    assert "done" not in ideas["bbb"]
    assert app.api_do({"id": "aaa"})[0] == 409   # no second "Do it"


def test_dismissed_idea_stays_hidden_after_refresh_and_next_round(app):
    assert _call(app, "/api/suggestion/dismiss", {"id": "aaa"}) == {"ok": True}
    app.check()
    ids = [s["id"] for s in _call(app, "/api/suggestions")["suggestions"]]
    assert ids == ["bbb"]                        # a window refresh asks again: still hidden
    assert app.find_suggestion({"id": "aaa"}) is None
    assert app.find_suggestion({"index": 0})["id"] == "bbb"


def test_dismiss_needs_an_id_and_an_open_vault(app):
    assert app.api_dismiss({})[0] == 400
    assert app.api_dismiss({"id": "x" * 41})[0] == 400
    app.lock()
    assert app.api_dismiss({"id": "aaa"})[0] == 409


def test_lock_forgets_dismissed_ids(app):
    app.api_dismiss({"id": "aaa"})
    app.lock()
    assert app.dismissed == set()

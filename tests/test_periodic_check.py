"""Task 8: the proactive check runs again every few minutes while unlocked."""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import keystone.web as web
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

TICK = 0.02   # seconds between rounds in these tests (the real default is 20 min)


@pytest.fixture
def app(tmp, monkeypatch):
    """An unlocked App without Ollama, with run_check replaced by a counter."""
    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    a.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    a.llm = MockLLM([])
    a.calls = []

    def fake_check(vault, calendar, llm, model, files_root=None, activity=None, weather=None, **_):
        a.calls.append(time.monotonic())
        return [{"id": f"s{len(a.calls)}", "kind": "test", "text": f"round {len(a.calls)}"}]

    monkeypatch.setattr(web, "run_check", fake_check)
    try:
        yield a
    finally:
        a.stop_periodic()
        with a.busy:              # like App.lock(): wait for a round still running, so the
            if a.vault:           # thread never uses the sqlite connection while it closes
                a.vault.close()   # (that crashed the test run with a segfault, 1 in ~40 runs)


def _wait_for(cond, secs=2.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_runs_again_and_replaces_suggestions(app):
    app.suggestions = [{"id": "old", "kind": "test", "text": "from unlock"}]
    app.start_periodic(TICK)
    assert _wait_for(lambda: len(app.calls) >= 3)
    texts = [s["text"] for s in app.suggestions]
    assert len(texts) == 1 and texts[0].startswith("round ")    # replaced, not added to


def test_stops_after_lock(app):
    app.start_periodic(TICK)
    assert _wait_for(lambda: len(app.calls) >= 1)
    app.lock()
    assert app.check_stop is None and app.suggestions == []
    n = len(app.calls)
    time.sleep(TICK * 10)
    assert len(app.calls) == n and app.suggestions == []        # nothing after the lock


def test_stops_on_quit(app):
    app.start_periodic(TICK)
    assert _wait_for(lambda: len(app.calls) >= 1)
    app.stop()
    n = len(app.calls)
    time.sleep(TICK * 10)
    assert len(app.calls) <= n + 1                             # at most a round already running


def test_skips_while_busy(app):
    app.busy.acquire()                                         # a chat is running
    try:
        app.start_periodic(TICK)
        time.sleep(TICK * 10)
        assert app.calls == []
    finally:
        app.busy.release()
    assert _wait_for(lambda: len(app.calls) >= 1)              # runs again once the chat ends


def test_failed_round_keeps_old_suggestions(app, monkeypatch):
    tried = threading.Event()

    def broken(*a, **k):
        tried.set()
        raise RuntimeError("model gone")

    monkeypatch.setattr(web, "run_check", broken)
    app.suggestions = [{"id": "old", "kind": "test", "text": "keep me"}]
    app.start_periodic(TICK)
    assert tried.wait(2)
    time.sleep(TICK * 3)
    assert app.suggestions == [{"id": "old", "kind": "test", "text": "keep me"}]


def test_never_runs_a_tool(app, monkeypatch):
    def with_tool(*a, **k):
        return [{"id": "s1", "kind": "short_sleep", "text": "Move Standup?",
                 "tool": {"name": "delete_event", "arguments": {"title_or_id": "Standup"}}}]

    monkeypatch.setattr(web, "run_check", with_tool)
    app.calendar.add_event("Standup", "2026-11-24T08:00", 30)
    ran = []
    app._approve = lambda tool, args: ran.append(tool) or False
    app.start_periodic(TICK)
    assert _wait_for(lambda: app.suggestions and app.suggestions[0]["kind"] == "short_sleep")
    time.sleep(TICK * 3)
    assert ran == [] and [e["SUMMARY"] for e in app.calendar._events()] == ["Standup"]


def test_interval_from_config_and_zero_turns_it_off(app, monkeypatch):
    seen = []
    monkeypatch.setattr(web.threading, "Thread",
                        lambda target, args=(), daemon=None: seen.append(args) or
                        type("T", (), {"start": lambda self: None})())
    app.cfg["check_minutes"] = 5
    app.start_periodic()
    assert seen[-1][1] == 300
    app.cfg.pop("check_minutes")
    app.start_periodic()
    assert seen[-1][1] == 20 * 60                              # default
    n = len(seen)
    app.cfg["check_minutes"] = 0
    app.start_periodic()
    assert len(seen) == n and app.check_stop is None           # off: no thread


def test_new_unlock_stops_the_old_thread(app):
    app.start_periodic(TICK)
    first = app.check_stop
    app.start_periodic(TICK)
    assert first.is_set() and app.check_stop is not first


class SlowLLM(MockLLM):
    """Like the laptop: each model call takes a while."""
    def chat(self, *a, **k):
        time.sleep(0.3)
        return super().chat(*a, **k)


def test_chat_sent_during_a_round_waits_instead_of_409(tmp, monkeypatch):
    import json
    import urllib.request
    from http.server import ThreadingHTTPServer
    from keystone.agent import Agent
    from keystone.tools import FileTools

    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    a.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    a.llm = a.key_llm = SlowLLM([])           # unlock sets both (laptop model)
    a.agent = Agent(a.llm, a.vault, {"fast": "mock"},
                    FileTools(tmp).tools() + a.calendar.tools(), a._approve, auto_agent=False)
    a.ready = True
    in_round = threading.Event()

    def slow_check(vault, calendar, llm, model, files_root=None, activity=None, weather=None, **_):
        in_round.set()
        llm.chat(model, [{"role": "user", "content": "word the suggestion"}])
        return [{"id": "s1", "kind": "test", "text": "fresh"}]

    monkeypatch.setattr(web, "run_check", slow_check)
    web.Handler.app = a
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    a.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        a.start_periodic(TICK)
        assert in_round.wait(2) and a.checking                  # a round holds `busy` now
        req = urllib.request.Request(f"http://{a.host}/api/chat", method="POST",
                                     data=json.dumps({"text": "hi"}).encode(),
                                     headers={"X-Enclave-Token": a.token,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:      # a 409 would raise here
            types = [json.loads(line)["type"] for line in r]
        assert types[-1] == "done"
    finally:
        a.stop_periodic()
        srv.shutdown()
        a.vault.close()


def test_take_busy_still_refuses_a_second_chat(app):
    app.busy.acquire()                                          # a chat is running, no round
    try:
        t0 = time.monotonic()
        assert app.take_busy() is False
        assert time.monotonic() - t0 < 0.5                      # refused at once, as before
    finally:
        app.busy.release()


def test_calendar_change_in_chat_triggers_a_fresh_check():
    import keystone.web as web
    assert web.App._changed_calendar([{"tool": "add_event", "result": "Added 'Intervals' on Mon"}])
    assert not web.App._changed_calendar([{"tool": "list_events", "result": "..."}])
    assert not web.App._changed_calendar([{"tool": "add_event", "result": "Error: bad date"}])

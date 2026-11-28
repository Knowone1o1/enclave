"""K2 engine timer: every answer reports time to first words, words per second and which
engine answered (laptop or cloud boost). MockLLM only; no model, no network."""
import os
import queue
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.vault import Vault
import keystone.web as web


def test_words_per_sec():
    assert web.words_per_sec(0, None, None) is None          # nothing streamed
    assert web.words_per_sec(20, 1.0, 3.0) == 10
    assert web.words_per_sec(1, 2.0, 2.0) == 20              # one piece: no divide by zero
    assert web.words_per_sec(3, 0.0, 100.0) == 1             # never shows 0 words/s


def _app(tmp, engine, cloud=None):
    app = web.App.__new__(web.App)
    app.cfg = {"cloud": cloud} if cloud else {}
    app.engine = engine
    app.vault = Vault(os.path.join(tmp, f"{engine}.db"), "1234")
    app.agent = Agent(MockLLM([{"content": "Rest today, your Body Battery is low.",
                                "tool_calls": []},
                               {"content": "", "tool_calls": []}]),
                      app.vault, {"fast": "mock", "smart": "mock"}, [], lambda t, a: True)
    app.events, app.checking, app.chat_id, app.llm = None, False, None, app.agent.llm
    app.busy = threading.Lock(); app.busy.acquire()
    app._save_chat = lambda *a, **k: None
    return app


def _done(app):
    q = app.start_chat("How should I train today?", False)
    evs = []
    while (e := q.get(timeout=5)) is not None:
        evs.append(e)
    return next(e for e in evs if e["type"] == "done"), evs


def test_laptop_answer_has_timer(tmp):
    app = _app(tmp, "key")
    done, evs = _done(app)
    assert any(e["type"] == "token" for e in evs)
    assert done["engine"] == "on this laptop"
    assert isinstance(done["first"], float) and done["first"] <= done["secs"]
    assert isinstance(done["wps"], int) and done["wps"] >= 1
    app.vault.close()


def test_cloud_answer_names_the_cloud(tmp, monkeypatch):
    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setenv("KEYSTONE_CLOUD_API_KEY", "k")
    app = _app(tmp, "cloud", {"model": "gemini-x", "label": "Cloud boost · Gemini"})
    done, _ = _done(app)
    assert done["engine"] == "Cloud boost · Gemini"
    assert done["wps"] >= 1
    app.vault.close()


def test_window_shows_speed_and_engine():
    with open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"), encoding="utf-8") as fh:
        ui = fh.read()
    assert "words/s" in ui and "ev.engine" in ui and "ev.wps" in ui

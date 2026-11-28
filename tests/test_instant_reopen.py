"""Reopening the window while Enclave kept running: the chat opens at once, the unlock
check runs behind it, and a message waits for the check instead of being refused."""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import keystone.web as web
from keystone.llm import MockLLM, Ollama
from keystone.tools import CalendarTools
from keystone.vault import Vault


class Loaded(MockLLM):
    def __init__(self, names):
        super().__init__([])
        self.names = names

    def loaded(self):
        return self.names


@pytest.fixture(autouse=True)
def _close_vaults(tmp, monkeypatch):   # needs tmp, so it closes before tmp is deleted
    made = []
    real = Vault
    def track(*a, **k):
        v = real(*a, **k); made.append(v); return v
    monkeypatch.setattr(sys.modules[__name__], "Vault", track)
    yield
    for v in made:          # Windows can't delete an open database file
        try:
            v.close()
        except Exception:
            pass


def _app(tmp, monkeypatch, loaded, gate):
    a = web.App({"models": {"fast": "qwen3:4b"}, "files_root": tmp})
    a.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    a.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    a.llm = a.key_llm = Loaded(loaded)
    a.warmed = []

    class Agent:
        def warmup(self):
            a.warmed.append(1)
    a.agent = Agent()
    monkeypatch.setattr(a, "tidy_notes", lambda: None)

    def slow_check(*args, **kw):
        gate.wait(2)
        return []
    monkeypatch.setattr(web, "run_check", slow_check)
    return a


def _wait(cond, secs=2.0):
    end = time.monotonic() + secs
    while time.monotonic() < end and not cond():
        time.sleep(0.005)
    return cond()


def test_model_in_memory_opens_the_chat_before_the_check(tmp, monkeypatch):
    gate = threading.Event()
    a = _app(tmp, monkeypatch, ["qwen3:4b"], gate)
    t = threading.Thread(target=a._warmup, daemon=True); t.start()
    assert _wait(lambda: a.state()["chat_ready"])
    assert a.ready is False                       # the ideas are still being looked at
    got = []
    threading.Thread(target=lambda: got.append(a.take_busy()), daemon=True).start()
    time.sleep(0.05)
    assert got == []                              # a message waits for the check...
    gate.set(); t.join(2)
    assert _wait(lambda: got == [True])           # ...then runs, instead of "still answering"
    a.busy.release()
    assert a.ready and a.warmed == []             # no prompt warm-up needed, model is loaded


def test_cold_start_still_shows_loading_until_done(tmp, monkeypatch):
    gate = threading.Event(); gate.set()
    a = _app(tmp, monkeypatch, [], gate)
    assert a.state()["chat_ready"] is False
    a._warmup()
    assert a.ready and a.state()["chat_ready"] and a.warmed == [1]


def test_lock_resets_chat_ready(tmp, monkeypatch):
    gate = threading.Event(); gate.set()
    a = _app(tmp, monkeypatch, ["qwen3:4b"], gate)
    a._warmup()
    a.lock()
    assert a.state()["chat_ready"] is False


def test_ollama_loaded_is_empty_when_unreachable():
    assert Ollama("http://127.0.0.1:9").loaded() == []


def test_window_waits_on_chat_ready():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "keystone", "ui", "index.html"), encoding="utf-8").read()
    assert "st.chat_ready" in html

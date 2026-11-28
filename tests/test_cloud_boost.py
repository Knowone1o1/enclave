"""Cloud boost: switch the agent between the laptop model and an OpenAI-compatible cloud API
(e.g. Gemini). Uses a fake local server; no real network."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from keystone.agent import Agent
from keystone.llm import MockLLM, OpenAICompat
from keystone.tools import CalendarTools
from keystone.vault import Vault

SEEN = []
MODE = {"chat": "ok"}   # K3: "500" or "hang" makes chat answers fail (the probe still works)


class FakeCloud(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"auth": self.headers.get("Authorization"), "body": body})
        if self.headers.get("Authorization") != "Bearer good-key":
            self.send_response(401); self.end_headers(); return
        if body.get("stream") and MODE["chat"] == "act-then-500":
            MODE["chat"] = "500"                         # next answer fails
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            c = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
                "name": "add_event", "arguments": json.dumps(
                    {"title": "Run", "start": "2030-01-02T07:00"})}}]}}]}
            self.wfile.write(f"data: {json.dumps(c)}\n\ndata: [DONE]\n\n".encode())
            return
        if body.get("stream") and MODE["chat"] == "500":
            self.send_response(500); self.end_headers(); return
        if body.get("stream") and MODE["chat"] == "hang":
            time.sleep(3); return                        # never says a word
        if not body.get("stream"):
            out = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
            self.wfile.write(out); return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        if body.get("tools") and not any(m["role"] == "tool" for m in body["messages"]):
            chunks = [{"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
                          "name": "list_events", "arguments": "{\"days_"}}]}}]},
                      {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
                          "arguments": "ahead\": 3}"}}]}}]}]
        else:
            chunks = [{"choices": [{"delta": {"content": "Hello "}}]},
                      {"choices": [{"delta": {"content": "from the cloud."}}]}]
        for c in chunks:
            self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def cloud():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeCloud)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    SEEN.clear()
    MODE["chat"] = "ok"
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


def test_streaming_text_and_tool_calls(cloud):
    llm = OpenAICompat(cloud, "good-key")
    pieces = []
    out = llm.chat("gemini-x", [{"role": "user", "content": "hi"}], on_token=pieces.append)
    assert pieces == ["Hello ", "from the cloud."] and out["content"] == "Hello from the cloud."
    out = llm.chat("gemini-x", [{"role": "user", "content": "calendar?"}],
                   tools=[{"type": "function"}], on_token=pieces.append)
    assert out["tool_calls"] == [{"name": "list_events", "arguments": {"days_ahead": 3}}]


def _app(tmp, monkeypatch, cloud_url, key="good-key"):
    import keystone.web as web
    monkeypatch.setattr(web, "HOME", tmp)
    with open(os.path.join(tmp, "cloud_key.txt"), "w") as fh:
        fh.write(key + "\n")
    cfg = {"models": {"fast": "qwen-4b", "smart": "qwen-4b"}, "files_root": tmp,
           "cloud": {"base_url": cloud_url, "model": "gemini-x", "label": "Cloud boost · Gemini"}}
    app = web.App(cfg)
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.llm = app.key_llm = MockLLM([])
    app.key_models = dict(cfg["models"])
    app.agent = Agent(app.llm, app.vault, cfg["models"], app.calendar.tools(), app._approve)
    return app


def test_switch_to_cloud_and_back(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    assert app.engine_state()["cloud"]["ready"] is True
    st = app.set_engine("cloud", confirm=True)
    assert st["engine"] == "cloud" and isinstance(app.agent.llm, OpenAICompat)
    assert app.agent.models["fast"] == "gemini-x"            # agent shares the dict
    reply = app.agent.ask("Tell me about my week", on_token=lambda *_: None)
    assert "cloud" in json.dumps(reply)
    assert SEEN[-1]["body"]["model"] == "gemini-x"
    st = app.set_engine("key")
    assert st["engine"] == "key" and app.agent.llm is app.key_llm
    assert app.agent.models == {"fast": "qwen-4b", "smart": "qwen-4b"}
    app.set_engine("cloud", confirm=True)
    app.lock()                                               # lock always returns to the laptop
    assert app.engine == "key" and app.cfg["models"]["fast"] == "qwen-4b"


def test_bad_key_or_missing_setup_stays_on_laptop(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud, key="wrong")
    with pytest.raises(RuntimeError, match="Couldn't reach the cloud model"):
        app.set_engine("cloud", confirm=True)
    assert app.engine == "key" and app.agent.llm is app.key_llm
    os.remove(os.path.join(tmp, "cloud_key.txt"))
    assert app.engine_state()["cloud"]["ready"] is False
    with pytest.raises(RuntimeError, match="isn't set up"):
        app.set_engine("cloud", confirm=True)
    with pytest.raises(ValueError):
        app.set_engine("mars")


# ---- task 46 (K2b): cloud boost only with demo data
def test_real_vault_asks_once_before_cloud(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    SEEN.clear()
    st = app.set_engine("cloud")                             # no OK yet: nothing is sent
    assert st["needs_ok"] and "Google" in st["needs_ok"] and st["engine"] == "key"
    assert app.engine == "key" and SEEN == []
    st = app.set_engine("cloud", confirm=True)
    assert st["engine"] == "cloud" and "needs_ok" not in st
    assert "Use demo data" in st["cloud_warning"] and st["demo"] is False
    app.set_engine("key")                                    # "Back to laptop"
    assert app.engine_state()["cloud_warning"] == ""
    assert app.set_engine("cloud")["engine"] == "cloud"      # asked once: no second question
    app.lock()
    assert app.cloud_real_ok is False                        # after unlock it asks again


def test_failed_cloud_switch_does_not_count_as_ok(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud, key="wrong")
    with pytest.raises(RuntimeError):
        app.set_engine("cloud", confirm=True)
    assert app.cloud_real_ok is False and app.engine == "key"


def test_demo_data_switches_without_asking_and_no_warning(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app.demo = True
    st = app.set_engine("cloud")
    assert st["engine"] == "cloud" and "needs_ok" not in st and st["cloud_warning"] == ""
    assert app.cloud_real_ok is False                        # demo OK never carries to the real vault


def test_allow_real_vault_config_skips_the_question(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app.cfg["cloud"]["allow_real_vault"] = True
    st = app.set_engine("cloud")
    assert st["engine"] == "cloud" and "needs_ok" not in st
    assert st["cloud_warning"]                               # the yellow line still shows


def test_ui_has_warning_line_and_back_button():
    ui = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "keystone", "ui", "index.html"), encoding="utf-8").read()
    assert 'id="cloudWarn"' in ui and 'id="cloudBack"' in ui and "needs_ok" in ui


# ---- K3: a failing cloud falls back to the laptop, once
def _chat(app, text="How should I train today?", agent=False):
    app.busy.acquire()
    q = app.start_chat(text, agent)
    evs = []
    while (e := q.get(timeout=15)) is not None:
        evs.append(e)
        if e["type"] == "approve":
            app.answer(e["id"], True)                    # Sam taps Allow
    return evs


@pytest.mark.parametrize("mode", ["500", "hang"])
def test_cloud_failure_answers_on_laptop(tmp, monkeypatch, cloud, mode):
    app = _app(tmp, monkeypatch, cloud)
    app.cfg["cloud"]["timeout_s"] = 1                    # "hang" = silent for 1 s is enough
    app._save_chat = lambda *a, **k: None
    app.set_engine("cloud", confirm=True)
    app.key_llm.script = [{"content": "Rest today, your sleep was short.", "tool_calls": []}]
    MODE["chat"] = mode
    sent_before = len(SEEN)
    evs = _chat(app)
    assert not any(e["type"] == "error" for e in evs), evs
    done = next(e for e in evs if e["type"] == "done")
    assert done["reply"] == "Rest today, your sleep was short."
    assert done["engine"] == "on this laptop"
    assert done["fallback"] == "Cloud boost unreachable — answered on this laptop."
    assert {"type": "engine", "engine": "key",
            "note": done["fallback"]} in evs
    assert app.engine == "key" and app.agent.llm is app.key_llm
    assert app.agent.models == {"fast": "qwen-4b", "smart": "qwen-4b"}
    assert len(SEEN) - sent_before == 1                  # the cloud was tried once, no loop
    # the failed turn isn't kept twice in the chat history
    users = [m for m in app.agent.history if m["role"] == "user"]
    assert len(users) == 1
    app.vault.close()


def test_laptop_failure_is_not_hidden(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app._save_chat = lambda *a, **k: None

    def broken(*a, **k):
        raise ConnectionError("Ollama is down")
    app.key_llm.chat = broken
    evs = _chat(app)
    assert any(e["type"] == "error" for e in evs)
    assert not any(e.get("fallback") for e in evs)
    app.vault.close()


def test_working_cloud_has_no_fallback(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app._save_chat = lambda *a, **k: None
    app.set_engine("cloud", confirm=True)
    evs = _chat(app)
    done = next(e for e in evs if e["type"] == "done")
    assert done["fallback"] is None and app.engine == "cloud"
    app.vault.close()


def test_cloud_failure_after_an_action_does_not_redo_it(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app._save_chat = lambda *a, **k: None
    app.check = lambda **k: None                         # no idea refresh in this test
    app.set_engine("cloud", confirm=True)
    laptop_calls = len(app.key_llm.calls)
    MODE["chat"] = "act-then-500"
    evs = _chat(app, "Put a run in my calendar", agent=True)
    assert not any(e["type"] == "error" for e in evs), evs
    assert sum(e["type"] == "approve" for e in evs) == 1     # asked once
    assert open(os.path.join(tmp, "c.ics")).read().count("SUMMARY:Run") == 1   # done once
    from keystone.agent import LEARN_SYSTEM              # only the memory step may run after
    asked = [c for c in app.key_llm.calls[laptop_calls:]
             if c["messages"][0]["content"] != LEARN_SYSTEM]
    assert asked == []                                   # laptop model was not asked to answer
    done = next(e for e in evs if e["type"] == "done")
    assert done["fallback"].startswith("Cloud boost stopped after doing: add_event.")
    assert done["reply"] == done["fallback"] and done["engine"] == "on this laptop"
    assert app.engine == "key"
    assert app.agent.history[-1] == {"role": "assistant", "content": done["fallback"]}
    app.vault.close()


def test_unreadable_cloud_reply_is_a_cloud_error(cloud):
    from keystone.llm import CloudError
    llm = OpenAICompat(cloud, "good-key")
    llm._req = lambda *a, **k: {"choices": []}           # broken reply: no message
    with pytest.raises(CloudError):
        llm.chat("gemini-x", [{"role": "user", "content": "hi"}])


def test_old_action_does_not_block_a_later_fallback(tmp, monkeypatch, cloud):
    import keystone.web as web
    app = _app(tmp, monkeypatch, cloud)
    app._save_chat = lambda *a, **k: None
    app.check = lambda **k: None
    # turn 1 on the laptop: an approved add_event runs
    app.key_llm.script = [{"content": "", "tool_calls": [{"name": "add_event", "arguments": {
                              "title": "Swim", "start": "2030-01-03T08:00"}}]},
                          {"content": "Added your swim.", "tool_calls": []}]
    evs = _chat(app, "Put a swim in my calendar", agent=True)
    assert next(e for e in evs if e["type"] == "done")["reply"] == "Added your swim."
    assert app.agent.changed                             # it did record the change
    # turn 2 on the cloud, which fails: a plain laptop answer, not "stopped after doing"
    app.set_engine("cloud", confirm=True)
    app.key_llm.script = [{"content": "Rest today.", "tool_calls": []}]
    MODE["chat"] = "500"
    done = next(e for e in _chat(app) if e["type"] == "done")
    assert done["fallback"] == web.CLOUD_FALLBACK_NOTE
    assert done["reply"] == "Rest today." and done["actions"] == []
    app.vault.close()

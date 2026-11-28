"""Task 78: cloud boost on the REAL vault never sends health data to the cloud.
Demo data and the laptop engine behave as before. Fake local cloud server; no real network."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

SEEN = []
# a health day with numbers that appear nowhere else in the test
DAY = {"date": "2026-11-25", "sleep_hours": 5.2, "resting_hr": 47, "steps": 12345,
       "body_battery_low": 38, "body_battery_high": 71}
QUESTION = "How did I sleep and how many steps did I do?"


class FakeCloud(BaseHTTPRequestHandler):
    """Answers like Gemini's OpenAI-compatible API: with tools it first asks for
    health_days, then gives a short answer."""
    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        SEEN.append(raw.decode("utf-8"))
        body = json.loads(raw)
        if not body.get("stream"):
            out = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(out)))
            self.end_headers(); self.wfile.write(out); return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        if body.get("tools") and not any(m["role"] == "tool" for m in body["messages"]):
            delta = {"tool_calls": [{"index": 0, "function": {
                "name": "health_days", "arguments": "{\"days\": 3}"}}]}
        else:
            delta = {"content": "Here is what I can say."}
        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def cloud():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeCloud)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    SEEN.clear()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


def _app(tmp, monkeypatch, cloud_url):
    import keystone.web as web
    monkeypatch.setattr(web, "HOME", tmp)
    with open(os.path.join(tmp, "cloud_key.txt"), "w") as fh:
        fh.write("good-key\n")
    cfg = {"models": {"fast": "qwen-4b", "smart": "qwen-4b"}, "files_root": tmp,
           "cloud": {"base_url": cloud_url, "model": "gemini-x", "allow_real_vault": True}}
    app = web.App(cfg)
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.vault.add(json.dumps(DAY), kind="health")
    app.vault.add("Sam is training for a 10K.", kind="fact")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.llm = app.key_llm = MockLLM([])
    app.key_models = dict(cfg["models"])
    tools = app.calendar.tools() + [app.health_tool(app.vault)]   # the real health_days tool
    app.agent = Agent(app.llm, app.vault, cfg["models"], tools, app._approve)
    app._save_chat = lambda *a, **k: None
    app.check = lambda **k: None
    return app


def _chat(app, text=QUESTION):
    app.busy.acquire()
    q = app.start_chat(text, True)
    evs = []
    while (e := q.get(timeout=15)) is not None:
        evs.append(e)
    assert not any(e["type"] == "error" for e in evs), evs
    return evs


def _has_health(text: str) -> bool:
    # the raw memory (JSON) or the tool's plain-text summary
    return any(x in text for x in ("12345", "12,345", "sleep_hours", "resting HR 47"))


def test_real_vault_cloud_sends_no_health_data(tmp, monkeypatch, cloud):
    import keystone.web as web
    app = _app(tmp, monkeypatch, cloud)
    st = app.set_engine("cloud")                     # allow_real_vault: no question
    assert st["engine"] == "cloud" and "health data is never sent" in st["cloud_warning"]
    evs = _chat(app)
    done = next(e for e in evs if e["type"] == "done")
    assert done["engine"] != "on this laptop"        # the cloud really answered
    bodies = [b for b in SEEN if '"stream": true' in b]
    assert len(bodies) >= 2                          # the tool call + the answer after it
    assert not any(_has_health(b) for b in SEEN), "health data reached the cloud"
    assert any(json.dumps(web.HEALTH_STAYS)[1:-1] in b for b in bodies)
    assert any("training for a 10K" in b for b in bodies)   # other memories still go
    app.vault.close()


def test_demo_data_cloud_is_unchanged(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app.demo = True
    app.set_engine("cloud")
    _chat(app)
    assert any("12,345 steps" in b for b in SEEN)     # demo: the tool result goes as before
    assert app.agent.hide_health is False
    app.vault.close()


def test_laptop_engine_is_unchanged(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    app.key_llm.script = [{"content": "", "tool_calls": [{"name": "health_days",
                                                          "arguments": {"days": 3}}]},
                          {"content": "You slept 5.2 h.", "tool_calls": []}]
    _chat(app)
    sent = json.dumps(app.key_llm.calls)
    assert "12,345 steps" in sent                     # the tool result, on the laptop
    assert SEEN == []                                 # nothing went to the cloud
    app.vault.close()


def test_back_to_laptop_shows_health_again(tmp, monkeypatch, cloud):
    import keystone.web as web
    app = _app(tmp, monkeypatch, cloud)
    tool = app.agent.tools["health_days"]
    app.set_engine("cloud")
    assert tool.fn(days=3) == web.HEALTH_STAYS and app.agent.hide_health
    app.set_engine("key")
    assert "12,345 steps" in tool.fn(days=3) and not app.agent.hide_health
    app.vault.close()


def test_tool_list_bytes_are_identical(tmp, monkeypatch, cloud):
    app = _app(tmp, monkeypatch, cloud)
    before = json.dumps(app.agent._schemas())
    app.set_engine("cloud")
    assert json.dumps(app.agent._schemas()) == before
    app.vault.close()


def test_recall_skips_health_kind_only_when_hidden(tmp):
    """Guard: recall reads facts and notes today, but if health memories ever join the
    recall, cloud on the real vault still leaves them out."""
    from keystone.vault import Memory
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    a = Agent(MockLLM([]), v, {"fast": "m", "smart": "m"}, [], lambda *a: True)
    mems = [Memory(1, "fact", "Sam runs.", "", None),
            Memory(2, "health", json.dumps(DAY), "", None)]
    v.items = lambda kinds=("fact", "note"): list(mems)
    assert [m.kind for m in a._recall("sleep?")] == ["fact", "health"]
    a.hide_health = True
    assert [m.kind for m in a._recall("sleep?")] == ["fact"]
    v.close()


def test_background_check_never_uses_the_cloud(tmp, monkeypatch, cloud):
    """Review of #172: the 20-min idea check words its ideas with the LAPTOP model, even
    while cloud boost is on, so a sleep number never reaches the cloud."""
    import datetime as dt
    import keystone.proactive as proactive
    import keystone.web as web
    app = _app(tmp, monkeypatch, cloud)
    monkeypatch.setattr(proactive, "_now", lambda: dt.datetime(2026, 11, 25, 7, 30))
    app.calendar.add_event("Team standup", "2026-11-25T09:30", 30)
    app.set_engine("cloud")
    SEEN.clear()                                      # forget the set-up "Reply with OK."
    web.App.check(app)                                # the real check, not the test stub
    texts = " ".join(s["text"] for s in app.suggestions)
    assert "5.2" in texts                             # the short-sleep idea is there
    assert SEEN == [], "the background check called the cloud"
    assert app.key_llm.calls                          # the laptop model did the wording
    app.vault.close()


def test_background_check_without_laptop_model_keeps_plain_fact(tmp, monkeypatch, cloud):
    import datetime as dt
    import keystone.proactive as proactive
    import keystone.web as web
    app = _app(tmp, monkeypatch, cloud)
    monkeypatch.setattr(proactive, "_now", lambda: dt.datetime(2026, 11, 25, 7, 30))
    app.calendar.add_event("Team standup", "2026-11-25T09:30", 30)
    app.set_engine("cloud")
    app.key_llm = None
    SEEN.clear()
    web.App.check(app)
    assert "5.2" in " ".join(s["text"] for s in app.suggestions)
    assert SEEN == []
    app.vault.close()

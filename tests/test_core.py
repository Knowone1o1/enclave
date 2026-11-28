import os
import sqlite3
import sys
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from keystone.vault import Vault, WrongPin
from keystone.router import route
from keystone.tools import FileTools, CalendarTools
from keystone.agent import Agent
from keystone.llm import MockLLM

MODELS = {"fast": "f", "smart": "s", "vision": "v"}


def test_vault_encrypts_and_locks(tmp):
    p = os.path.join(tmp, "v.db")
    v = Vault(p, "1234"); v.add("My dog is called Bami"); v.close()
    raw = b"".join(r[0] for r in sqlite3.connect(p).execute("SELECT blob FROM items"))
    assert b"Bami" not in raw                       # nothing readable on disk
    with pytest.raises(WrongPin):
        Vault(p, "0000")
    v = Vault(p, "1234")
    assert v.all()[0].text == "My dog is called Bami"


def test_keyword_recall(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1")
    v.add("Graduates from Leiden University in summer 2027")
    v.add("Prefers tea over coffee")
    hits = v.search("when do I graduate from university?")
    assert hits and "Leiden" in hits[0].text


def test_router():
    assert route("hi") == "fast"
    assert route("plan my week") == "smart"
    assert route("what is this", has_image=True) == "vision"
    assert route("hi", override="smart") == "smart"


def test_file_sandbox(tmp):
    ft = FileTools(tmp)
    open(os.path.join(tmp, "notes.txt"), "w").write("OTIF target 95%")
    assert "notes.txt" in ft.list_files()
    assert "OTIF" in ft.search_files("otif")
    with pytest.raises(PermissionError):
        ft.read_file("../../etc/passwd")


def test_calendar_roundtrip(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    start = (dt.datetime.now() + dt.timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    cal.add_event("Pilot tester call", start.isoformat())
    assert "Pilot tester call" in cal.list_events(3)


def test_agent_remembers_across_sessions(tmp):
    p = os.path.join(tmp, "v.db")
    llm = MockLLM([
        {"content": "Noted!", "tool_calls": []},
        {"content": "Is vegetarian", "tool_calls": []},      # the automatic memory step (learn)
    ])
    a = Agent(llm, Vault(p, "9"), MODELS, [], approve=lambda *_: True)
    out = a.ask("I'm vegetarian, remember that")
    assert out["reply"] == "Noted!"
    assert a.learn("I'm vegetarian, remember that", out["actions"]) == ["Is vegetarian"]
    a.vault.close()
    # new session: memory rides along with the newest user message
    llm2 = MockLLM([{"content": "Something vegetarian.", "tool_calls": []}])
    b = Agent(llm2, Vault(p, "9"), MODELS, [], approve=lambda *_: True)
    b.ask("what should I cook, vegetarian ideas?")
    sent = llm2.calls[0]["messages"]
    assert "Is vegetarian" in sent[-1]["content"]
    assert "Is vegetarian" not in sent[0]["content"]   # system prompt stays fixed (cacheable)


def test_prompt_prefix_stable_between_turns(tmp):
    llm = MockLLM([{"content": "a", "tool_calls": []}, {"content": "b", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, [], approve=lambda *_: True)
    a.vault.add("Studies in Leiden", "fact")
    a.ask("hello Leiden"); a.ask("thanks")
    first, second = llm.calls[0]["messages"], llm.calls[1]["messages"]
    assert second[0] == first[0]                       # same system prompt
    assert second[1]["content"] == "hello Leiden"  # old turn stored without memory notes
    a.warmup()                                         # runs without error on the mock


def test_approval_gate_blocks_writes(tmp):
    ft = FileTools(tmp)
    llm = MockLLM([
        {"content": "", "tool_calls": [{"name": "write_file", "arguments": {"path": "x.txt", "content": "hi"}}]},
        {"content": "Okay, I didn't write it.", "tool_calls": []},
    ])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, ft.tools(), approve=lambda *_: False)
    out = a.ask("write a file x.txt")
    assert not os.path.exists(os.path.join(tmp, "x.txt"))
    assert out["actions"][0]["result"] == "The user declined this action."
    assert any('"denied"' in m.text for m in a.vault.all("log"))


def test_agent_uses_read_tool_and_routes_smart(tmp):
    ft = FileTools(tmp)
    open(os.path.join(tmp, "plan.md"), "w").write("Week 1: build core")
    llm = MockLLM([
        {"content": "", "tool_calls": [{"name": "read_file", "arguments": {"path": "plan.md"}}]},
        {"content": "Week 1 is building the core.", "tool_calls": []},
    ])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, ft.tools(), approve=lambda *_: True)
    out = a.ask("read my plan file")
    assert out["role"] == "smart" and llm.calls[0]["model"] == "s"
    assert "build core" in llm.calls[1]["messages"][-1]["content"]


def test_openai_compat_backend_roundtrip():
    import json, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from keystone.llm import OpenAICompat
    seen = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["body"] = body
            out = {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "x", "type": "function", "function": {"name": "list_files", "arguments": "{\"path\": \".\"}"}}]}}]}
            data = json.dumps(out).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    llm = OpenAICompat(f"http://127.0.0.1:{srv.server_port}/v1")
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "a", "arguments": {"k": 1}}}]},
            {"role": "tool", "content": "res"}]
    r = llm.chat("m", msgs, tools=[{"type": "function"}])
    srv.shutdown()
    assert r["tool_calls"] == [{"name": "list_files", "arguments": {"path": "."}}]
    sent = seen["body"]["messages"]
    assert sent[1]["tool_calls"][0]["function"]["arguments"] == '{"k": 1}'
    assert sent[2]["tool_call_id"] == sent[1]["tool_calls"][0]["id"]


def test_strip_thinking():
    from keystone.llm import strip_thinking
    assert strip_thinking("<think>hmm</think>\n\nHello!") == "Hello!"
    assert strip_thinking("Let me check...\n</think>\n\nHello, Sam!") == "Hello, Sam!"
    assert strip_thinking("Plain answer") == "Plain answer"


def test_remember_skips_duplicates(tmp):
    llm = MockLLM([])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, [], approve=lambda *_: True)
    assert a._remember("My name is Sam") == "Saved."
    assert a._remember("my name is Sam.") == "Already known."
    assert len(a.vault.all("fact")) == 1


def test_chat_mode_skips_tools(tmp):
    llm = MockLLM([{"content": "Doing well!", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, FileTools(tmp).tools(),
              approve=lambda *_: True)
    out = a.ask("how are you today?")
    assert out["mode"] == "chat" and out["reply"] == "Doing well!"
    assert len(llm.calls) == 1 and llm.calls[0]["tools"] is None   # short prompt, no tools


def test_model_can_escalate_to_agent(tmp):
    open(os.path.join(tmp, "otif.txt"), "w").write("OTIF target 95%")
    llm = MockLLM([
        {"content": "[AGENT]", "tool_calls": []},                                    # chat mode: needs tools
        {"content": "", "tool_calls": [{"name": "search_files", "arguments": {"query": "otif"}}]},
        {"content": "Your OTIF target is 95%.", "tool_calls": []},
    ])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, FileTools(tmp).tools(),
              approve=lambda *_: True)
    out = a.ask("what was my OTIF target again?")
    assert out["mode"] == "agent" and "95%" in out["reply"]
    assert llm.calls[0]["tools"] is None and llm.calls[1]["tools"]
    assert out["actions"][0]["tool"] == "search_files"
    assert a.history[-1]["content"] == ("Your OTIF target is 95%.\n"         # no [AGENT] left in history,
                                         "[Sources used: your Enclave files folder]")  # but where it came from


def test_obvious_tool_request_goes_straight_to_agent(tmp):
    llm = MockLLM([{"content": "Nothing scheduled.", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, [], approve=lambda *_: True)
    out = a.ask("what's on my calendar tomorrow?")
    assert out["mode"] == "agent" and len(llm.calls) == 1 and llm.calls[0]["tools"] is not None


def test_streaming_and_signal_gate(tmp):
    from keystone.agent import _SignalGate
    seen = []
    g = _SignalGate(seen.append)
    for p in ["[AG", "ENT]"]:
        g.feed(p)
    assert g.state == "agent" and seen == []          # [AGENT] never reaches the user
    seen.clear(); g = _SignalGate(seen.append)
    for p in ["Hel", "lo ", "Sam"]:
        g.feed(p)
    assert "".join(seen) == "Hello Sam"

    llm = MockLLM([{"content": "Hi there Sam", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, [], approve=lambda *_: True)
    out_text = []
    out = a.ask("hey", on_token=out_text.append)
    assert out["streamed"] and "".join(out_text).strip() == "Hi there Sam"


def test_small_vault_skips_embedding(tmp):
    class CountingMock(MockLLM):
        embeds = 0
        def embed(self, model, text):
            CountingMock.embeds += 1
            return None
    llm = CountingMock([{"content": "ok", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, [], approve=lambda *_: True,
              embed_model="e")
    a.vault.add("Name is Sam", "fact")
    a.ask("hi")
    assert CountingMock.embeds == 0
    assert "Name is Sam" in llm.calls[0]["messages"][-1]["content"]


def test_window_server_end_to_end(tmp, monkeypatch):
    """Unlock, chat with streaming, approve a tool call, memories, lock - over real HTTP."""
    import json as _json, threading, time, urllib.request, urllib.error
    from http.server import ThreadingHTTPServer
    import keystone.web as web
    from keystone.llm import MockLLM

    monkeypatch.setattr(web, "HOME", tmp)
    import datetime as dt, keystone.proactive as proactive
    # Pin the clock to late evening so the proactive check finds nothing (no dinner card)
    # and doesn't use up one of the scripted model replies below.
    monkeypatch.setattr(proactive, "_now", lambda: dt.datetime(2026, 11, 24, 22, 0))
    script = [
        {"content": "", "tool_calls": []}, {"content": "", "tool_calls": []},                  # warmup calls
        {"content": "Hello Sam, nice to meet you", "tool_calls": []},                     # chat mode
        {"content": "", "tool_calls": [{"name": "write_file",
                                        "arguments": {"path": "note.txt", "content": "hi"}}]},  # agent
        {"content": "Saved your note.", "tool_calls": []},
    ]
    mock = MockLLM(script)
    monkeypatch.setattr(web, "make_backend", lambda cfg: mock)
    cfg = {"models": {"fast": "mock", "smart": "mock", "vision": "mock"}, "files_root": os.path.join(tmp, "files")}
    app = web.App(cfg)
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.server = srv
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://{app.host}"

    def call(path, body=None, token=app.token):
        req = urllib.request.Request(base + path, data=None if body is None else _json.dumps(body).encode(),
                                     headers={"X-Enclave-Token": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read().decode()

    # page loads; API refuses a wrong token
    assert "Enclave" in call("/", token="")
    try:
        call("/api/state", token="nope"); assert False
    except urllib.error.HTTPError as e:
        assert e.code == 403
    assert _json.loads(call("/api/state"))["first_run"] is True

    # too-short PIN refused, then create with the PIN typed once
    try:
        call("/api/unlock", {"pin": "12"}); assert False
    except urllib.error.HTTPError as e:
        assert e.code == 400
    call("/api/unlock", {"pin": "1234"})
    for _ in range(50):
        if _json.loads(call("/api/state"))["ready"]:
            break
        time.sleep(0.05)

    # chat mode streams tokens
    lines = [_json.loads(l) for l in call("/api/chat", {"text": "hi there"}).splitlines() if l]
    assert any(e["type"] == "token" for e in lines)
    assert lines[-1]["type"] == "done" and lines[-1]["mode"] == "chat"

    # forced agent mode -> approval event -> approve from a second connection
    events = []
    def chat():
        for l in call("/api/chat", {"text": "save a note", "agent": True}).splitlines():
            if l:
                ev = _json.loads(l); events.append(ev)
    t = threading.Thread(target=chat); t.start()
    for _ in range(100):
        if any(e["type"] == "approve" for e in events) or app.pending:
            break
        time.sleep(0.05)
    aid = next(iter(app.pending))
    call("/api/approve", {"id": aid, "ok": True})
    t.join(10)
    assert events[-1]["type"] == "done" and events[-1]["mode"] == "agent"
    assert open(os.path.join(tmp, "files", "note.txt")).read() == "hi"

    # memories add / list / forget
    call("/api/remember", {"text": "Name is Sam"})
    mems = _json.loads(call("/api/memories"))["memories"]
    assert mems and mems[0]["text"] == "Name is Sam"
    call("/api/forget", {"id": mems[0]["id"]})
    assert _json.loads(call("/api/memories"))["memories"] == []

    # Lock = back to the PIN screen; the server keeps running and the same PIN unlocks again
    call("/api/lock", {})
    st = _json.loads(call("/api/state"))
    assert st["locked"] is True and st["first_run"] is False and app.agent is None
    try:
        call("/api/memories"); assert False
    except urllib.error.HTTPError as e:
        assert e.code == 409
    try:
        call("/api/unlock", {"pin": "9999"}); assert False
    except urllib.error.HTTPError as e:
        assert e.code in (400, 401, 403)
    call("/api/unlock", {"pin": "1234"})
    for _ in range(50):
        if _json.loads(call("/api/state"))["ready"]:
            break
        time.sleep(0.05)
    assert _json.loads(call("/api/state"))["locked"] is False

    call("/api/quit", {})
    time.sleep(0.6)
    assert app.vault is None


def test_watchdog_locks_only_on_window_close_or_key_removed(tmp, monkeypatch):
    """Being in another app (no pings for minutes) must not lock; closing the window or
    unplugging the key (data folder gone) does."""
    import shutil, threading, time
    import keystone.web as web
    monkeypatch.setattr(web.time, "sleep", lambda s: None)
    cfg = {"models": {"fast": "mock", "smart": "mock", "vision": "mock"}}

    class FakeBrowser:
        def __init__(self): self.code = None
        def poll(self): return self.code

    home = os.path.join(tmp, "keyhome"); os.makedirs(home)
    monkeypatch.setattr(web, "HOME", home)

    # 1) window open, no pings for 10 minutes -> still running
    app = web.App(cfg); app.browser = FakeBrowser(); app.browser_started = time.time() - 60
    app.last_ping = time.time() - 600
    stops = []
    app.stop = lambda: (stops.append(1), setattr(app, "stopping", True))
    loops = {"n": 0}
    real_isdir = os.path.isdir
    def isdir(p):
        loops["n"] += 1
        if loops["n"] > 20: app.stopping = True   # end the loop
        return real_isdir(p)
    monkeypatch.setattr(web.os.path, "isdir", isdir)
    app.watchdog()
    assert stops == []

    # 2) window closed -> vault locked, Enclave keeps running (opens again instantly)
    app = web.App(cfg); app.browser = FakeBrowser(); app.browser.code = 0
    app.browser_started = time.time() - 60
    stops = []; app.stop = lambda: (stops.append(1), setattr(app, "stopping", True))
    locks = []; app.vault = object(); app.lock = lambda: (locks.append(1), setattr(app, "vault", None))
    loops["n"] = 0; app.watchdog()
    assert stops == [] and locks == [1] and app.browser is None and app.vault is None

    # 2b) same with "keep_running": false -> stop, like before
    app = web.App(dict(cfg, keep_running=False)); app.browser = FakeBrowser(); app.browser.code = 0
    app.browser_started = time.time() - 60
    stops = []; app.stop = lambda: (stops.append(1), setattr(app, "stopping", True))
    loops["n"] = 0; app.watchdog()
    assert stops == [1]

    # 3) Edge handed off right away -> no stop, falls back to the heartbeat
    app = web.App(cfg); app.browser = FakeBrowser(); app.browser.code = 0
    app.browser_started = time.time()
    stops = []; app.stop = lambda: (stops.append(1), setattr(app, "stopping", True))
    loops["n"] = 0; app.watchdog()
    assert stops == [] and app.browser is None

    # 4) key unplugged (data folder disappears) -> stop
    app = web.App(cfg); app.browser = FakeBrowser(); app.browser_started = time.time() - 60
    stops = []; app.stop = lambda: (stops.append(1), setattr(app, "stopping", True))
    loops["n"] = 0
    shutil.rmtree(home)
    calls = {"n": 0}
    def isdir2(p):
        calls["n"] += 1
        if calls["n"] > 20: app.stopping = True
        return calls["n"] == 1 or real_isdir(p)   # present at start, then gone
    monkeypatch.setattr(web.os.path, "isdir", isdir2)
    app.watchdog()
    assert stops == [1]


def test_saved_chats_list_open_delete(tmp, monkeypatch):
    """Each conversation is saved encrypted (kind "chat"), listed newest first, can be reopened
    (restoring the model's history) and deleted; chats never show up as memories."""
    import keystone.web as web
    from keystone.llm import MockLLM
    monkeypatch.setattr(web, "HOME", tmp)
    mock = MockLLM([{"content": "", "tool_calls": []}] * 2 +
                   [{"content": "Hi Sam", "tool_calls": []}, {"content": "Sure", "tool_calls": []},
                    {"content": "Second chat", "tool_calls": []}])
    monkeypatch.setattr(web, "make_backend", lambda cfg: mock)
    app = web.App({"models": {"fast": "mock", "smart": "mock", "vision": "mock"},
                   "files_root": os.path.join(tmp, "files")})
    app.unlock("1234", None)
    app._warmup()

    def ask(text):
        app.busy.acquire()
        q = app.start_chat(text, False)
        while q.get() is not None:
            pass

    ask("hello there"); ask("and again")
    first = app.chat_id
    app.agent.history.clear(); app.chat_id, app.chat_msgs = None, []   # = New chat
    ask("another topic")
    chats = app.list_chats()
    assert [c["title"] for c in chats] == ["another topic", "hello there"]
    assert app.vault.items() == []                      # not mixed into memories
    msgs = app.open_chat(first)
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert app.agent.history[0] == {"role": "user", "content": "hello there"}
    mem = app.vault.add("Name is Sam")
    assert app.delete_chat(mem) is False                # can't delete memories this way
    assert app.delete_chat(first) is True and app.chat_id is None
    assert [c["title"] for c in app.list_chats()] == ["another topic"]
    app.lock()
    assert app.chat_id is None and app.chat_msgs == []


def test_five_wrong_pins_lock_out(tmp, monkeypatch):
    """Sam: after 5 wrong PINs Enclave stops accepting PINs for a while, even after a
    restart; the right PIN before that resets the count."""
    import keystone.web as web
    monkeypatch.setattr(web, "HOME", tmp)
    cfg = {"models": {"fast": "mock", "smart": "mock", "vision": "mock"}}
    app = web.App(cfg)
    app.vault_path = os.path.join(tmp, "vault.db")
    Vault(app.vault_path, "1234").close()
    for left in (4, 3):
        with pytest.raises(WrongPin):
            app.unlock("0000", None)
        assert app.pin_failed() == left
    app.pin_ok()                                   # right PIN resets the count
    for left in (4, 3, 2, 1):
        assert app.pin_failed() == left
    assert app.pin_failed() == 0                   # 5th wrong one -> locked out
    assert app.pin_lockout_left() > 14 * 60
    assert web.App(cfg).pin_lockout_left() > 0     # a restart doesn't reset it
    monkeypatch.setattr(web.time, "time", lambda: 10**12)
    assert app.pin_lockout_left() == 0             # ...but it ends


def test_models_catalog_default_is_4b_and_all_fit_on_256gb(tmp, monkeypatch):
    import json
    from keystone import models_catalog as mc
    c = mc.catalog(mc.DEFAULT_MODEL)
    assert c["models"][0]["id"] == mc.DEFAULT_MODEL and c["models"][0]["in_use"]
    assert sum(m["in_use"] for m in c["models"]) == 1
    assert len(c["models"]) >= 15 and len({m["id"] for m in c["models"]}) == len(c["models"])
    assert c["storage"]["all_models_gb"] <= mc.KEY_USABLE_GB          # everything fits on the key
    assert all(m["group"] in mc.GROUPS for m in c["models"])
    monkeypatch.setattr(mc, "total_ram_gb", lambda: 15.6)
    fit = {m["family"]: m["fit"] for m in mc.catalog(mc.DEFAULT_MODEL)["models"]}
    assert fit["Qwen3 4B"] == "ok" and fit["gpt-oss 20B"] == "tight" and fit["gpt-oss 120B"] == "no"
    cfg = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json")))
    assert cfg["models"]["fast"] == mc.DEFAULT_MODEL       # the 4B stays the default

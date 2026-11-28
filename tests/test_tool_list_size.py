"""Task 26: the agent-mode tool list stays small and byte-identical between calls.

The model reads the whole tool list before every agent-mode answer (~21 s to first words on
the laptop), and Ollama can only reuse its prompt cache when the system prompt + tool list are
exactly the same bytes as last time. These tests keep both true."""
import json
import os

from keystone.llm import MockLLM

# Size of the full tool list as JSON (compact, the way Ollama puts it into the prompt).
# Before task 26: 4251 bytes. After 26: ~3300. After 26b (no `remember`, `where_am_i` folded into
# `activity_today`): at least 30% under 4251. Raise this only on purpose, with a reason in the PR.
ORIGINAL_BYTES = 4251
BUDGET_BYTES = int(ORIGINAL_BYTES * 0.70)   # 2975


def _app(tmp, monkeypatch, script=()):
    import keystone.web as web
    llm = MockLLM(list(script))
    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(web, "make_backend", lambda cfg: llm)
    app = web.App({"models": {"fast": "mock", "smart": "mock", "vision": "mock"},
                   "files_root": os.path.join(tmp, "files")})
    app.unlock("1234", None)
    return app, llm


def _bytes(schemas) -> bytes:
    return json.dumps(schemas, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def test_tool_list_size(tmp, monkeypatch):
    app, _ = _app(tmp, monkeypatch)
    try:
        size = len(_bytes(app.agent._schemas()))
        print(f"\ntool list: {size} bytes ({len(app.agent.tools)} tools)")
        assert size <= BUDGET_BYTES, f"tool list grew to {size} bytes (budget {BUDGET_BYTES})"
    finally:
        app.lock()


def test_tool_list_keeps_every_tool_and_its_parameters(tmp, monkeypatch):
    app, _ = _app(tmp, monkeypatch)
    try:
        names = [s["function"]["name"] for s in app.agent._schemas()]
        assert names == ["list_files", "read_file", "search_files", "write_file", "list_events",
                         "add_event", "move_event", "change_event", "delete_event", "health_days",
                         "activity_today", "set_activity", "name_this_place"]
        by_name = {s["function"]["name"]: s["function"] for s in app.agent._schemas()}
        assert by_name["add_event"]["parameters"]["required"] == ["title", "start"]
        assert set(by_name["change_event"]["parameters"]["properties"]) == {
            "title_or_id", "new_title", "duration_minutes"}
        # an empty "required" list is left out: it means the same and costs bytes
        assert "required" not in by_name["list_files"]["parameters"]
        for f in by_name.values():
            assert f["description"].strip(), f["name"]
    finally:
        app.lock()


def test_tool_list_is_byte_identical_between_calls(tmp, monkeypatch):
    replies = [{"content": "Nothing planned.", "tool_calls": []},
               {"content": "Still nothing.", "tool_calls": []}]
    app, llm = _app(tmp, monkeypatch, replies)
    try:
        assert _bytes(app.agent._schemas()) == _bytes(app.agent._schemas())
        app.agent.ask("what is in my calendar tomorrow?")
        app.agent.ask("and on friday, any meetings in my calendar?")
        sent = [c for c in llm.calls if c["tools"]]
        assert len(sent) >= 2
        assert len({_bytes(c["tools"]) for c in sent}) == 1
        # the system prompt is the same bytes too (prefix caching needs both)
        assert len({c["messages"][0]["content"] for c in sent}) == 1
    finally:
        app.lock()


def test_no_remember_tool_and_wifi_in_activity_today(tmp, monkeypatch):
    """Task 26b: `remember` is gone (automatic memory covers it) and `activity_today`
    also says which Wi-Fi the laptop is on and its saved name (was `where_am_i`)."""
    app, _ = _app(tmp, monkeypatch)
    try:
        assert "remember" not in app.agent.tools and "where_am_i" not in app.agent.tools
        assert "remember" not in app.agent._schemas().__repr__()

        class Probe:
            supported = True
            def wifi_name(self): return "eduroam"
            def wifi_blocked(self): return False
            def idle_seconds(self): return 30
            def last_wake(self): return None
            def battery(self): return None

        app.probe = Probe()
        monkeypatch.setattr(app, "_probe", lambda: app.probe)
        out = app.agent.tools["activity_today"].fn()
        assert "eduroam" in out and "Now:" in out
    finally:
        app.lock()


def test_a_stale_remember_call_is_refused_not_run(tmp, monkeypatch):
    """A model that still calls `remember` gets 'Unknown tool'; nothing is saved by it."""
    app, _ = _app(tmp, monkeypatch)
    try:
        result = app.agent._run({"name": "remember", "arguments": {"fact": "Likes tea"}})
        assert result.startswith("Unknown tool")
        assert not any("tea" in m.text.lower() for m in app.vault.all("fact"))
    finally:
        app.lock()

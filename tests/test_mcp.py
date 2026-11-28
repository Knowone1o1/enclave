"""Task 23a: stdio MCP client, tested against a fake server (no network, no real model)."""
import json
import os
import sys

import pytest

from keystone import mcp
from keystone.mcp import McpClient, McpError

FAKE = os.path.join(os.path.dirname(__file__), "fixtures", "fake_mcp_server.py")
ROOT = os.path.dirname(os.path.dirname(__file__))


def client(mode="normal", timeout=5):
    return McpClient("fake", [sys.executable, FAKE, mode], timeout=timeout)


# ---------------- config
def test_off_by_default():
    with open(os.path.join(ROOT, "config.json")) as fh:
        cfg = json.load(fh)
    assert mcp.servers_from_config(cfg) == {}
    assert mcp.servers_from_config({}) == {}
    # servers listed but not switched on -> still nothing starts
    assert mcp.servers_from_config({"mcp": {"servers": {"a": {"command": ["x"]}}}}) == {}
    assert mcp.servers_from_config({"mcp": {"enabled": "yes", "servers": {"a": {"command": "x"}}}}) == {}


def test_config_servers_cleaned_up():
    cfg = {"mcp": {"enabled": True, "servers": {
        "good": {"command": ["python", "s.py"], "env": {"N": 1}},
        "string_cmd": {"command": "server"},
        "no_cmd": {},
        "bad_cmd": {"command": [1, 2]},
        "not_a_dict": "python s.py",
    }}}
    assert mcp.servers_from_config(cfg) == {
        "good": {"command": ["python", "s.py"], "env": {"N": "1"}, "keywords": [], "read_only": []},
        "string_cmd": {"command": ["server"], "env": {}, "keywords": [], "read_only": []},
    }


# ---------------- talking to a server
def test_initialize_list_and_call():
    with client() as c:
        assert c.running
        assert c.server_info == {"name": "fake", "version": "1"}
        assert "tools" in c.capabilities
        tools = c.list_tools()                         # follows nextCursor to page 2
        assert [t["name"] for t in tools] == ["echo", "fail"]
        res = c.call_tool("echo", {"text": "hallo Leiden"})
        assert res["isError"] is False
        assert mcp.text_of(res) == "hallo Leiden"
        bad = c.call_tool("fail")                      # tool-side failure is a result, not a crash
        assert bad["isError"] is True and mcp.text_of(bad) == "it broke"
        with pytest.raises(McpError, match="Unknown tool"):
            c.call_tool("nope")
    assert not c.running                               # closed on exit


def test_unicode_arguments_roundtrip():
    with client() as c:
        assert mcp.text_of(c.call_tool("echo", {"text": "café ☕ 10K"})) == "café ☕ 10K"


def test_chatty_server_junk_and_server_requests_are_handled():
    with client("chatty") as c:
        assert [t["name"] for t in c.list_tools()] == ["echo", "fail"]
        assert mcp.text_of(c.call_tool("echo", {"text": "ok"})) == "ok"


def test_silent_server_times_out_and_is_stopped():
    c = client("silent", timeout=0.5)
    with pytest.raises(McpError, match="no answer to initialize"):
        c.start()
    assert not c.running


def test_crashing_server():
    c = client("crash")
    with pytest.raises(McpError, match="server stopped"):
        c.start()
    assert not c.running


def test_missing_program():
    c = McpClient("ghost", [os.path.join(ROOT, "no-such-program-here")])
    with pytest.raises(McpError, match="could not start"):
        c.start()


def test_call_after_close_raises():
    c = client().start()
    c.close()
    c.close()                                          # twice is fine
    with pytest.raises(McpError, match="not running"):
        c.call_tool("echo", {"text": "x"})


def test_text_of_skips_non_text():
    assert mcp.text_of({"content": [{"type": "image", "data": "..."},
                                    {"type": "text", "text": "a"},
                                    {"type": "text", "text": "b"}]}) == "a\nb"
    assert mcp.text_of({}) == ""


def test_mcp_reaches_the_agent_only_through_the_23b_hub():
    # 23b wired MCP in: web.py and cli.py only build an McpHub (router + approval + guard)
    # from servers_from_config, which is {} unless config.json switches MCP on.
    for name in ("web.py", "cli.py"):
        with open(os.path.join(ROOT, "keystone", name), encoding="utf-8") as fh:
            src = fh.read()
        assert "McpHub(servers) if servers else None" in src, name
        assert "McpClient" not in src, name

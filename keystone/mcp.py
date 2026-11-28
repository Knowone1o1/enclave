"""MCP client, stdio only (backlog task 23a).

MCP ("Model Context Protocol") lets other programs offer tools to an AI. A *server* is a
small program; we start it, talk to it over its stdin/stdout with JSON-RPC 2.0 (one JSON
message per line) and ask it three things:

    initialize   -> "hello, which protocol version do you speak?"
    tools/list   -> "which tools do you have?"
    tools/call   -> "run this tool with these arguments"

This file is only the client. The router that picks a server per message, the approval
gate and the injection guard are in `mcp_tools.py` (task 23b).

Off by default. config.json:

    "mcp": {
      "enabled": false,
      "servers": {
        "notes": {"command": ["python", "my_server.py"], "env": {"FOO": "bar"}}
      }
    }

Privacy: the server's stderr goes nowhere (it could print personal data; we never log it),
and nothing here writes to disk. Messages stay in memory. Standard library only.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "enclave", "version": "0.1"}
TIMEOUT = 15                 # seconds to wait for one answer
MAX_LINE = 1_000_000         # bytes; a bigger message from a server is refused
MAX_PAGES = 20               # tools/list pages we follow before giving up


class McpError(Exception):
    """Something went wrong talking to an MCP server (it crashed, timed out or said no)."""


def servers_from_config(cfg: dict) -> dict[str, dict]:
    """The servers config.json lists, or {} when MCP is off (the default).
    Each value is {"command": [...], "env": {...}}; badly written entries are skipped."""
    mcp = (cfg or {}).get("mcp") or {}
    if mcp.get("enabled") is not True:
        return {}
    out = {}
    for name, spec in (mcp.get("servers") or {}).items():
        if not isinstance(spec, dict):
            continue
        cmd = spec.get("command")
        if isinstance(cmd, str):
            cmd = [cmd]
        if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
            continue
        env = spec.get("env") or {}
        if not isinstance(env, dict):
            env = {}
        out[str(name)] = {"command": list(cmd),
                          "env": {str(k): str(v) for k, v in env.items()},
                          # task 23b: words that route a message to this server, and the
                          # tools the user says only read (they may skip the Allow card)
                          "keywords": _words(spec.get("keywords")),
                          "read_only": _words(spec.get("read_only"))}
    return out


def _words(value) -> list[str]:
    return [w for w in value if isinstance(w, str) and w.strip()] if isinstance(value, list) else []


def text_of(result: dict) -> str:
    """Join the text parts of a tools/call result into one string (images etc. are skipped)."""
    parts = [c.get("text", "") for c in (result or {}).get("content") or []
             if isinstance(c, dict) and c.get("type") == "text"]
    return "\n".join(p for p in parts if p)


class McpClient:
    """One running MCP server. Use as `with McpClient(name, command) as c: c.list_tools()`."""

    def __init__(self, name: str, command: list[str], env: dict | None = None,
                 timeout: float = TIMEOUT):
        self.name = name
        self.command = list(command)
        self.env = dict(env or {})
        self.timeout = timeout
        self.proc: subprocess.Popen | None = None
        self.server_info: dict = {}
        self.capabilities: dict = {}
        self._next_id = 0
        self._inbox: queue.Queue = queue.Queue()
        self._write_lock = threading.Lock()
        self._call_lock = threading.Lock()      # one request at a time keeps this simple

    # ---------------- start / stop
    def start(self) -> "McpClient":
        """Start the server and say hello (initialize). Raises McpError if it won't talk."""
        try:
            self.proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env={**os.environ, **self.env})
        except OSError as e:
            raise McpError(f"{self.name}: could not start ({e.strerror or e})") from None
        threading.Thread(target=self._read_loop, daemon=True,
                         name=f"mcp-{self.name}").start()
        try:
            res = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            })
        except McpError:
            self.close()
            raise
        self.server_info = res.get("serverInfo") or {}
        self.capabilities = res.get("capabilities") or {}
        self.notify("notifications/initialized")
        return self

    def close(self) -> None:
        """Stop the server. Safe to call twice."""
        p, self.proc = self.proc, None
        if not p:
            return
        for pipe in (p.stdin, p.stdout):
            try:
                pipe and pipe.close()
            except OSError:
                pass
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    @property
    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    # ---------------- the three things we ask
    def list_tools(self) -> list[dict]:
        """All tools of this server: [{"name", "description", "inputSchema", ...}]."""
        tools, cursor = [], None
        for _ in range(MAX_PAGES):
            res = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools += [t for t in res.get("tools") or [] if isinstance(t, dict) and t.get("name")]
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        """Run one tool. Returns the raw result ({"content": [...], "isError": bool}).
        A tool that fails on its own side comes back with isError true, not as an exception."""
        return self.request("tools/call", {"name": name, "arguments": arguments or {}})

    # ---------------- JSON-RPC plumbing
    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(self, method: str, params: dict | None = None) -> dict:
        """Send one request and wait for its answer (other messages are handled on the way)."""
        with self._call_lock:
            self._next_id += 1
            rid = self._next_id
            msg = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                msg["params"] = params
            self._send(msg)
            while True:
                try:
                    got = self._inbox.get(timeout=self.timeout)
                except queue.Empty:
                    raise McpError(f"{self.name}: no answer to {method} "
                                   f"after {self.timeout:g} s") from None
                if got is None:
                    raise McpError(f"{self.name}: server stopped")
                if "method" in got:                       # the server is asking us something
                    self._answer_server(got)
                    continue
                if got.get("id") != rid:                  # late answer to an old request
                    continue
                if "error" in got:
                    err = got.get("error") or {}
                    raise McpError(f"{self.name}: {method} failed: "
                                   f"{str(err.get('message', 'error'))[:200]}")
                res = got.get("result")
                return res if isinstance(res, dict) else {}

    def _answer_server(self, msg: dict) -> None:
        """Requests from the server to us. We only answer ping; everything else
        (sampling, asking the user...) is refused. Notifications are ignored."""
        if "id" not in msg:
            return
        if msg.get("method") == "ping":
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        else:
            self._send({"jsonrpc": "2.0", "id": msg["id"],
                        "error": {"code": -32601, "message": "Method not supported"}})

    def _send(self, msg: dict) -> None:
        p = self.proc
        if not p or p.stdin is None:
            raise McpError(f"{self.name}: not running")
        data = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        with self._write_lock:
            try:
                p.stdin.write(data)
                p.stdin.flush()
            except (OSError, ValueError):
                raise McpError(f"{self.name}: server stopped") from None

    def _read_loop(self) -> None:
        """Background thread: one line = one message, put on the inbox. None = server gone."""
        p = self.proc
        try:
            while p and p.stdout:
                line = p.stdout.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    break                                 # too big: treat as broken
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue                              # not JSON (a stray print): skip
                if isinstance(msg, dict):
                    self._inbox.put(msg)
        except (OSError, ValueError):
            pass
        self._inbox.put(None)

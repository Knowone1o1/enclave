"""Model backends. Ollama for real use, a scripted mock for tests."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from . import netlog


def strip_thinking(text: str) -> str:
    """Drop any reasoning a model leaks into its answer (<think>…</think>)."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    if "</think>" in text:  # opening tag was in the prompt, only the close came back
        text = text.split("</think>")[-1]
    return text.strip()


OLLAMA_LIBRARY = "registry.ollama.ai"   # where `ollama pull` downloads models from


class Ollama:
    def __init__(self, host: str = "http://localhost:11434", think: bool = False,
                 keep_alive: str = "30m"):
        self.host = host.rstrip("/")
        self.think = think            # False = skip hidden reasoning (much faster)
        self.keep_alive = keep_alive  # keep the model loaded between messages
        self.stats: list[dict] = []   # per-call timing, read by the CLI

    def _post(self, path, payload, timeout=300):
        req = urllib.request.Request(
            self.host + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with netlog.urlopen(req, "Model (Ollama)", timeout=timeout) as r:
            return json.loads(r.read())

    def _stream(self, payload, on_token, timeout=300) -> dict:
        """POST with stream=true; hand each text piece to on_token as it arrives.
        Returns one response dict shaped like the non-streaming one."""
        req = urllib.request.Request(
            self.host + "/api/chat", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        content, calls, final = "", [], {}
        with netlog.urlopen(req, "Model (Ollama)", timeout=timeout) as r:
            for line in r:
                if not line.strip():
                    continue
                d = json.loads(line)
                m = d.get("message") or {}
                piece = m.get("content") or ""
                if piece:
                    content += piece
                    on_token(piece)
                calls += m.get("tool_calls") or []
                if d.get("done"):
                    final = d
        final["message"] = {"content": content, "tool_calls": calls}
        return final

    def chat(self, model: str, messages: list[dict], tools: list[dict] | None = None,
             max_tokens: int | None = None, on_token=None) -> dict:
        """Returns {"content": str, "tool_calls": [{"name":..., "arguments": {...}}]}.
        With on_token, the reply is streamed piece by piece as it is generated."""
        payload = {"model": model, "messages": messages, "stream": bool(on_token),
                   "think": self.think, "keep_alive": self.keep_alive}
        if tools:
            payload["tools"] = tools
        if max_tokens:
            payload["options"] = {"num_predict": max_tokens}
        send = (lambda p: self._stream(p, on_token)) if on_token else \
               (lambda p: self._post("/api/chat", p))
        try:
            resp = send(payload)
        except urllib.error.HTTPError as e:
            if e.code != 400:
                raise
            payload.pop("think")  # model without a thinking switch: retry plainly
            resp = send(payload)
        ns = 1e9
        self.stats.append({
            "kind": "chat",
            "load_s": resp.get("load_duration", 0) / ns,
            "prompt_tok": resp.get("prompt_eval_count", 0),
            "prompt_s": resp.get("prompt_eval_duration", 0) / ns,
            "gen_tok": resp.get("eval_count", 0),
            "gen_s": resp.get("eval_duration", 0) / ns,
        })
        msg = resp["message"]
        calls = [
            {"name": c["function"]["name"], "arguments": c["function"].get("arguments") or {}}
            for c in msg.get("tool_calls") or []
        ]
        return {"content": strip_thinking(msg.get("content", "")), "tool_calls": calls}

    def embed(self, model: str, text: str) -> list[float] | None:
        import time
        t0 = time.perf_counter()
        try:
            r = self._post("/api/embed", {"model": model, "input": text,
                                          "keep_alive": self.keep_alive}, timeout=60)
            return r["embeddings"][0]
        except Exception:
            return None  # vault falls back to keyword recall
        finally:
            self.stats.append({"kind": "embed", "total_s": time.perf_counter() - t0})

    def pull(self, name: str, on_progress=None, timeout=3600) -> None:
        """Download a model through the local Ollama engine (it fetches from the model
        library and stores it in OLLAMA_MODELS, i.e. on the key). on_progress(status,
        completed_bytes, total_bytes) is called as it goes. Raises RuntimeError on failure."""
        req = urllib.request.Request(
            self.host + "/api/pull", data=json.dumps({"name": name, "stream": True}).encode(),
            headers={"Content-Type": "application/json"})
        # Ollama itself fetches the model from its library: that is what leaves the laptop
        netlog.note(OLLAMA_LIBRARY, "Model download")
        with netlog.urlopen(req, "Model download (Ollama)", timeout=timeout) as r:
            for line in r:
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("error"):
                    raise RuntimeError(d["error"])
                if on_progress:
                    on_progress(d.get("status", ""), d.get("completed"), d.get("total"))

    def loaded(self) -> list[str]:
        """Models Ollama has in memory right now (/api/ps). Empty if it can't tell."""
        try:
            with netlog.urlopen(urllib.request.Request(self.host + "/api/ps"), "Model (Ollama)",
                                timeout=3) as r:
                return [m.get("name") or m.get("model") for m in json.loads(r.read()).get("models", [])]
        except Exception:
            return []

    def list_models(self) -> list[str]:
        try:
            with netlog.urlopen(self.host + "/api/tags", "Model list (Ollama)", timeout=5) as r:
                return [m["name"] for m in json.loads(r.read())["models"]]
        except Exception:
            return []


class CloudError(RuntimeError):
    """An OpenAI-compatible server sent a reply we couldn't read (broken JSON, missing
    fields). Kept apart from Enclave's own bugs so only real server trouble falls back."""


class OpenAICompat:
    """Any OpenAI-compatible local server: Foundry Local (Snapdragon NPU),
    LM Studio, llama.cpp server. Same interface as Ollama."""

    def __init__(self, base_url: str, api_key: str = "local", timeout: float = 300):
        self.base = base_url.rstrip("/")
        self.key = api_key
        self.timeout = timeout   # seconds the server may stay silent before we give up

    def _req(self, path, payload=None, timeout=None):
        timeout = timeout or self.timeout
        req = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode() if payload else None,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        with netlog.urlopen(req, "Model (OpenAI-compatible server)", timeout=timeout) as r:
            return json.loads(r.read())

    def _stream(self, payload, on_token, timeout=None) -> dict:
        """Server-sent events (OpenAI style): hand text pieces to on_token as they arrive,
        collect tool calls piece by piece. Returns the same shape as a normal reply."""
        req = urllib.request.Request(
            self.base + "/chat/completions", data=json.dumps(dict(payload, stream=True)).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        text, calls = [], {}
        with netlog.urlopen(req, "Model (OpenAI-compatible server)",
                            timeout=timeout or self.timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        text.append(piece)
                        on_token(piece)
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", len(calls)), {"name": "", "args": ""})
                        fn = tc.get("function") or {}
                        if fn.get("name") and not slot["name"]:
                            slot["name"] = fn["name"]
                        a = fn.get("arguments")
                        if a:
                            slot["args"] += a if isinstance(a, str) else json.dumps(a)
        return {"choices": [{"message": {"content": "".join(text), "tool_calls": [
            {"function": {"name": c["name"], "arguments": c["args"] or "{}"}}
            for _, c in sorted(calls.items()) if c["name"]]}}], "streamed": True}

    def chat(self, model, messages, tools=None, max_tokens=None, on_token=None):
        try:
            return self._chat(model, messages, tools, max_tokens, on_token)
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise CloudError(f"Unreadable reply from the server ({type(e).__name__})") from e

    def _chat(self, model, messages, tools, max_tokens, on_token):
        # OpenAI wants tool-call arguments as JSON strings and tool results with an id
        fixed, last_ids = [], []
        for m in messages:
            m = dict(m)
            if m.get("tool_calls"):
                last_ids = [f"call_{len(fixed)}_{i}" for i in range(len(m["tool_calls"]))]
                m["tool_calls"] = [{"id": cid, "type": "function", "function": {
                    "name": c["function"]["name"],
                    "arguments": json.dumps(c["function"]["arguments"])}}
                    for cid, c in zip(last_ids, m["tool_calls"])]
            elif m["role"] == "tool":
                m["tool_call_id"] = last_ids.pop(0) if last_ids else "call_0"
            fixed.append(m)
        payload = {"model": model, "messages": fixed}
        if tools:
            payload["tools"] = tools
        if max_tokens:
            payload["max_tokens"] = max_tokens
        resp = self._stream(payload, on_token) if on_token else \
            self._req("/chat/completions", payload)
        msg = resp["choices"][0]["message"]
        calls = []
        for c in msg.get("tool_calls") or []:
            args = c["function"].get("arguments") or "{}"
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except json.JSONDecodeError:
                args = {}
            calls.append({"name": c["function"]["name"], "arguments": args})
        text = strip_thinking(msg.get("content") or "")
        if on_token and text and not resp.get("streamed"):
            on_token(text)
        return {"content": text, "tool_calls": calls}

    def embed(self, model, text):
        try:
            return self._req("/embeddings", {"model": model, "input": text}, timeout=60)["data"][0]["embedding"]
        except Exception:
            return None

    def list_models(self):
        try:
            return [m["id"].removeprefix("models/") for m in self._req("/models", timeout=5)["data"]]
        except Exception:
            return []


def make_backend(cfg: dict):
    if cfg.get("backend", "ollama") == "openai":
        return OpenAICompat(cfg["openai_base_url"], cfg.get("openai_api_key", "local"))
    return Ollama(cfg.get("ollama_host", "http://localhost:11434"),
                  think=cfg.get("think", False), keep_alive=cfg.get("keep_alive", "30m"))


class MockLLM:
    """Replays scripted replies; records what it was sent. Used in tests."""

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.calls: list[dict] = []

    def chat(self, model, messages, tools=None, max_tokens=None, on_token=None):
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        reply = self.script.pop(0) if self.script else {"content": "ok", "tool_calls": []}
        if on_token and reply["content"]:
            for word in reply["content"].split(" "):   # simulate streaming
                on_token(word + " ")
        return reply

    def embed(self, model, text):
        return None

    def list_models(self):
        return ["mock"]

"""Task 61: keystone.bench --openai-url against a fake OpenAI-style server (no real model,
no network). The server stands in for GenieX's `geniex serve`."""
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from keystone import bench

SEEN: list[dict] = []          # every request body the fake server received
PATHS: list[str] = []


def _right_call(prompt):
    """The fake 'model': answers each tool case correctly, except the note one.
    Arguments are a JSON string, as OpenAI-style servers send them."""
    for text, name, args in bench.TOOL_CASES:
        if text == prompt and name != "new_note":
            a = {k: (int(v) if v.isdigit() else v) for k, v in args.items()}
            return [{"type": "function", "function": {"name": name, "arguments": json.dumps(a)}}]
    return [{"type": "function", "function": {"name": "read_file",
                                              "arguments": '{"path": "x"}'}}]


class FakeOpenAI(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        PATHS.append(self.path)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(body)
        self.send_response(200)
        if body.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("Intervals ", "build speed."):
                chunk = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            last = {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 40}}
            self.wfile.write(f"data: {json.dumps(last)}\n\ndata: [DONE]\n\n".encode())
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            user = body["messages"][-1]["content"]
            msg = {"role": "assistant", "content": None, "tool_calls": _right_call(user)}
            self.wfile.write(json.dumps({"choices": [{"message": msg}]}).encode())


@pytest.fixture
def base():
    SEEN.clear()
    PATHS.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def test_streamed_prompt_timings_from_clock_and_usage(base):
    ticks = iter([0.0, 0.5, 2.5])          # start, first words, end
    r = bench.run_prompt_openai(base, "m", bench.SHORT_PROMPT, clock=lambda: next(ticks))
    assert r["first_s"] == 0.5 and r["total_s"] == 2.5
    assert r["prompt_tps"] == pytest.approx(200.0)   # 100 tokens before the first words
    assert r["gen_tps"] == pytest.approx(20.0)       # 40 tokens in the 2 s after
    assert PATHS[-1] == "/v1/chat/completions"
    assert SEEN[-1]["stream"] is True and SEEN[-1]["model"] == "m"


def test_tool_score_counts_right_answers(base):
    assert bench.tool_score_openai(base, "m") == 4   # the fake gets the note case wrong
    assert all(b["tools"] == bench.BENCH_TOOLS for b in SEEN) and len(SEEN) == 5


def test_main_prints_timings_and_score(base):
    lines = []
    assert bench.main(["--model", "m", "--openai-url", base + "/"], out=lines.append) == 0
    text = "\n".join(lines)
    assert "short prompt" in text and "long prompt" in text and "tok/s" in text
    assert "4/5 right" in text


@pytest.mark.parametrize("url", [
    "http://api.example.com/v1", "https://192.168.1.20:8080/v1", "http://10.0.0.5/v1",
    "ftp://127.0.0.1/v1", "127.0.0.1:8080/v1", "http://localhost.evil.com/v1"])
def test_non_local_url_refused_before_any_request(url, monkeypatch):
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: calls.append(a))
    lines = []
    assert bench.main(["--model", "m", "--openai-url", url], out=lines.append) == 2
    assert calls == []
    assert "Nothing was sent" in lines[-1] or "must look like" in lines[-1]
    with pytest.raises(ValueError):
        bench.run_prompt_openai(url, "m", "p")
    assert calls == []


def test_local_urls_accepted():
    for url in ("http://127.0.0.1:8080/v1/", "http://localhost:8080/v1", "http://[::1]:8080/v1"):
        assert not bench.check_local_url(url).endswith("/")


def test_openai_url_needs_model_and_no_ollama_flags():
    for argv in (["--openai-url", "http://127.0.0.1:1/v1"],
                 ["--openai-url", "http://127.0.0.1:1/v1", "--model", "m", "--compare"],
                 ["--openai-url", "http://127.0.0.1:1/v1", "--model", "m", "--think"]):
        with pytest.raises(SystemExit):
            bench.main(argv, out=lambda s: None)


def test_unreachable_server_says_so():
    lines = []
    assert bench.main(["--model", "m", "--openai-url", "http://127.0.0.1:9/v1"],
                      out=lines.append) == 1
    assert "Could not reach the server" in lines[-1]


def test_prompts_carry_no_personal_data(base):
    bench.main(["--model", "m", "--openai-url", base], out=lambda s: None)
    sent = json.dumps(SEEN).lower()
    for word in ("sam", "leiden", "vault", "10k"):
        assert word not in sent

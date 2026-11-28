"""Task 18: keystone.bench against a fake Ollama server (no real model, no network)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from keystone import bench

SEEN: list[dict] = []          # every request body the fake server received


def _right_call(prompt):
    """The fake 'model': answers each tool case correctly, except the note one."""
    for text, name, args in bench.TOOL_CASES:
        if text == prompt and name != "new_note":
            a = {k: (int(v) if v.isdigit() else v) for k, v in args.items()}
            return [{"function": {"name": name, "arguments": a}}]
    return [{"function": {"name": "read_file", "arguments": {"path": "x"}}}]


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(body)
        if body["model"] == "missing":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        stats = {"done": True, "load_duration": 5e8, "prompt_eval_count": 100,
                 "prompt_eval_duration": 5e8, "eval_count": 40, "eval_duration": 2e9}
        if body.get("stream"):
            for piece in ("Intervals ", "build speed."):
                self.wfile.write((json.dumps({"message": {"content": piece}}) + "\n").encode())
            self.wfile.write((json.dumps({"message": {"content": ""}, **stats}) + "\n").encode())
        else:
            user = body["messages"][-1]["content"]
            msg = {"content": "", "tool_calls": _right_call(user)}
            self.wfile.write(json.dumps({"message": msg, **stats}).encode())


@pytest.fixture
def host():
    SEEN.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_run_prompt_measures_speeds(host):
    r = bench.run_prompt(host, "m", bench.SHORT_PROMPT)
    assert r["prompt_tps"] == pytest.approx(200.0)   # 100 tokens in 0.5 s
    assert r["gen_tps"] == pytest.approx(20.0)       # 40 tokens in 2 s
    assert r["load_s"] == pytest.approx(0.5)
    assert 0 <= r["first_s"] <= r["total_s"]


def test_first_words_uses_clock():
    ticks = iter([0.0, 1.5, 9.0])

    class R:
        def __enter__(self):
            return [b'{"message":{"content":"hi"}}\n', b'{"done":true}\n']

        def __exit__(self, *a):
            return False

    orig = bench._post
    bench._post = lambda *a: R()
    try:
        r = bench.run_prompt("http://x", "m", "p", clock=lambda: next(ticks))
    finally:
        bench._post = orig
    assert r["first_s"] == 1.5 and r["total_s"] == 9.0


def test_options_and_think_are_sent(host):
    bench.run_prompt(host, "m", "p", think=True, options={"num_gpu": 20})
    assert SEEN[-1]["options"] == {"num_gpu": 20} and SEEN[-1]["think"] is True


def test_parse_options():
    assert bench.parse_options(["num_gpu=20", "use_mmap=false", "x=abc"]) == \
        {"num_gpu": 20, "use_mmap": False, "x": "abc"}
    with pytest.raises(ValueError):
        bench.parse_options(["num_gpu"])


def test_score_call():
    assert bench.score_call([{"function": {"name": "add_event", "arguments": json.dumps(
        {"title": "Dentist", "start": "2026-12-03 14:00", "duration_minutes": 30})}}],
        "add_event", {"title": "dentist", "start": "2026-12-03 14:00",
                      "duration_minutes": "30"})
    assert not bench.score_call([{"name": "add_event", "arguments": {"title": "x"}}],
                                "add_event", {"title": "dentist"})
    assert not bench.score_call([], "list_events", {})


def test_tool_score_counts_right_answers(host):
    assert bench.tool_score(host, "m") == 4          # the fake gets the note case wrong
    assert all(b["tools"] == bench.BENCH_TOOLS for b in SEEN)


def test_compare_prints_rows_and_skips_missing(host, monkeypatch):
    monkeypatch.setattr(bench, "COMPARE", [("a", "m", False), ("b", "missing", True)])
    lines = []
    rows = bench.compare(host, out=lines.append)
    assert [r["label"] for r in rows] == ["a"] and rows[0]["score"] == 4
    assert "4/5 right" in lines[0] and "skipped" in lines[1]


def test_main_model_prints_both_prompts(host):
    lines = []
    assert bench.main(["--model", "m", "--host", host], out=lines.append) == 0
    text = "\n".join(lines)
    assert "short prompt" in text and "long prompt" in text and "tok/s" in text


def test_main_unreachable_says_so():
    lines = []
    assert bench.main(["--model", "m", "--host", "http://127.0.0.1:9"], out=lines.append) == 1
    assert "Could not reach Ollama" in lines[-1]


def test_main_needs_model_or_compare():
    with pytest.raises(SystemExit):
        bench.main([], out=lambda s: None)


def test_prompts_carry_no_personal_data(host):
    bench.main(["--model", "m", "--compare", "--host", host], out=lambda s: None)
    sent = json.dumps(SEEN).lower()
    for word in ("sam", "leiden", "vault", "10k"):
        assert word not in sent

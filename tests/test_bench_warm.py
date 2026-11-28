"""Task 72: bench the warm turns (2nd/3rd turn, chat -> agent -> chat) against a fake Ollama.

No real model, no network: a local fake server answers /api/chat and reports Ollama-style
counters. In "cached" mode it says it only read the new messages; in "nocache" mode it says
it re-read the whole conversation every time (what Ollama issue #19767 describes)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from keystone import bench
from keystone.agent import AGENT_SYSTEM, CHAT_SYSTEM

SEEN: list[dict] = []
MODE = {"cache": "cached"}


def _tokens(msgs):            # rough fake tokenizer: one token per word
    return sum(len(m["content"].split()) for m in msgs)


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(body)
        msgs = body["messages"]
        whole = _tokens(msgs) + (300 if body.get("tools") else 0)
        cold = len(SEEN) == 1 or body.get("tools") and not any(b.get("tools") for b in SEEN[:-1])
        if MODE["cache"] == "cached" and not cold:
            read = _tokens(msgs[-2:])          # only the last answer + the new question
        else:
            read = whole
        if MODE["cache"] == "slowread" and not cold:
            read = 5                            # few tokens, but reading takes very long
        dur = 30e9 if MODE["cache"] == "slowread" and not cold else read * 1e7   # 100 tok/s
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        self.wfile.write((json.dumps({"message": {"content": "Pace yourself."}}) + "\n").encode())
        self.wfile.write((json.dumps({
            "message": {"content": ""}, "done": True, "prompt_eval_count": read,
            "prompt_eval_duration": dur, "eval_count": 3, "eval_duration": 1e8}) + "\n").encode())


@pytest.fixture
def host():
    SEEN.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_uses_the_apps_prompts_and_one_growing_conversation(host):
    MODE["cache"] = "cached"
    steps = bench.warm_turns(host, "m")
    assert [s["label"] for s in steps] == ["turn 1", "turn 2", "turn 3", "agent", "chat again"]
    systems = [b["messages"][0]["content"] for b in SEEN]
    chat = CHAT_SYSTEM.format(today=bench.WARM_DATE)
    agent = AGENT_SYSTEM.format(today=bench.WARM_DATE)
    assert systems == [chat, chat, chat, agent, chat]
    # tools only in agent mode, and they are the app's own tool schemas
    assert [bool(b.get("tools")) for b in SEEN] == [False, False, False, True, False]
    names = {t["function"]["name"] for t in SEEN[3]["tools"]}
    assert {"read_file", "list_events", "move_event"} <= names
    assert "add_events" not in names                       # for_model=False stays out
    # earlier turns are sent unchanged, so a cache could be reused
    for a, b in zip(SEEN, SEEN[1:]):
        assert b["messages"][1:len(a["messages"])] == a["messages"][1:]
    assert all(b["options"]["num_predict"] == bench.WARM_MAX_WORDS for b in SEEN)


def test_fast_warm_turns_get_no_note(host):
    MODE["cache"] = "cached"
    steps = bench.warm_turns(host, "m")
    assert bench.cache_notes(steps) == []
    text = bench.warm_line("qwen3 4b instruct", steps)
    assert "cache miss?" not in text
    assert "turn 2" in text and "chat again" in text


def test_rereading_warm_turns_get_the_note(host):
    MODE["cache"] = "nocache"
    steps = bench.warm_turns(host, "m")
    assert bench.cache_notes(steps) == ["turn 2", "turn 3", "chat again"]
    assert "cache miss? turn 2, turn 3, chat again" in bench.warm_line("qwen3.5 4b", steps)


def test_reading_more_than_3x_turn_one_gets_the_note(host):
    MODE["cache"] = "slowread"
    steps = bench.warm_turns(host, "m")
    assert "turn 2" in bench.cache_notes(steps)


def test_cache_notes_rules():
    def s(label, tok, sec):
        return {"label": label, "prompt_tok": tok, "prompt_s": sec}
    ref = s("turn 1", 200, 2.0)
    assert bench.cache_notes([ref, s("turn 2", 40, 0.4)]) == []
    assert bench.cache_notes([ref, s("turn 2", 210, 2.1)]) == ["turn 2"]      # re-read all
    assert bench.cache_notes([ref, s("turn 2", 40, 6.5)]) == ["turn 2"]       # > 3x slower
    assert bench.cache_notes([ref, s("agent", 900, 9.0)]) == []               # cold by design
    assert bench.cache_notes([]) == []


def test_app_prompts_touch_no_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bench.app_prompts()
    assert list(tmp_path.iterdir()) == []


def test_compare_prints_the_warm_table(host, monkeypatch):
    MODE["cache"] = "nocache"
    monkeypatch.setattr(bench, "COMPARE", [("fake model", "m", False)])
    lines = []
    rows = bench.compare(host, out=lines.append)
    assert rows and len(rows[0]["warm"]) == 5
    text = "\n".join(lines)
    assert "Warm turns" in text and "cache miss?" in text


def test_main_warm_flag(host):
    MODE["cache"] = "cached"
    lines = []
    assert bench.main(["--model", "m", "--warm", "--host", host], out=lines.append) == 0
    assert any("turn 3" in l for l in lines)

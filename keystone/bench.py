"""Speed test for local models (task 18).

    python -m keystone.bench --model gpt-oss:120b
    python -m keystone.bench --model qwen3:30b-a3b --option num_gpu=20
    python -m keystone.bench --compare
    python -m keystone.bench --model qwen3-4b --openai-url http://127.0.0.1:8080/v1

Talks only to the local Ollama engine (default http://localhost:11434), or with --openai-url
to a local OpenAI-compatible server such as GenieX (task 61; see docs/GENIEX.md). That URL
must be this computer (127.0.0.1 / localhost): anything else is refused before any request. The prompts are
fixed, made-up text: nothing from the vault, no personal data. Results are printed to the
terminal only; nothing is written to disk.

For each prompt it prints:
  - first words: seconds from sending until the first piece of the answer arrives
  - reading:     how fast the model read the prompt (prompt tokens per second)
  - writing:     how fast it wrote the answer (answer tokens per second)

--compare runs the laptop models side by side and also checks a fixed set of 5 tool-call
prompts: did the model pick the right tool with the right arguments?

It also times the *warm* turns (task 72): turns 2 and 3 of one conversation and a
chat -> agent -> chat switch, using the app's own system prompts and tool list. Some models
(Ollama issue #19767, "hybrid" ones like qwen3.5:4b) can't reuse the cached prompt: fast on
the first reply, slow on every later one. Such a turn gets a "cache miss?" note.
Only the warm turns:  python -m keystone.bench --model qwen3.5:4b --warm
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request

from . import netlog

DEFAULT_HOST = "http://localhost:11434"

SHORT_PROMPT = "In one sentence: why do runners do interval training?"

# ~1,500 words of neutral filler, so prompt-reading speed can be measured on a long input.
_PARAGRAPH = ("The village library opens at nine. On Mondays the shelves are sorted, on "
              "Tuesdays new books arrive, and on Wednesdays the reading club meets in the "
              "back room to talk about history, gardening and old maps of the river. ")
LONG_PROMPT = (_PARAGRAPH * 40) + "\nSummarise the text above in two sentences."

# Made-up tools, shaped like Enclave's own, for the tool-call check in --compare.
BENCH_TOOLS = [
    {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": {
            k: {"type": t} for k, t in props.items()}, "required": list(req)}}}
    for name, desc, props, req in [
        ("list_events", "List calendar events in the next days.",
         {"days_ahead": "integer"}, []),
        ("add_event", "Add a calendar event. start is 'YYYY-MM-DD HH:MM'.",
         {"title": "string", "start": "string", "duration_minutes": "integer"},
         ["title", "start"]),
        ("move_event", "Move an event to a new start time 'YYYY-MM-DD HH:MM'.",
         {"title_or_id": "string", "new_start": "string"}, ["title_or_id", "new_start"]),
        ("read_file", "Read a text file from the notes folder.",
         {"path": "string"}, ["path"]),
        ("new_note", "Create a new note in the notes folder.",
         {"path": "string", "content": "string"}, ["path", "content"]),
    ]
]

# (prompt, expected tool, expected args: each value must appear in the model's argument,
# compared case-insensitively). Dates are fixed so the score never depends on today.
TOOL_CASES = [
    ("What's on my calendar for the next 3 days?", "list_events", {"days_ahead": "3"}),
    ("Add 'Dentist' on 2026-12-03 at 14:00 for 30 minutes.", "add_event",
     {"title": "dentist", "start": "2026-12-03 14:00", "duration_minutes": "30"}),
    ("Move 'Team sync' to 2026-12-04 10:30.", "move_event",
     {"title_or_id": "team sync", "new_start": "2026-12-04 10:30"}),
    ("Open the file shopping.txt and tell me what's in it.", "read_file",
     {"path": "shopping.txt"}),
    ("Make a note called ideas.md that says: try the new bike route.", "new_note",
     {"path": "ideas.md", "content": "bike route"}),
]

SYSTEM = "You are a helpful assistant. Use a tool when one fits. Today is 2026-12-01."

# Laptop comparison (research 2026-11-22): (label, model, think)
COMPARE = [
    ("qwen3 4b instruct", "qwen3:4b-instruct-2507", False),
    ("qwen3.5 4b, thinking off", "qwen3.5:4b", False),
    ("qwen3.5 4b, thinking on", "qwen3.5:4b", True),
]


def _post(host: str, payload: dict, timeout: float):
    req = urllib.request.Request(host.rstrip("/") + "/api/chat",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    return netlog.urlopen(req, "Speed test (Ollama)", timeout=timeout)


def run_chat(host: str, model: str, messages: list[dict], tools: list[dict] | None = None,
             think: bool = False, options: dict | None = None, timeout: float = 600,
             clock=time.perf_counter) -> dict:
    """Stream one answer to `messages` and measure it. Speeds come from Ollama's own
    counters (eval_count / eval_duration), first-words time from our own clock. A tool
    call counts as first words too (agent mode often answers with one)."""
    payload = {"model": model, "stream": True, "think": think, "messages": messages}
    if tools:
        payload["tools"] = tools
    if options:
        payload["options"] = options
    t0 = clock()
    first = None
    final: dict = {}
    text = []
    with _post(host, payload, timeout) as r:
        for line in r:
            if not line.strip():
                continue
            d = json.loads(line)
            m = d.get("message") or {}
            if first is None and (m.get("content") or m.get("thinking") or m.get("tool_calls")):
                first = clock() - t0
            text.append(m.get("content") or "")
            if d.get("done"):
                final = d
    total = clock() - t0
    ns = 1e9
    p_tok, p_s = final.get("prompt_eval_count", 0), final.get("prompt_eval_duration", 0) / ns
    g_tok, g_s = final.get("eval_count", 0), final.get("eval_duration", 0) / ns
    return {
        "first_s": first if first is not None else total,
        "total_s": total,
        "load_s": final.get("load_duration", 0) / ns,
        "prompt_tok": p_tok, "prompt_s": p_s, "prompt_tps": p_tok / p_s if p_s else 0.0,
        "gen_tok": g_tok, "gen_tps": g_tok / g_s if g_s else 0.0,
        "text": "".join(text),
    }


def run_prompt(host: str, model: str, prompt: str, think: bool = False,
               options: dict | None = None, timeout: float = 600, clock=time.perf_counter) -> dict:
    """One user message, no system prompt, no tools."""
    return run_chat(host, model, [{"role": "user", "content": prompt}], None, think, options,
                    timeout, clock)


def score_call(calls: list[dict], want_name: str, want_args: dict) -> bool:
    """Right tool, and every expected value appears in the matching argument."""
    for c in calls:
        fn = c.get("function") or c
        if fn.get("name") != want_name:
            continue
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                return False
        if all(v.lower() in str(args.get(k, "")).lower() for k, v in want_args.items()):
            return True
    return False


def tool_score(host: str, model: str, think: bool = False, timeout: float = 300) -> int:
    """How many of the 5 TOOL_CASES the model gets right (0-5)."""
    right = 0
    for prompt, name, args in TOOL_CASES:
        payload = {"model": model, "stream": False, "think": think, "tools": BENCH_TOOLS,
                   "messages": [{"role": "system", "content": SYSTEM},
                                {"role": "user", "content": prompt}]}
        try:
            with _post(host, payload, timeout) as r:
                msg = json.loads(r.read()).get("message") or {}
        except Exception:
            continue                       # an error counts as a wrong answer
        if score_call(msg.get("tool_calls") or [], name, args):
            right += 1
    return right


# --- OpenAI-compatible servers (task 61: GenieX on the NPU) -----------------------------

def check_local_url(url: str) -> str:
    """Return the URL without a trailing slash, or raise ValueError if it is not this
    computer. Checked before any request, so a typo can never send prompts elsewhere."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        parts = None
    if not parts or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"--openai-url must look like http://127.0.0.1:8080/v1, got {url!r}")
    if not netlog.is_local(parts.hostname):
        raise ValueError(f"--openai-url must be this computer (127.0.0.1 or localhost), "
                         f"not {parts.hostname!r}. Nothing was sent.")
    return url.rstrip("/")


def _post_openai(base: str, payload: dict, timeout: float):
    req = urllib.request.Request(check_local_url(base) + "/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    return netlog.urlopen(req, "Speed test (local OpenAI-compatible server)", timeout=timeout)


def run_prompt_openai(base: str, model: str, prompt: str, timeout: float = 600,
                      clock=time.perf_counter) -> dict:
    """Stream one answer from /chat/completions. These servers don't report their own
    timings, so: reading = prompt tokens / time to first words, writing = answer tokens /
    the time after the first words. Token counts come from the final `usage` chunk."""
    payload = {"model": model, "stream": True, "stream_options": {"include_usage": True},
               "messages": [{"role": "user", "content": prompt}]}
    t0 = clock()
    first = None
    pieces = 0
    usage: dict = {}
    with _post_openai(base, payload, timeout) as r:
        for raw in r:
            text = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
            if not text.startswith("data:"):
                continue
            data = text[5:].strip()
            if data == "[DONE]":
                break
            d = json.loads(data)
            usage = d.get("usage") or usage
            for ch in d.get("choices") or []:
                delta = ch.get("delta") or {}
                if delta.get("content") or delta.get("reasoning_content"):
                    pieces += 1
                    if first is None:
                        first = clock() - t0
    total = clock() - t0
    first = first if first is not None else total
    p_tok = usage.get("prompt_tokens", 0)
    g_tok = usage.get("completion_tokens", pieces)   # no usage: count streamed pieces
    gen_s = total - first
    return {
        "first_s": first, "total_s": total, "load_s": 0.0,
        "prompt_tok": p_tok, "prompt_tps": p_tok / first if first else 0.0,
        "gen_tok": g_tok, "gen_tps": g_tok / gen_s if gen_s else 0.0,
    }


def tool_score_openai(base: str, model: str, timeout: float = 300) -> int:
    """Same 5 TOOL_CASES as tool_score, sent to /chat/completions (0-5)."""
    right = 0
    for prompt, name, args in TOOL_CASES:
        payload = {"model": model, "stream": False, "tools": BENCH_TOOLS,
                   "messages": [{"role": "system", "content": SYSTEM},
                                {"role": "user", "content": prompt}]}
        try:
            with _post_openai(base, payload, timeout) as r:
                choices = json.loads(r.read()).get("choices") or [{}]
            msg = choices[0].get("message") or {}
        except Exception:
            continue                       # an error counts as a wrong answer
        if score_call(msg.get("tool_calls") or [], name, args):
            right += 1
    return right


def bench_openai(base, model, out=print) -> dict:
    out(f"\n{model} via {base}")
    res = {}
    for label, prompt in (("short prompt", SHORT_PROMPT), ("long prompt", LONG_PROMPT)):
        res[label] = run_prompt_openai(base, model, prompt)
        out("  " + line(label, res[label]))
    res["score"] = tool_score_openai(base, model)
    out(f"  {'tool calls':<26} {res['score']}/{len(TOOL_CASES)} right")
    return res


# --- warm turns (task 72) -------------------------------------------------------------

# A fixed, made-up conversation. Short questions and short answers (WARM_MAX_WORDS), so a
# model that reuses its cache reads far fewer new tokens on a warm turn than turn 1 did.
WARM_DATE = "2026-12-01"           # fixed, so the prompts are byte-identical on every run
WARM_STEPS = [                     # (label, mode, user message)
    ("turn 1", "chat", "Give me one tip for a long bike ride."),
    ("turn 2", "chat", "And one tip for the night before?"),
    ("turn 3", "chat", "What should I pack that morning?"),
    ("agent", "agent", "What's on my calendar tomorrow?"),
    ("chat again", "chat", "Thanks. One last tip for the finish?"),
]
WARM_MAX_WORDS = 48                # num_predict per step: keeps the history short
CACHE_MISS_FACTOR = 3


def app_prompts() -> tuple[str, str, list[dict]]:
    """The app's chat and agent system prompts and its file + calendar tool list (the bulk
    of what agent mode reads), built from the same code. Nothing is opened or written."""
    from .agent import AGENT_SYSTEM, CHAT_SYSTEM
    from .tools import CalendarTools, FileTools
    cal = CalendarTools.__new__(CalendarTools)    # skip __init__: it would create a calendar file
    tools = FileTools(".").tools() + cal.tools()
    schemas = [t.schema() for t in tools if t.for_model]
    return CHAT_SYSTEM.format(today=WARM_DATE), AGENT_SYSTEM.format(today=WARM_DATE), schemas


def cache_notes(steps: list[dict]) -> list[str]:
    """Labels of warm steps that look like the cached prompt was not reused: Ollama re-read
    at least as many tokens as turn 1 did (the whole conversation again), or reading took
    more than CACHE_MISS_FACTOR x turn 1's prompt-read time. Turn 1 is the cold reference;
    the first agent step reads a new prompt + tool list, so it is never flagged."""
    if not steps:
        return []
    ref = steps[0]
    out = []
    for s in steps[1:]:
        if s["label"] == "agent":
            continue
        reread = ref["prompt_tok"] and s["prompt_tok"] >= ref["prompt_tok"]
        slow = ref["prompt_s"] and s["prompt_s"] > CACHE_MISS_FACTOR * ref["prompt_s"]
        if reread or slow:
            out.append(s["label"])
    return out


def warm_turns(host, model, think=False, options=None, timeout: float = 600) -> list[dict]:
    """Play WARM_STEPS as one conversation, like the app does: chat mode sends the chat
    system prompt and no tools, agent mode the agent prompt + tool list; earlier turns stay
    unchanged so a cache can be reused. Returns one result per step (with its label)."""
    chat_sys, agent_sys, schemas = app_prompts()
    opts = {"num_predict": WARM_MAX_WORDS, **(options or {})}
    history: list[dict] = []
    steps = []
    for label, mode, text in WARM_STEPS:
        history.append({"role": "user", "content": text})
        system = agent_sys if mode == "agent" else chat_sys
        r = run_chat(host, model, [{"role": "system", "content": system}] + history,
                     schemas if mode == "agent" else None, think, opts, timeout)
        history.append({"role": "assistant", "content": r.pop("text").strip() or "OK."})
        steps.append({"label": label, **r})
    return steps


def warm_line(label: str, steps: list[dict]) -> str:
    times = " · ".join(f"{s['label']} {s['first_s']:5.2f} s" for s in steps)
    out = f"{label:<28} {times}"
    miss = cache_notes(steps)
    if miss:
        out += f"\n{'':<28} cache miss? {', '.join(miss)} (re-read the conversation; slow on every later reply)"
    return out


def parse_options(pairs: list[str]) -> dict:
    """['num_gpu=20', 'num_ctx=8192'] -> {'num_gpu': 20, 'num_ctx': 8192}."""
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise ValueError(f"--option needs KEY=VALUE, got {p!r}")
        k, v = p.split("=", 1)
        try:
            out[k.strip()] = json.loads(v)
        except json.JSONDecodeError:
            out[k.strip()] = v
        # numbers and true/false become real values; anything else stays text
    return out


def line(label: str, r: dict) -> str:
    return (f"{label:<28} first words {r['first_s']:6.2f} s · reading {r['prompt_tps']:7.1f} tok/s"
            f" · writing {r['gen_tps']:6.1f} tok/s · load {r['load_s']:5.1f} s")


def bench_model(host, model, think=False, options=None, out=print) -> dict:
    out(f"\n{model}" + (" (thinking on)" if think else "") +
        (f"  options {options}" if options else ""))
    res = {}
    for label, prompt in (("short prompt", SHORT_PROMPT), ("long prompt", LONG_PROMPT)):
        res[label] = run_prompt(host, model, prompt, think, options)
        out("  " + line(label, res[label]))
    return res


def compare(host, options=None, out=print) -> list[dict]:
    rows = []
    for label, model, think in COMPARE:
        try:
            r = run_prompt(host, model, SHORT_PROMPT, think, options)
            score = tool_score(host, model, think)
        except Exception as e:
            out(f"{label:<28} skipped ({e.__class__.__name__}: is `{model}` pulled?)")
            continue
        rows.append({"label": label, "model": model, "think": think, "score": score, **r})
        out(f"{label:<28} first words {r['first_s']:6.2f} s · writing {r['gen_tps']:6.1f} tok/s"
            f" · tool calls {score}/{len(TOOL_CASES)} right")
    if rows:
        out("\nWarm turns: time to first words, one conversation (chat 1-3, agent, chat again)")
    for row in rows:
        try:
            row["warm"] = warm_turns(host, row["model"], row["think"], options)
        except Exception as e:
            out(f"{row['label']:<28} warm turns skipped ({e.__class__.__name__})")
            continue
        out(warm_line(row["label"], row["warm"]))
    return rows


def main(argv=None, out=print) -> int:
    ap = argparse.ArgumentParser(prog="python -m keystone.bench", description=__doc__.split("\n")[0])
    ap.add_argument("--model", help="Ollama model name, e.g. gpt-oss:120b")
    ap.add_argument("--compare", action="store_true",
                    help="qwen3 4b instruct vs qwen3.5 4b (thinking off/on) + tool-call check")
    ap.add_argument("--think", action="store_true", help="turn the model's thinking on")
    ap.add_argument("--warm", action="store_true",
                    help="with --model: also time turns 2-3 and a chat -> agent -> chat switch")
    ap.add_argument("--option", action="append", default=[], metavar="KEY=VALUE",
                    help="Ollama option, e.g. num_gpu=20 (layers on the GPU, the rest on CPU "
                         "RAM: the expert-offload knob), num_ctx=8192, num_thread=8")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--openai-url", metavar="URL",
                    help="a local OpenAI-compatible server instead of Ollama, e.g. GenieX: "
                         "http://127.0.0.1:8080/v1 (only this computer is allowed)")
    a = ap.parse_args(argv)
    if a.openai_url:
        if not a.model or a.compare or a.think or a.option or a.warm:
            ap.error("--openai-url needs --model NAME and works without --compare, "
                     "--think, --warm and --option")
        try:
            base = check_local_url(a.openai_url)
        except ValueError as e:
            out(str(e))
            return 2
        try:
            bench_openai(base, a.model, out)
        except OSError as e:
            out(f"Could not reach the server at {base} ({e}). Is it running?")
            return 1
        return 0
    if not a.model and not a.compare:
        ap.error("give --model NAME or --compare")
    if not netlog.is_local(netlog.host_of(a.host)):
        out(f"Note: {a.host} is not this computer; the fixed test prompts go there.")
    try:
        options = parse_options(a.option)
    except ValueError as e:
        ap.error(str(e))
    try:
        if a.model:
            bench_model(a.host, a.model, a.think, options, out)
            if a.warm:
                out("\nWarm turns: time to first words, one conversation (chat 1-3, agent, chat again)")
                out(warm_line(a.model, warm_turns(a.host, a.model, a.think, options)))
        if a.compare:
            out("")
            compare(a.host, options, out)
    except OSError as e:
        out(f"Could not reach Ollama at {a.host} ({e}). Is it running?")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

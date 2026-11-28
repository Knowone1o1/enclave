"""Long "remember this" texts are saved instantly, and memories never bloat a message."""
import os

from keystone.agent import (Agent, CHUNK, MEMORY_BUDGET, chunk_text, save_request)
from keystone.llm import MockLLM
from keystone.vault import Vault

# made-up profile text (never real user data in tests)
PROFILE = "\n".join([
    "Overview",
    "Sam studies mechanical engineering in Utrecht and finishes in 2028. " * 3,
    "",
    "Work",
    "Sam did an internship at a bicycle factory, working on spare-parts planning and a "
    "dashboard for weekly delivery checks across four warehouses. " * 2,
    "",
    "Hobbies",
    "Sam restores old motorbikes, plays chess on Sundays and likes spicy food. " * 3,
])
MESSAGE = "put all of this in your memory please\n" + PROFILE


def _agent(tmp, script=(), embed=None):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    llm = MockLLM(list(script))
    if embed:
        llm.embed = embed
    return Agent(llm, v, {"fast": "mock"}, [], lambda t, a: True,
                 "embed" if embed else None), v


def test_chunks_are_short_and_keep_the_text():
    chunks = chunk_text(PROFILE)
    assert len(chunks) >= 3 and all(len(c) <= CHUNK for c in chunks)
    joined = " ".join(chunks)
    assert "bicycle factory" in joined and "spicy food" in joined
    assert chunks[0].startswith("Overview: ")                     # heading kept with its text


def test_save_request_detection():
    assert save_request(MESSAGE).startswith("Overview")
    assert save_request("remember this: " + "I like trains. " * 30).startswith("I like trains")
    assert save_request("remember I'm vegetarian") is None         # short: normal path
    assert save_request("Can you compare these two cars for me? " * 20) is None   # no cue


def test_long_save_is_instant_and_needs_no_model(tmp):
    a, v = _agent(tmp)
    out = a.ask(MESSAGE)
    assert a.llm.calls == []                                       # no model call at all
    assert out["mode"] == "memory" and out["saved_notes"] == len(v.all("note"))
    assert all(len(m.text) <= CHUNK for m in v.all("note"))
    # the next message isn't treated as a tools follow-up, and the paste isn't re-read
    assert a._used_tools is False
    assert len(a.history[-2]["content"]) < 200
    v.close()


def test_recall_stays_within_budget(tmp):
    a, v = _agent(tmp)
    a.ask(MESSAGE)
    v.add("Name is Sam.", "fact")
    mems = a._recall("where did I do my internship?")
    assert sum(len(m.text) for m in mems) <= MEMORY_BUDGET
    texts = " ".join(m.text for m in mems)
    assert "internship" in texts                                   # best match included
    assert "Name is Sam." in texts                                 # short facts fill the rest
    a.llm.script = [{"content": "ok", "tool_calls": []}]
    a.ask("where did I do my internship?")
    sent = a.llm.calls[-1]["messages"][-1]["content"]
    assert len(sent) < MEMORY_BUDGET + 400                         # message stays small
    v.close()


def test_small_memory_is_sent_whole(tmp):
    a, v = _agent(tmp)
    v.add("Name is Sam.", "fact")
    v.add("Is vegetarian.", "fact")
    assert [m.text for m in a._recall("hi")] == ["Name is Sam.", "Is vegetarian."]
    v.close()


def test_old_long_memories_are_split(tmp):
    a, v = _agent(tmp)
    big = v.add(PROFILE, "fact")
    v.add("Name is Sam.", "fact")
    assert a.split_long_memories() == 1
    assert all(m.id != big for m in v.items())
    assert all(len(m.text) <= CHUNK for m in v.items())
    assert "Name is Sam." in [m.text for m in v.items()]
    v.close()


def test_embeddings_are_added_later(tmp):
    a, v = _agent(tmp, embed=lambda model, text: [float(len(text)), 1.0])
    a.ask(MESSAGE)
    assert all(m.embedding is None for m in v.all("note"))         # saved instantly
    assert a.embed_pending() == len(v.all("note"))
    assert all(m.embedding for m in v.all("note"))
    first = [m.text for m in v.all("note")][0]
    assert first in MESSAGE and not first.startswith("Overview")      # a sentence, word for word
    v.close()

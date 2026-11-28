"""Memories that hold a paragraph are rewritten as one fact per sentence by the laptop's
model, in the background, without losing any name or number (Sam, 2026-11-23)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone.agent import Agent, TidyPaused, key_terms, needs_tidy, sentences
from keystone.llm import MockLLM
from keystone.vault import Vault

PARA = ("Sam has interned at Brightmill in Haarlem, working on OTIF across eight factories "
        "using Power BI. He speaks English and Spanish fluently and uses Dutch often.")
GOOD = ("- Sam interned at Brightmill in Haarlem.\n"
        "- Sam worked on OTIF across eight factories using Power BI.\n"
        "- Sam speaks English and Spanish fluently.\n"
        "- Sam uses Dutch often.")


def _agent(tmp, script):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    return Agent(MockLLM(script), v, {"fast": "m"}, [], lambda *a: True), v


def test_sentence_helpers():
    assert needs_tidy(PARA) and not needs_tidy("Name is Sam.")
    assert len(sentences(PARA)) == 2
    t = key_terms(PARA)
    assert {"Brightmill", "Haarlem", "OTIF", "Power", "BI", "Dutch", "eight"} <= t
    assert "He" not in t


def test_paragraph_becomes_single_fact_sentences(tmp):
    agent, v = _agent(tmp, [])
    mid = v.add(PARA, "note", None)
    llm = MockLLM([{"content": GOOD, "tool_calls": []}])
    assert agent.tidy_one(llm, "m", next(m for m in v.items() if m.id == mid)) == 4
    texts = [m.text for m in v.items()]
    assert PARA not in texts
    assert "Sam speaks English and Spanish fluently." in texts and len(texts) == 4
    assert "Do not add" in llm.calls[0]["messages"][0]["content"]


def test_rewrite_that_loses_a_detail_keeps_the_original_sentences(tmp):
    agent, v = _agent(tmp, [])
    v.add("Name is Sam.", "fact", None)
    v.add(PARA, "note", None)
    lossy = "- Sam interned at Brightmill.\n- Sam speaks English and Spanish."
    m = next(x for x in v.items() if x.text == PARA)
    assert agent.tidy_one(MockLLM([{"content": lossy, "tool_calls": []}]), "m", m) == 2
    texts = [x.text for x in v.items()]
    assert PARA not in texts and "Sam interned at Brightmill." not in texts
    assert texts[1] == sentences(PARA)[0]                    # word for word, nothing dropped
    assert texts[2] == sentences(PARA)[1]


def test_second_person_paste_is_split_at_once_and_uses_the_name(tmp):
    agent, v = _agent(tmp, [])
    v.add("Name is Sam.", "fact", None)
    msg = ("Put all of this in your memory\nOverview\nYou are studying in Leiden. Your "
           "internship was at Brightmill in Haarlem. You speak English and Spanish.\n\n"
           "Education and Career\nTU Delft's IDE programme is a leading option; you also asked about "
           "Eindhoven. You prefer short messages.")
    agent.save_long(msg.split("\n", 1)[1])          # the part after the instruction line
    texts = [x.text for x in v.items()][1:]
    assert texts[:2] == ["Sam is studying in Leiden.",
                         "Sam's internship was at Brightmill in Haarlem."]
    assert "TU Delft's IDE programme is a leading option; you also asked about Eindhoven." in texts
    assert not any(t.startswith(("Overview", "Education")) for t in texts)
    assert len(texts) == 5 and sum(needs_tidy(t) for t in texts) == 2   # "You speak/prefer"
    # the model then turns a "You ..." sentence into a fact about Sam
    m = next(x for x in v.items() if x.text.startswith("You speak"))
    out = MockLLM([{"content": "- Sam speaks English and Spanish.", "tool_calls": []}])
    assert agent.tidy_one(out, "m", m) == 1
    assert "Sam speaks English and Spanish." in [x.text for x in v.items()]
    assert "Sam" in out.calls[0]["messages"][0]["content"]


def test_forgotten_while_rewriting_never_comes_back(tmp):
    agent, v = _agent(tmp, [])
    v.add(PARA, "note", None)
    m = v.items()[0]

    class ForgetDuring(MockLLM):
        def chat(self, *a, **k):
            v.delete(m.id)                                      # user taps Forget meanwhile
            return super().chat(*a, **k)
    assert agent.tidy_one(ForgetDuring([{"content": GOOD, "tool_calls": []}]), "m", m) is None
    assert v.items() == []


def test_pause_stops_the_rewrite(tmp):
    agent, v = _agent(tmp, [])
    v.add(PARA, "note", None)

    def tick(_):
        raise TidyPaused()
    try:
        agent.tidy_one(MockLLM([{"content": GOOD, "tool_calls": []}]), "m", v.items()[0],
                       on_token=tick)
        assert False, "should pause"
    except TidyPaused:
        pass
    assert [x.text for x in v.items()] == [PARA]


def test_app_tidies_in_background_with_the_laptop_model(tmp, monkeypatch):
    import keystone.web as web
    monkeypatch.setattr(web, "HOME", tmp)
    app = web.App({"models": {"fast": "qwen-4b", "smart": "qwen-4b"}, "files_root": tmp})
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    v.add(PARA, "note", None)
    v.add("Name is Sam.", "fact", None)
    laptop = MockLLM([{"content": GOOD, "tool_calls": []}])
    app.vault, app.key_llm, app.key_models = v, laptop, {"fast": "qwen-4b"}
    app.llm = MockLLM([])                                       # e.g. the cloud engine: never used
    app.agent = Agent(app.llm, v, app.cfg["models"], [], lambda *a: True)
    app.embed_notes = lambda: None
    app.tidy_notes()
    for _ in range(100):
        if not app.tidy_running:
            break
        time.sleep(0.05)
    texts = sorted(m.text for m in v.items())
    assert "Name is Sam." in texts and PARA not in texts and len(texts) == 5
    assert laptop.calls and laptop.calls[0]["model"] == "qwen-4b" and not app.llm.calls
    v.close()

"""Task 73: a "Why this idea?" line on each card, built in plain Python from the same numbers
the idea used, never by the model. Even when the model words the card with a wrong number
("6 h" for a 5.2 h night), the grey line under it keeps the real hours and times."""
import datetime as dt
import os

import keystone.web as web
from keystone import proactive
from keystone.llm import MockLLM

from test_demo_story import NOW, TOMORROW, _start_demo, story  # noqa: F401  (story = fixture)
from test_phone_link import call

UI = os.path.join(os.path.dirname(web.__file__), "ui", "index.html")


class WrongNumberLLM(MockLLM):
    """Words every idea with the wrong sleep hours. It keeps one real number ("10:00"),
    so `proactive.word` accepts the line and the card text really is wrong."""

    def chat(self, model, messages, tools=None, max_tokens=None, on_token=None):
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        if not tools and messages and messages[0].get("content") == proactive.WORDING_SYSTEM:
            return {"content": "You slept 6 h. Move it to 10:00?", "tool_calls": []}
        return {"content": "", "tool_calls": []}


def _wrong_demo(app, monkeypatch):
    monkeypatch.setattr(web, "make_backend", lambda cfg: WrongNumberLLM([]))
    _start_demo(app)
    return {s["kind"]: s for s in app.shown_ideas()}


def test_why_keeps_the_real_numbers_when_the_wording_is_wrong(story, monkeypatch):
    ideas = _wrong_demo(story, monkeypatch)
    rec, move = ideas["recovery"], ideas["short_sleep_tomorrow"]
    # the model's wording really is wrong on both cards...
    assert "6 h" in rec["text"] and "5.2" not in rec["text"]
    assert "6 h" in move["text"] and "5.2" not in move["text"]
    # ...but the why line has the exact hours, Body Battery and times
    assert rec["why"] == ("5.2 h sleep last night (demo data) · Body Battery 38 · "
                          "Intervals 6x800m tomorrow 07:00")
    assert move["why"] == ("5.2 h sleep last night (under 6 h) · 'Project meeting' tomorrow 09:00 "
                           "(before 10:00) · 10:00 is free")
    # the tool call is unchanged by the wording
    assert move["tool"]["arguments"]["new_start"] == f"{TOMORROW}T10:00"


def test_clash_why_names_both_events():
    day = NOW.date()
    at = lambda h, m=0: dt.datetime.combine(day, dt.time(h, m))  # noqa: E731
    events = [{"uid": "a", "title": "Lab", "start": at(14), "end": at(15)},
              {"uid": "b", "title": "Call", "start": at(14, 30), "end": at(15, 30)}]
    [clash] = [i for i in proactive.find_issues(None, events, NOW) if i["kind"] == "clash"]
    assert clash["why"] == "'Lab' 14:00–15:00 · 'Call' 14:30–15:30"


def test_why_is_on_the_phone_too(story, monkeypatch, tmp):
    app = story
    _wrong_demo(app, monkeypatch)
    app.phone.ensure_cert()
    app.phone_link.workdir = os.path.join(tmp, "phone")
    os.makedirs(app.phone_link.workdir)
    port = app.phone_link.start("127.0.0.1", 0)
    token = app.phone.redeem(app.phone.offer(host="127.0.0.1", port=port)["code"])
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200
    by_kind = {s["kind"]: s for s in out["suggestions"]}
    assert by_kind["recovery"]["why"].startswith("5.2 h sleep last night")
    assert "09:00" in by_kind["short_sleep_tomorrow"]["why"]


def test_an_idea_without_why_still_works(story):
    app = story
    _start_demo(app)
    app.suggestions.append({"id": "plain1", "kind": "focus", "text": "Block an hour?",
                            "ask": "Block an hour?"})
    [plain] = [s for s in app.ideas_for_window() if s["id"] == "plain1"]
    assert "why" not in plain
    # the window only adds the grey line when there is one, and never as HTML
    html = open(UI, encoding="utf-8").read()
    assert 'const why = x.why ? document.createElement("div") : null;' in html
    assert "why.textContent = x.why" in html
    assert "if (why) li.append(why)" in html


def test_why_does_not_change_what_the_model_is_sent(story, monkeypatch):
    """Nothing about the why line reaches the model: the wording prompt is only the fact."""
    llm = WrongNumberLLM([])
    monkeypatch.setattr(web, "make_backend", lambda cfg: llm)
    _start_demo(story)
    sent = [str(c["messages"]) for c in llm.calls]
    assert sent and not any("sleep last night" in m for m in sent)

"""Backlog task 0: chat mode must never claim an action it didn't do.

Replays Sam's real conversation from 2026-11-21 on the mock backend:
  1. "add a test meeting tomorrow 9:00"   -> agent mode, approved, added
  2. "actually change that to 11"         -> must become a move_event approval
  3. "what time is my meeting tomorrow"   -> must read the calendar (list_events)
"""
import datetime as dt
import os

from keystone.agent import Agent, CLAIMS_ACTION, NOT_DONE
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

MODELS = {"fast": "f", "smart": "s", "vision": "v"}
TOMORROW = (dt.date.today() + dt.timedelta(days=1)).isoformat()


def _no_tools(text):
    return {"content": text, "tool_calls": []}


def _call(name, **args):
    return {"content": "", "tool_calls": [{"name": name, "arguments": args}]}


def _agent(tmp, script, asked):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    llm = MockLLM(script)
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, cal.tools(),
              approve=lambda tool, args: asked.append(tool) or True)
    return a, llm, cal


def test_replay_sams_conversation(tmp):
    asked = []
    a, llm, cal = _agent(tmp, [
        _call("add_event", title="Test meeting", start=f"{TOMORROW}T09:00"),
        _no_tools("Added your test meeting for tomorrow at 9:00."),
        _call("move_event", title_or_id="Test meeting", new_start=f"{TOMORROW}T11:00"),
        _no_tools("Moved it to 11:00."),
        _no_tools("Your test meeting is tomorrow at 11:00."),
    ], asked)

    assert a.ask("add a test meeting tomorrow 9:00")["mode"] == "agent"
    out = a.ask("actually change that to 11")
    assert out["mode"] == "agent"
    assert asked == ["add_event", "move_event"]           # the edit got an approval card
    assert "11:00" in cal.list_events(3)

    out = a.ask("what time is my meeting tomorrow")
    assert out["actions"][0]["tool"] == "list_events"     # answered from the calendar
    sent = llm.calls[-1]["messages"]
    assert sent[-1]["role"] == "tool" and "11:00" in sent[-1]["content"]


def test_follow_up_without_hint_words_stays_in_agent_mode(tmp):
    asked = []
    a, llm, _ = _agent(tmp, [
        _call("add_event", title="Gym", start=f"{TOMORROW}T09:00"),
        _no_tools("Added."),
        _call("move_event", title_or_id="Gym", new_start=f"{TOMORROW}T11:00"),
        _no_tools("Moved."),
        _no_tools("You're welcome!"),
        _no_tools("Hi!"),
    ], asked)
    a.ask("add gym tomorrow 9:00 to my calendar")
    assert a.ask("make it 11")["mode"] == "agent"          # no hint word, but a follow-up
    assert asked == ["add_event", "move_event"]
    assert a.ask("thanks")["mode"] == "agent"              # right after a tool turn
    assert a.ask("hi")["mode"] == "chat"                   # previous turn used no tool
    a.history.clear()
    a._used_tools = True
    assert not a.needs_agent("hello")                      # new chat starts fresh


def test_edit_verbs_go_to_agent_mode(tmp):
    a, _, _ = _agent(tmp, [], [])
    for text in ["change that to 11", "push it back an hour", "cancel it", "postpone the call",
                 "make it later", "rename it to Standup", "reschedule please", "delete that"]:
        assert a.needs_agent(text), text


def test_fake_chat_claim_is_caught_and_redone_with_tools(tmp):
    asked, resets, shown = [], [], []
    a, llm, cal = _agent(tmp, [], asked)
    start = dt.datetime.fromisoformat(f"{TOMORROW}T09:00")
    cal.add_event("Test meeting", start.isoformat())
    llm.script = [
        _no_tools("I've updated the meeting to 11:00 AM."),   # chat mode, no tool: a lie
        _call("move_event", title_or_id="Test meeting", new_start=f"{TOMORROW}T11:00"),
        _no_tools("Moved it to 11:00."),
    ]
    out = a.ask("make it 11 instead", on_token=shown.append, on_reset=lambda: resets.append(1))
    assert out["mode"] == "agent" and out["reply"] == "Moved it to 11:00."
    assert asked == ["move_event"]
    assert resets == [1]                                   # the streamed lie was wiped
    assert llm.calls[0]["tools"] is None and llm.calls[1]["tools"]
    assert "I've updated" not in str(a.history)            # never kept as an answer
    assert any('"fake_action"' in m.text for m in a.vault.all("log"))


def test_agent_mode_claim_without_tool_is_replaced(tmp):
    asked = []
    a, _, _ = _agent(tmp, [_no_tools("Done! The meeting has been moved to 11.")], asked)
    out = a.ask("move my meeting to 11")
    assert out["reply"] == NOT_DONE and asked == []


def test_honest_chat_replies_pass():
    for text in ["Hello! How can I help?", "I've been thinking about that too.",
                 "You could move it to the afternoon.", "Want me to add it?"]:
        assert not CLAIMS_ACTION.search(text), text
    for text in ["I've updated the meeting to 11:00 AM.", "I have now moved it.",
                 "Your meeting has been updated.", "I’ve added it", "I scheduled it for you."]:
        assert CLAIMS_ACTION.search(text), text

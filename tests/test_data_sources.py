"""Every piece of data the model reads says where it came from (Sam 2026-11-24).

The bug: Enclave read his run from the phone's health data, and on the next question it
had forgotten that it did and denied having any device data. Now:
  * every read tool's result starts with "[Source: ...]";
  * health days record their source(s) and when they were saved, and describe_days says it;
  * a reply that used tools stays in the history with "[Sources used: ...]", so a later
    "where did you get that?" can still answer;
  * both system prompts list what Enclave can see (fixed text, so prefix caching still works).
"""
import json
import os

from keystone import agent as agent_mod
from keystone import health
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools, FileTools, Tool
from keystone.vault import Vault

MODELS = {"fast": "f", "smart": "s", "vision": "v"}


def _health_tool(v):
    return Tool("health_days", "Daily health data.", {"days": {"type": "integer"}}, [],
                lambda days=7, date=None: health.describe_days(v, days, date))


def test_phone_days_are_labelled_with_the_phone_as_source(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        days = health.parse_enclave_json({"date": "2026-11-24", "workout_type": "running",
                                          "workout_km": 6.2, "workout_min": 52, "workout_hr": 141})
        health.store_days(v, days)
        text = health.describe_days(v, 7)
        first = text.splitlines()[0]
        assert first.startswith("[Source: phone app (Health Connect")
        assert "sent 20" in first
        assert "6.2 km running, 52 min, avg HR 141" in text
        # the plain summaries (used by the proactive check and older code) stay as they were
        assert health.summaries(v)["2026-11-24"].get("sources") is None
        assert health.summaries(v, meta=True)["2026-11-24"]["sources"] == [health.SRC_PHONE]
    finally:
        v.close()


def test_inbox_files_record_their_own_source_and_mixed_days_are_tagged(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    with open(os.path.join(inbox, "UDSFile_2026-11-01_2026-11-02.json"), "w") as fh:
        json.dump([{"calendarDate": "2026-11-01", "restingHeartRate": 47, "totalSteps": 8000}], fh)
    with open(os.path.join(inbox, "extra.csv"), "w") as fh:
        fh.write("date,metric,value\n2026-11-02,sleep_hours,6.5\n")
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        health.import_inbox(inbox, v)
        meta = health.summaries(v, meta=True)
        assert meta["2026-11-01"]["sources"] == [health.SRC_GARMIN]
        assert meta["2026-11-02"]["sources"] == [health.SRC_CSV]
        text = health.describe_days(v, 7)
        assert text.splitlines()[0] == "[Source: per day, in brackets]"
        assert f"[{health.SRC_GARMIN}]" in text and f"[{health.SRC_CSV}]" in text
        # the same day sent again from the phone: both sources are kept
        health.store_days(v, {"2026-11-01": {"steps": 9000}})
        assert health.summaries(v, meta=True)["2026-11-01"]["sources"] == sorted(
            [health.SRC_GARMIN, health.SRC_PHONE])
    finally:
        v.close()


def test_days_saved_before_this_change_still_describe(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        v.add(json.dumps({"date": "2026-11-20", "steps": 100}), kind="health")
        text = health.describe_days(v, 7)
        assert text.splitlines()[0] == "[Source: imported before sources were recorded]"
    finally:
        v.close()


def test_read_tools_put_their_source_in_front_and_changes_do_not(tmp):
    open(os.path.join(tmp, "a.txt"), "w").write("hello")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    v = Vault(os.path.join(tmp, "v.db"), "1")
    a = Agent(MockLLM([]), v, MODELS, FileTools(tmp).tools() + cal.tools(),
              approve=lambda *_: True)
    assert a._run({"name": "read_file", "arguments": {"path": "a.txt"}}).startswith(
        "[Source: your Enclave files folder]\n")
    assert a._run({"name": "list_events", "arguments": {}}).startswith(
        "[Source: the calendar on your key]\n")
    added = a._run({"name": "add_event", "arguments": {"title": "x", "start": "2030-01-01T10:00"}})
    assert not added.startswith("[Source:")          # a change reports what it did, no label


def test_where_did_you_get_that_still_knows_after_the_tool_turn(tmp):
    """Sam's exact conversation: run question, then 'where did you get this?'."""
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    health.store_days(v, health.parse_enclave_json(
        {"date": "2026-11-24", "workout_type": "running", "workout_km": 5.5}))
    llm = MockLLM([
        {"content": "", "tool_calls": [{"name": "health_days", "arguments": {"days": 1}}]},
        {"content": "You ran 6.2 km today.", "tool_calls": []},
        {"content": "From your phone's health data.", "tool_calls": []},
    ])
    a = Agent(llm, v, MODELS, [_health_tool(v)], approve=lambda *_: True)
    try:
        a.ask("can you see my run from today?")
        # the model read the labelled result
        tool_msg = [m for m in llm.calls[1]["messages"] if m["role"] == "tool"][0]
        assert tool_msg["content"].startswith("[Source: phone app (Health Connect")
        # the reply is kept with where its data came from
        assert a.history[-1]["content"].endswith(f"[Sources used: {health.SRC_PHONE}, sent "
                                                 + health.summaries(v, meta=True)["2026-11-24"]["updated"] + "]")
        a.ask("where did you get this information?")
        sent = "\n".join(m["content"] for m in llm.calls[-1]["messages"] if m.get("content"))
        assert "[Sources used: phone app" in sent             # the follow-up can see it
        assert "never deny having it" in sent                   # and the rule
    finally:
        v.close()


def test_a_copied_sources_line_never_reaches_the_user(tmp):
    llm = MockLLM([{"content": "Sure.\n[Sources used: your phone]", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, [], approve=lambda *_: True)
    out = a.ask("hello there")
    assert out["reply"] == "Sure."


def test_system_prompts_list_the_sources_and_stay_fixed():
    for prompt in (agent_mod.CHAT_SYSTEM, agent_mod.AGENT_SYSTEM):
        assert agent_mod.SOURCES_LINE in prompt
        assert prompt.endswith("/no_think")
    # fixed text, only {today} varies: the cached prefix is reused every turn
    assert "{" not in agent_mod.SOURCES_LINE

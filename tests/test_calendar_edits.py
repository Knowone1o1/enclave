"""Calendar move/delete tools and their approval behaviour (no real model)."""
import datetime as dt
import os

import pytest

from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

MODELS = {"fast": "f", "smart": "s"}


def tomorrow(h, m=0):
    return (dt.datetime.now() + dt.timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)


def make_cal(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Standup", tomorrow(9).isoformat(), 30)
    cal.add_event("Dentist", tomorrow(14).isoformat())
    return cal


def tool(cal, name):
    return next(t for t in cal.tools() if t.name == name)


def test_move_keeps_length_and_other_events(tmp):
    cal = make_cal(tmp)
    msg = cal.move_event("standup", tomorrow(11).isoformat())
    assert "Moved 'Standup'" in msg and "was" in msg
    ev = {e["SUMMARY"]: e for e in cal._events()}
    assert ev["Standup"]["DTSTART"] == f"{tomorrow(11):%Y%m%dT%H%M%S}"
    assert ev["Standup"]["DTEND"] == f"{tomorrow(11, 30):%Y%m%dT%H%M%S}"
    assert ev["Dentist"]["DTSTART"] == f"{tomorrow(14):%Y%m%dT%H%M%S}"


def test_delete_by_title_and_by_id(tmp):
    cal = make_cal(tmp)
    assert "Deleted 'Dentist'" in cal.delete_event("Dentist")
    assert [e["SUMMARY"] for e in cal._events()] == ["Standup"]
    uid = cal._events()[0]["UID"]
    cal.delete_event(uid)
    assert cal._events() == []
    assert "END:VCALENDAR" in open(cal.path).read()


def test_unknown_and_ambiguous_titles(tmp):
    cal = make_cal(tmp)
    cal.add_event("Standup", (tomorrow(9) + dt.timedelta(days=1)).isoformat(), 30)
    with pytest.raises(LookupError, match="No event"):
        cal.delete_event("Gym")
    with pytest.raises(LookupError, match="Several events"):
        cal.move_event("Standup", tomorrow(10).isoformat())
    assert len(cal._events()) == 3  # nothing changed


def test_edit_tools_need_approval_and_delete_is_never_auto(tmp):
    cal = make_cal(tmp)
    assert tool(cal, "move_event").needs_approval
    assert tool(cal, "delete_event").needs_approval and tool(cal, "delete_event").never_auto
    assert not tool(cal, "list_events").needs_approval


@pytest.mark.parametrize("name,args", [
    ("move_event", {"title_or_id": "Dentist", "new_start": "2030-01-01T08:00"}),
    ("delete_event", {"title_or_id": "Dentist"}),
])
def test_denied_edit_changes_nothing(tmp, name, args):
    cal = make_cal(tmp)
    before = open(cal.path).read()
    asked = []
    llm = MockLLM([
        {"content": "", "tool_calls": [{"name": name, "arguments": args}]},
        {"content": "Okay, left it as is.", "tool_calls": []},
    ])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, cal.tools(),
              approve=lambda t, a: asked.append(t) or False)
    out = a.ask("change my dentist appointment in the calendar")
    assert asked == [name]
    assert out["actions"][0]["result"] == "The user declined this action."
    assert open(cal.path).read() == before


def test_approved_move_through_agent(tmp):
    cal = make_cal(tmp)
    llm = MockLLM([
        {"content": "", "tool_calls": [{"name": "move_event",
                                         "arguments": {"title_or_id": "Standup",
                                                       "new_start": tomorrow(10).isoformat()}}]},
        {"content": "Moved it to 10:00.", "tool_calls": []},
    ])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, cal.tools(), approve=lambda *_: True)
    out = a.ask("move my standup in the calendar to 10")
    assert out["actions"][0]["result"].startswith("Moved 'Standup'")
    ev = {e["SUMMARY"]: e for e in cal._events()}
    assert ev["Standup"]["DTSTART"] == f"{tomorrow(10):%Y%m%dT%H%M%S}"

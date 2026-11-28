"""Task 33: protect a lunch break."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone import proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

MORNING = dt.datetime(2026, 11, 24, 9, 0)


def _ev(title, start, minutes=60, uid="", source=None):
    s = dt.datetime.fromisoformat("2026-11-24T" + start)
    e = {"uid": uid, "title": title, "start": s, "end": s + dt.timedelta(minutes=minutes)}
    if source:
        e["source"] = source
    return e


def test_gap_gets_block_1230_card():
    events = [_ev("Design review", "11:00", 90), _ev("Weekly sync", "13:00", 60)]
    w = proactive.lunch_issue(events, MORNING)
    assert w["kind"] == "lunch"
    assert w["fact"] == "No lunch break today. Block 12:30–13:00?"
    assert w["tool"] == {"name": "add_event",
                         "arguments": {"title": "Lunch break", "start": "2026-11-24T12:30",
                                       "duration_minutes": 30}}


def test_gap_closest_to_1230_is_picked():
    # 11:00-12:30 and 12:30-13:30 busy -> free at 13:30
    events = [_ev("A", "11:00", 90), _ev("B", "12:30", 60)]
    w = proactive.lunch_issue(events, MORNING)
    assert w["tool"]["arguments"]["start"] == "2026-11-24T13:30"


def test_no_gap_and_own_event_gets_shorten_card():
    events = [_ev("Standup", "10:00", 90, uid="x@google"),
              _ev("Weekly sync", "11:30", 60, uid="abc@keystone"),
              _ev("Client call", "12:30", 90, uid="imported-1")]
    w = proactive.lunch_issue(events, MORNING)
    assert w["kind"] == "lunch"
    assert w["fact"] == ("4 h of back-to-back meetings from 10:00. "
                         "Shorten 'Weekly sync' (yours) by 15 min?")
    assert w["tool"] == {"name": "change_event",
                         "arguments": {"title_or_id": "abc@keystone", "duration_minutes": 45}}


def test_no_gap_and_only_others_events_no_card():
    events = [_ev("Standup", "10:00", 90, uid="x@google"),
              _ev("Weekly sync", "11:30", 60, uid="gcal:123", source="google"),
              _ev("Client call", "12:30", 90, uid="imported-1")]
    assert proactive.lunch_issue(events, MORNING) is None


def test_existing_lunch_event_no_card():
    events = [_ev("Design review", "11:00", 90), _ev("Lunch with Sam", "12:30", 60)]
    assert proactive.lunch_issue(events, MORNING) is None


def test_quiet_when_lunch_mostly_free_or_window_over():
    assert proactive.lunch_issue([_ev("Lecture", "09:30", 60)], MORNING) is None
    assert proactive.lunch_issue([_ev("Lecture", "13:00", 60)], MORNING) is None   # 60 of 150 min
    events = [_ev("Design review", "11:00", 90), _ev("Weekly sync", "13:00", 60)]
    assert proactive.lunch_issue(events, dt.datetime(2026, 11, 24, 14, 0)) is None
    # 13:40: the free slots left (12:30, 12:00) have started -> quiet
    assert proactive.lunch_issue(events, dt.datetime(2026, 11, 24, 13, 40)) is None


def test_run_check_shows_lunch_card_and_do_it_adds_event(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Design review", "2026-11-24T11:00", 90)
    cal.add_event("Weekly sync", "2026-11-24T13:00", 60)
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=MORNING)
    lunch = [s for s in out if s["kind"] == "lunch"]
    assert len(lunch) == 1
    args = lunch[0]["tool"]["arguments"]
    tools = {t.name: t for t in cal.tools()}
    assert tools["add_event"].needs_approval
    cal.add_event(**args)
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=MORNING)
    assert not [s for s in out if s["kind"] == "lunch"]       # lunch is protected now


def test_shorten_card_from_real_calendar_uses_enclave_uid(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Weekly sync", "2026-11-24T11:00", 90)
    cal.add_event("Planning", "2026-11-24T12:30", 90)
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=MORNING)
    lunch = [s for s in out if s["kind"] == "lunch"][0]
    assert lunch["tool"]["name"] == "change_event"
    assert lunch["tool"]["arguments"]["title_or_id"].endswith("@keystone")
    assert lunch["tool"]["arguments"]["duration_minutes"] == 75
    assert {t.name: t for t in cal.tools()}["change_event"].needs_approval


def test_long_own_event_is_not_shortened():
    events = [_ev("Workshop", "08:00", 13 * 60, uid="w@keystone")]
    assert proactive.lunch_issue(events, MORNING) is None

"""Task 32: deadline -> work blocks (3 x 90 min before it, one per day, in one change)."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone import proactive
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 9, 10)      # Tuesday morning


def _ev(title, start, minutes=60):
    s = dt.datetime.fromisoformat(start)
    return {"uid": "", "title": title, "start": s, "end": s + dt.timedelta(minutes=minutes)}


def _starts(issue):
    return [e["start"] for e in issue["tool"]["arguments"]["events"]]


def test_three_slots_earliest_first_one_per_day_outside_events():
    week = [_ev("Standup", "2026-11-24T09:30", 30),      # today: 10:00 is the first free 90 min
            _ev("Lecture", "2026-11-25T08:00", 360),     # Wed: busy until 14:00
            _ev("Essay due", "2026-11-27T17:00", 15)]
    w = proactive.work_blocks_issue(week, NOW)
    assert w["kind"] == "work_blocks"
    assert _starts(w) == ["2026-11-24T10:00", "2026-11-25T14:00", "2026-11-26T08:00"]
    assert w["tool"]["name"] == "add_events"
    for e in w["tool"]["arguments"]["events"]:
        assert e["title"] == "Focus: Essay due" and e["duration_minutes"] == 90
    assert "Friday 17:00" in w["fact"] and "3 × 90 min" in w["fact"]
    assert "Tue 10:00" in w["fact"] and "Wed 14:00" in w["fact"]


def test_counts_existing_focus_blocks_and_skips_their_days():
    week = [_ev("Focus: Essay", "2026-11-24T13:00", 90), _ev("Essay due", "2026-11-27T17:00", 15)]
    w = proactive.work_blocks_issue(week, NOW)
    assert _starts(w) == ["2026-11-25T08:00", "2026-11-26T08:00"]          # 2 missing, not today
    assert "Block 2 × 90 min" in w["fact"]


def test_no_card_when_three_focus_blocks_exist_or_no_deadline():
    three = [_ev("Focus: Essay", f"2026-11-2{d}T13:00", 90) for d in (4, 5, 6)]
    assert proactive.work_blocks_issue(three + [_ev("Essay due", "2026-11-27T17:00")], NOW) is None
    assert proactive.work_blocks_issue([_ev("Lecture", "2026-11-26T10:00")], NOW) is None
    assert proactive.work_blocks_issue([], NOW) is None


def test_slots_end_before_the_deadline():
    week = [_ev("Hand-in", "2026-11-25T09:00", 15)]
    w = proactive.work_blocks_issue(week, NOW)
    # today 09:30 (rounded up from 09:10); tomorrow 08:00-09:30 would run past 09:00 -> skipped
    assert _starts(w) == ["2026-11-24T09:30"]


def test_card_replaces_the_single_focus_card():
    week = [_ev("Essay due", "2026-11-27T17:00", 15)]
    kinds = [f["kind"] for f in proactive.find_issues(8.0, [], NOW, week)]
    assert kinds == ["work_blocks"]


# ---------------- the add_events tool
def _cal(tmp):
    return CalendarTools(os.path.join(tmp, "c.ics"))


def test_add_events_adds_all_or_nothing(tmp):
    cal = _cal(tmp)
    out = cal.add_events([{"title": "Focus: A", "start": "2026-11-25T08:00", "duration_minutes": 90},
                          {"title": "Focus: A", "start": "2026-11-26T08:00", "duration_minutes": 90}])
    assert out.count("Added") == 2
    assert len(cal._events()) == 2
    bad = cal.add_events([{"title": "Focus: B", "start": "2026-11-27T08:00"},
                          {"title": "Focus: B", "start": "not a time"}])
    assert bad.startswith("Error") and len(cal._events()) == 2           # nothing added


def test_add_events_refuses_more_than_five(tmp):
    cal = _cal(tmp)
    six = [{"title": "Focus", "start": f"2026-11-2{d}T08:00"} for d in range(6)]
    assert cal.add_events(six).startswith("Error") and cal._events() == []
    assert cal.add_events([]).startswith("Error")


def test_add_events_needs_approval_and_stays_out_of_the_model_tool_list(tmp):
    cal = _cal(tmp)
    call = {"name": "add_events", "arguments": {"events": [
        {"title": "Focus: A", "start": "2026-11-25T08:00", "duration_minutes": 90}]}}
    asked = []
    llm = MockLLM([{"content": "", "tool_calls": [call]}, {"content": "OK.", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), {"fast": "mock", "smart": "mock"},
              cal.tools(), approve=lambda t, args: asked.append(t) or False)
    assert a.tools["add_events"].needs_approval
    assert "add_events" not in [s["function"]["name"] for s in a._schemas()]
    a._run(call)                                         # Deny -> nothing added
    assert asked == ["add_events"] and cal._events() == []


def test_do_it_on_the_card_adds_the_blocks(tmp):
    """"Do it" runs exactly the card's add_events call through Agent._run (task 4e flow)."""
    import keystone.web as web
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = _cal(tmp)
    app.agent = Agent(MockLLM([]), app.vault, {"fast": "mock"}, app.calendar.tools(), app._approve)
    app.ready = True
    try:
        issue = proactive.work_blocks_issue([_ev("Essay due", "2099-01-09T17:00", 15)],
                                            dt.datetime(2099, 1, 6, 9, 0))
        s = {"id": "wb1", "kind": "work_blocks", "text": issue["fact"], "tool": issue["tool"]}
        app.suggestions = [s]
        status, q = app.api_do({"id": "wb1"})
        assert status == 200
        done = [ev for ev in iter(lambda: q.get(timeout=5), None) if ev.get("type") == "done"]
        assert done and done[0]["ok"]
        titles = [e["SUMMARY"] for e in app.calendar._events()]
        assert titles.count("Focus: Essay due") == 3
        assert app.api_do({"id": "wb1"})[0] == 409                      # not twice
    finally:
        app.vault.close()


def test_window_has_icon_and_plain_sentence():
    page = open(os.path.join(os.path.dirname(proactive.__file__), "ui", "index.html"),
                encoding="utf-8").read()
    assert 'work_blocks: ["🗓️", "Work blocks"]' in page
    assert 'case "add_events":' in page and 'add_events: "add calendar events"' in page

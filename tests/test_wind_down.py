"""Task 34: wind down before an early start."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone import proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

EVENING = dt.datetime(2026, 11, 24, 19, 0)       # Tuesday evening


def _ev(title, start, minutes=60):
    s = dt.datetime.fromisoformat(start)
    return {"uid": "", "title": title, "start": s, "end": s + dt.timedelta(minutes=minutes)}


def test_early_start_tomorrow_gets_wind_down_card():
    week = [_ev("Intervals 6x800m", "2026-11-25T07:00")]
    w = proactive.wind_down_issue(week, EVENING, sleep_h=7.5)
    # 07:00 - 1 h prep - 8 h sleep - 30 min = 21:30
    assert w["kind"] == "wind_down"
    assert "07:00" in w["fact"] and "21:30" in w["fact"] and "8 h" in w["fact"]
    assert w["tool"] == {"name": "add_event",
                         "arguments": {"title": "Wind down — screens off",
                                       "start": "2026-11-24T21:30", "duration_minutes": 30}}


def test_quiet_before_18_after_wind_time_or_late_start():
    week = [_ev("Intervals", "2026-11-25T07:00")]
    assert proactive.wind_down_issue(week, dt.datetime(2026, 11, 24, 17, 59), 7.5) is None
    assert proactive.wind_down_issue(week, dt.datetime(2026, 11, 24, 21, 30), 7.5) is None
    late = [_ev("Lecture", "2026-11-25T10:00")]
    assert proactive.wind_down_issue(late, EVENING, 7.5) is None       # not early, slept fine
    assert proactive.wind_down_issue([], EVENING, 4.0) is None          # nothing tomorrow


def test_short_night_counts_even_without_early_start_and_caps_at_23():
    week = [_ev("Lecture", "2026-11-25T11:00")]
    w = proactive.wind_down_issue(week, EVENING, sleep_h=5.2)
    # 11:00 - 9.5 h = 01:30, too late after a short night -> 23:00
    assert w["tool"]["arguments"]["start"] == "2026-11-24T23:00"
    assert "5.2 h" in w["fact"]


def test_quiet_when_wind_down_already_planned():
    week = [_ev("Wind down — screens off", "2026-11-24T21:30", 30), _ev("Intervals", "2026-11-25T07:00")]
    assert proactive.wind_down_issue(week, EVENING, 7.5) is None


def test_run_check_shows_it_once_per_evening_with_a_stable_id(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Intervals 6x800m", "2026-11-25T07:00", 45)
    a = proactive.run_check(v, cal, MockLLM([]), "fast", now=EVENING)
    b = proactive.run_check(v, cal, MockLLM([]), "fast", now=EVENING + dt.timedelta(minutes=20))
    assert [s["kind"] for s in a] == ["wind_down"]
    assert a[0]["id"] == b[0]["id"]                                       # same card at the next check
    assert a[0]["tool"]["name"] == "add_event"                            # runs through the approval gate
    # Do it -> the event exists -> the card goes away.
    cal.add_event("Wind down — screens off", "2026-11-24T21:30", 30)
    assert proactive.run_check(v, cal, MockLLM([]), "fast", now=EVENING) == []

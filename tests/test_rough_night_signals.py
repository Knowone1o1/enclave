"""Task 92: a nearly-short night (up to 1 h over the limit) also counts as rough when
today's HRV is low or the Body Battery peak is under ROUGH_BB. Plain Python, no model."""
import datetime as dt
import os

import pytest

from keystone import demo, health, proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 7, 0)
WEEK = [{"uid": "Project meeting@keystone", "title": "Project meeting",
         "start": dt.datetime(2026, 11, 25, 9, 0), "end": dt.datetime(2026, 11, 25, 10, 0)}]


def _idea(sleep, **today):
    return proactive.short_sleep_tomorrow_issue(WEEK, NOW, sleep, today=today)


def test_nearly_short_night_with_low_hrv_moves_the_meeting():
    i = _idea(6.4, hrv_status="LOW", hrv=38)
    assert i["kind"] == "short_sleep_tomorrow"
    assert i["why"].startswith("6.4 h sleep · HRV low (38 ms) · 'Project meeting' tomorrow 09:00")
    assert i["tool"]["arguments"]["new_start"] == "2026-11-25T10:00"


def test_nearly_short_night_with_low_body_battery_moves_the_meeting():
    i = _idea(6.4, body_battery_high=25)
    assert i and "Body Battery 25" in i["why"]


def test_nearly_short_night_with_hrv_in_range_stays_quiet():
    assert _idea(6.4, hrv_status="IN_RANGE", hrv=55, body_battery_high=70) is None
    assert _idea(6.4) is None                         # no health row at all
    assert _idea(6.4, body_battery_high=30) is None   # 30 is not under 30


def test_more_than_one_hour_over_stays_quiet_even_with_low_hrv():
    assert _idea(7.5, hrv_status="LOW", hrv=38) is None
    assert _idea(7.0, hrv_status="LOW", hrv=38) is None   # exactly + 1 h is not under it


def test_short_night_why_line_is_unchanged():
    i = _idea(5.2, hrv_status="LOW", hrv=38)
    assert i["why"].startswith("5.2 h sleep last night (under 6 h) · 'Project meeting'")


def test_find_issues_passes_todays_health_row():
    found = proactive.find_issues(6.4, [], NOW, WEEK,
                                  health={"today": {"hrv_status": "LOW", "hrv": 38}, "yesterday": {}})
    assert "short_sleep_tomorrow" in [f["kind"] for f in found]
    assert "short_sleep_tomorrow" not in [f["kind"] for f in proactive.find_issues(6.4, [], NOW, WEEK)]


# ---------------- "Why no idea?" uses the same rule

DNOW = dt.datetime.combine(dt.date.today(), dt.time(7, 0))


@pytest.fixture
def demo_data(tmp):
    path = demo.reset(os.path.join(tmp, "demo"), DNOW, real_home=os.path.join(tmp, "real"))
    vault = Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    cal = CalendarTools(os.path.join(path, "calendar.ics"))
    yield vault, cal
    vault.close()


def _steps(vault, cal):
    sug = proactive.run_check(vault, cal, MockLLM([]), "mock", now=DNOW)
    return proactive.story_steps(vault, cal, DNOW, sug)


def _night(vault, **day):
    health.store_days(vault, {DNOW.date().isoformat(): day}, source=health.SRC_LIFE_DASHBOARD)


def test_story_steps_rough_night_yes_with_low_hrv(demo_data):
    vault, cal = demo_data
    _night(vault, sleep_hours=6.4, hrv_status="LOW", hrv=38, body_battery_high=70)
    steps = _steps(vault, cal)
    assert steps[1] == {"step": "Rough night", "ok": True, "reason": "yes: 6.4 h sleep · HRV low (38 ms)"}
    assert steps[-1]["step"] == "Idea" and steps[-1]["ok"], steps


def test_story_steps_rough_night_no_with_hrv_in_range(demo_data):
    vault, cal = demo_data
    _night(vault, sleep_hours=7.4, hrv_status="IN_RANGE", hrv=55, body_battery_high=70)
    steps = _steps(vault, cal)
    assert [s["step"] for s in steps] == ["Last night's sleep", "Rough night"]
    assert not steps[1]["ok"] and steps[1]["reason"].startswith("no: 7.4 h, HRV in range.")

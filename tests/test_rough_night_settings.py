"""Task 86: choose what counts as a rough night and an early meeting (Settings -> Ideas).
Plain Python, MockLLM, demo folder only (never a real vault), no network."""
import datetime as dt
import os

import pytest

import keystone.web as web
from keystone import demo, health, proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime.combine(dt.date.today(), dt.time(7, 0))
TODAY = NOW.date()
TOMORROW = TODAY + dt.timedelta(days=1)


@pytest.fixture
def demo_data(tmp):
    """The demo folder (5.2 h night, 'Project meeting' tomorrow 09:00)."""
    path = demo.reset(os.path.join(tmp, "demo"), NOW, real_home=os.path.join(tmp, "real"))
    vault = Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    cal = CalendarTools(os.path.join(path, "calendar.ics"))
    yield vault, cal
    vault.close()


def _kinds(vault, cal, **kw):
    return [s["kind"] for s in proactive.run_check(vault, cal, MockLLM([]), "mock", now=NOW, **kw)]


def _real_night(vault, hours):
    health.store_days(vault, {TODAY.isoformat(): {"sleep_hours": hours}},
                      source=health.SRC_LIFE_DASHBOARD)


def test_a_6_3_h_night_counts_only_with_a_higher_threshold(demo_data):
    vault, cal = demo_data
    _real_night(vault, 6.3)
    assert "short_sleep_tomorrow" not in _kinds(vault, cal)                   # default 6.0
    assert "short_sleep_tomorrow" in _kinds(vault, cal, short_sleep_h=6.5)
    [move] = [s for s in proactive.run_check(vault, cal, MockLLM([]), "mock", now=NOW,
                                             short_sleep_h=6.5)
              if s["kind"] == "short_sleep_tomorrow"]
    assert "6.3 h sleep last night (under 6.5 h)" in move["why"]               # Why this idea?


def test_early_hour_11_makes_a_10_30_meeting_count(demo_data):
    vault, cal = demo_data
    cal.move_event("Project meeting", f"{TOMORROW}T10:30")
    assert "short_sleep_tomorrow" not in _kinds(vault, cal)                   # default 10:00
    kinds = _kinds(vault, cal, early_hour=11)
    assert "short_sleep_tomorrow" in kinds
    i = proactive.short_sleep_tomorrow_issue(proactive.week_events(cal, TODAY), NOW, 5.2,
                                             early_hour=11)
    assert "(before 11:00)" in i["why"] and i["tool"]["arguments"]["new_start"] == f"{TOMORROW}T11:30"


def test_why_no_idea_shows_the_chosen_values(demo_data):
    vault, cal = demo_data
    _real_night(vault, 6.7)
    steps = proactive.story_steps(vault, cal, NOW, [], set(), short_sleep_h=6.5)
    assert not steps[-1]["ok"] and "under 6.5 h" in steps[-1]["reason"]
    _real_night(vault, 6.3)
    cal.move_event("Project meeting", f"{TOMORROW}T11:30")
    steps = proactive.story_steps(vault, cal, NOW, [], set(), short_sleep_h=6.5, early_hour=11)
    assert steps[1]["ok"] and "under 6.5 h" in steps[1]["reason"]
    assert not steps[-1]["ok"] and "none before 11:00" in steps[-1]["reason"]


@pytest.mark.parametrize("bad", [3, 9, "abc", "", 6.3, None])
def test_bad_sleep_values_refused(bad):
    with pytest.raises(ValueError, match="between 4 and 8"):
        proactive.parse_short_sleep(bad)


@pytest.mark.parametrize("bad", [3, 9.5, 13, "abc", 6, None])
def test_bad_hours_refused(bad):
    with pytest.raises(ValueError, match="from 7 to 12"):
        proactive.parse_early_hour(bad)


def test_good_values_accepted():
    assert proactive.parse_short_sleep("6,5") == 6.5 and proactive.parse_short_sleep(4) == 4.0
    assert proactive.parse_early_hour("11") == 11 and proactive.parse_early_hour(7) == 7


# ---------------- App: Settings, stored as plain vault settings
@pytest.fixture
def app(tmp):
    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    yield a
    a.vault.close()


def test_defaults_then_saved_values(app):
    p = app.prefs()
    assert p["short_sleep_h"] == 6.0 and p["early_hour"] == 10
    app.set_prefs({"short_sleep_h": "6.5", "early_hour": 11})
    p = app.prefs()
    assert p["short_sleep_h"] == 6.5 and p["early_hour"] == 11


def test_config_json_is_the_fallback(app):
    app.cfg["ideas"] = {"short_sleep_h": 7, "early_hour": 9}
    assert app.short_sleep_h() == 7.0 and app.early_hour() == 9
    app.cfg["ideas"] = {"short_sleep_h": 99}                 # a typo never breaks the check
    assert app.short_sleep_h() == proactive.SHORT_SLEEP_H


@pytest.mark.parametrize("bad", [{"short_sleep_h": 3}, {"short_sleep_h": 9},
                                 {"short_sleep_h": "abc"}, {"early_hour": 13},
                                 {"short_sleep_h": 6.5, "early_hour": "abc"}])
def test_bad_values_refused_and_nothing_half_saved(app, bad):
    with pytest.raises(ValueError):
        app.set_prefs(bad)
    assert app.short_sleep_h() == 6.0 and app.early_hour() == 10


def test_settings_page_has_the_two_fields():
    html = open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"), encoding="utf-8").read()
    assert 'id="prefSleep" min="4" max="8" step="0.5"' in html
    assert 'id="prefEarly" min="7" max="12" step="1"' in html
    assert "A rough night is under" in html and "An early meeting starts before" in html
    assert 'savePref("short_sleep_h"' in html and 'savePref("early_hour"' in html

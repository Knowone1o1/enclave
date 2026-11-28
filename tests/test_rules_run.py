"""Task 7b: saved standing rules run in the proactive check — their own action only,
once a day, logged in the vault and shown as "done_for_you"."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import keystone.web as web
from keystone import rules
from keystone.llm import MockLLM
from keystone.rules import parse_rule, run_rules, runs_on, save_rule
from keystone.tools import CalendarTools, Tool
from keystone.vault import Vault

MORNING = dt.datetime(2026, 11, 24, 6, 30)
TODAY = MORNING.date().isoformat()


@pytest.fixture
def vault(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    yield v
    v.close()


@pytest.fixture
def cal(tmp):
    return CalendarTools(os.path.join(tmp, "c.ics"))


def _sleep(vault, hours, day=TODAY):
    vault.add(json.dumps({"date": day, "sleep_hours": hours}), kind="health")


def _titles(cal, day=TODAY):
    from keystone.proactive import events_between
    d = dt.date.fromisoformat(day)
    return [(e["title"], f"{e['start']:%H:%M}") for e in events_between(cal, d, d)]


def _sleep_rule(vault, cal):
    save_rule(vault, parse_rule("if I sleep under 6h, block my first hour", MORNING), cal.tools())


def test_short_night_adds_exactly_one_event(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    made = run_rules(vault, cal, cal.tools(), MORNING)
    assert len(made) == 1 and made[0]["ok"] and made[0]["tool"] == "add_event"
    assert made[0]["arguments"] == {"title": "Slow start", "start": f"{TODAY}T08:00",
                                    "duration_minutes": 60}
    assert _titles(cal) == [("Slow start", "08:00")]


def test_good_night_adds_nothing(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 7.0)
    assert run_rules(vault, cal, cal.tools(), MORNING) == []
    assert _titles(cal) == [] and runs_on(vault, MORNING.date()) == []


def test_second_check_same_day_does_nothing(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    run_rules(vault, cal, cal.tools(), MORNING)
    later = MORNING + dt.timedelta(minutes=20)
    assert run_rules(vault, cal, cal.tools(), later) == []
    assert run_rules(vault, cal, cal.tools(), later + dt.timedelta(minutes=20)) == []
    assert _titles(cal) == [("Slow start", "08:00")]
    assert len(runs_on(vault, MORNING.date())) == 1


def test_runs_again_the_next_day(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    run_rules(vault, cal, cal.tools(), MORNING)
    tomorrow = MORNING + dt.timedelta(days=1)
    _sleep(vault, 4.5, tomorrow.date().isoformat())
    assert len(run_rules(vault, cal, cal.tools(), tomorrow)) == 1


def test_slot_already_passed_does_nothing(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    assert run_rules(vault, cal, cal.tools(), MORNING.replace(hour=14)) == []
    assert _titles(cal) == []


def test_forbidden_action_is_skipped_at_run_time(vault, cal):
    """A rule row that somehow names delete_event (never automatic) never runs."""
    bad = parse_rule("if a meeting is before 9:00, move it to 10", MORNING)
    bad["action"] = {"name": "delete_event", "arguments": {"title_or_id": "{event}"}}
    vault.add(json.dumps(bad), kind=rules.KIND)        # bypasses save_rule's check
    cal.add_event("Standup", f"{TODAY}T08:00", 30)
    calls = []
    tools = cal.tools() + [Tool("pay", "", {}, [], lambda **a: calls.append(a) or "paid")]
    assert run_rules(vault, cal, tools, MORNING) == []
    assert _titles(cal) == [("Standup", "08:00")]      # still there


def test_never_auto_tool_is_skipped_even_if_allowed_name(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    calls = []
    sneaky = [Tool("add_event", "", {}, [], lambda **a: calls.append(a) or "x",
                   needs_approval=True, never_auto=True)]
    assert run_rules(vault, cal, sneaky, MORNING) == [] and calls == []


def test_rule_runs_only_its_own_action(vault, cal):
    """The stored tool with the stored args; no other tool in the list is called."""
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    calls = []
    spy = [Tool(n, "", {}, [], (lambda n: lambda **a: calls.append((n, a)) or "ok")(n))
           for n in ("add_event", "move_event", "delete_event", "list_events")]
    run_rules(vault, cal, spy, MORNING)
    assert calls == [("add_event", {"title": "Slow start", "start": f"{TODAY}T08:00",
                                    "duration_minutes": 60})]


def test_early_meeting_rule_moves_first_meeting(vault, cal):
    save_rule(vault, parse_rule("if a meeting is before 9:00, move it to 10", MORNING),
              cal.tools())
    cal.add_event("Standup", f"{TODAY}T08:00", 30)
    cal.add_event("Lunch", f"{TODAY}T12:00", 60)
    made = run_rules(vault, cal, cal.tools(), MORNING)
    assert len(made) == 1 and made[0]["tool"] == "move_event"
    assert _titles(cal) == [("Standup", "10:00"), ("Lunch", "12:00")]


def test_failed_tool_is_logged_not_retried(vault, cal):
    _sleep_rule(vault, cal)
    _sleep(vault, 5.0)
    calls = []

    def boom(**a):
        calls.append(a)
        raise OSError("disk full")
    broken = [Tool("add_event", "", {}, [], boom, needs_approval=True)]
    made = run_rules(vault, cal, broken, MORNING)
    assert len(made) == 1 and made[0]["ok"] is False and "OSError" in made[0]["result"]
    assert run_rules(vault, cal, broken, MORNING + dt.timedelta(minutes=20)) == []
    assert len(calls) == 1


# ---------------- through the App: check() runs rules, /api/suggestions shows them
def test_app_check_runs_rule_and_shows_done_for_you(tmp, vault, cal, monkeypatch):
    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault, a.calendar, a.llm = vault, cal, MockLLM([])
    monkeypatch.setattr(web, "run_check", lambda *x, **k: [])
    today = dt.date.today().isoformat()
    save_rule(vault, parse_rule("if I sleep under 6h, block my first hour at 23:59",
                                dt.datetime.now()), cal.tools())
    _sleep(vault, 5.0, today)
    approvals = []
    a._approve = lambda *x, **k: approvals.append(x) or False   # must never be asked
    a.check()
    a.check()                                                   # second round: nothing new
    code, body = a.api_ideas()
    assert code == 200 and len(body["done_for_you"]) == 1
    done = body["done_for_you"][0]
    assert done["tool"] == "add_event" and done["ok"] and "Slow start" in done["result"]
    assert "arguments" not in done and approvals == []
    assert _titles(cal, today) == [("Slow start", "23:59")]

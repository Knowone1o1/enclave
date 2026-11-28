"""Task 67: "Why no idea?" - the rough-night story ("short night -> move tomorrow's early
meeting") step by step, so Sam can see which step is missing on real data.
Plain Python, read only, no real model, no network."""
import datetime as dt
import http.client
import json
import os
import threading
from http.server import ThreadingHTTPServer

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
    """The demo folder (5.2 h night, 'Project meeting' tomorrow 09:00), never a real vault."""
    path = demo.reset(os.path.join(tmp, "demo"), NOW, real_home=os.path.join(tmp, "real"))
    vault = Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    cal = CalendarTools(os.path.join(path, "calendar.ics"))
    yield vault, cal
    vault.close()


def _steps(vault, cal, suggestions=None, dismissed=()):
    if suggestions is None:                       # what the check shows right now
        suggestions = proactive.run_check(vault, cal, MockLLM([]), "mock", now=NOW)
    return proactive.story_steps(vault, cal, NOW, suggestions, dismissed)


def test_demo_data_every_step_ok(demo_data):
    vault, cal = demo_data
    steps = _steps(vault, cal)
    assert [s["step"] for s in steps] == ["Last night's sleep", "Rough night",
                                          "Early meeting tomorrow", "Free at the new time", "Idea"]
    assert all(s["ok"] for s in steps), steps
    assert steps[0]["reason"] == "5.2 h from demo data"
    assert "'Project meeting' at 09:00" in steps[2]["reason"]
    assert "10:00 is free" in steps[3]["reason"]


def test_good_night_stops_at_rough_night_with_the_hours(demo_data):
    vault, cal = demo_data
    health.store_days(vault, {TODAY.isoformat(): {"sleep_hours": 7.5}}, source=health.SRC_LIFE_DASHBOARD)
    steps = _steps(vault, cal)
    assert [s["step"] for s in steps] == ["Last night's sleep", "Rough night"]
    assert steps[0]["ok"] and "7.5 h" in steps[0]["reason"] and "Life Dashboard" in steps[0]["reason"]
    assert not steps[1]["ok"] and "7.5 h" in steps[1]["reason"] and "under 6 h" in steps[1]["reason"]


def test_no_meeting_tomorrow_says_where_it_looked(demo_data):
    vault, cal = demo_data
    cal.delete_event("Project meeting")
    steps = _steps(vault, cal)
    last = steps[-1]
    assert last["step"] == "Early meeting tomorrow" and not last["ok"]
    assert "no meeting tomorrow" in last["reason"] and "Google Calendar off" in last["reason"]
    assert all(s["ok"] for s in steps[:-1])


def test_late_meeting_and_clash_at_the_new_time(demo_data):
    vault, cal = demo_data
    cal.add_event("Lab", f"{TOMORROW}T10:30", 60)          # 10:00-11:00 would clash
    last = _steps(vault, cal)[-1]
    assert last["step"] == "Free at the new time" and not last["ok"]
    assert "'Lab' is at 10:30" in last["reason"]
    assert "No free time before 12:00 tomorrow" in last["reason"]           # task 89

    cal.move_event("Project meeting", f"{TOMORROW}T11:30")
    last = _steps(vault, cal)[-1]
    assert last["step"] == "Early meeting tomorrow" and not last["ok"]
    assert "none before 10:00" in last["reason"] and "'Lab' at 10:30" in last["reason"]


def test_plus_one_hour_taken_story_and_idea_agree(demo_data):
    # task 89: Lab at 10:00 for 30 min -> the idea offers 10:30 and the story step says why
    vault, cal = demo_data
    cal.add_event("Lab", f"{TOMORROW}T10:00", 30)
    ideas = proactive.run_check(vault, cal, MockLLM([]), "mock", now=NOW)
    move = next(s for s in ideas if s["kind"] == "short_sleep_tomorrow")
    assert move["tool"]["arguments"]["new_start"] == f"{TOMORROW}T10:30"
    step = next(s for s in _steps(vault, cal, ideas) if s["step"] == "Free at the new time")
    assert step["ok"] and step["reason"] == "10:00 taken by 'Lab' · 10:30 is free"
    assert _steps(vault, cal, ideas)[-1] == {"step": "Idea", "ok": True, "reason": "shown in “For you”"}


def test_no_sleep_imported(tmp):
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    cal = CalendarTools(os.path.join(tmp, "calendar.ics"))
    try:
        [step] = proactive.story_steps(vault, cal, NOW, [], set())
        assert step["step"] == "Last night's sleep" and not step["ok"]
        assert "No sleep imported" in step["reason"]
    finally:
        vault.close()


def test_idea_dismissed_done_or_not_made(demo_data):
    vault, cal = demo_data
    ideas = proactive.run_check(vault, cal, MockLLM([]), "mock", now=NOW)
    move = next(s for s in ideas if s["kind"] == "short_sleep_tomorrow")

    last = _steps(vault, cal, ideas, {move["id"]})[-1]
    assert last["step"] == "Idea" and not last["ok"] and "dismissed" in last["reason"]

    done = [dict(s, done=True) if s is move else s for s in ideas]
    last = _steps(vault, cal, done)[-1]
    assert last["ok"] and last["reason"].startswith("done")

    last = _steps(vault, cal, [])[-1]                       # the check hasn't run yet
    assert not last["ok"] and "not made yet" in last["reason"]


def test_reads_only(demo_data):
    vault, cal = demo_data
    with open(cal.path, "rb") as fh:
        before_cal = fh.read()
    with open(vault.path, "rb") as fh:
        before_vault = fh.read()
    _steps(vault, cal)
    with open(cal.path, "rb") as fh:
        assert fh.read() == before_cal
    with open(vault.path, "rb") as fh:
        assert fh.read() == before_vault


def test_task_58_idea_unchanged_by_the_shared_helper():
    def ev(title, start, minutes=60):
        s = dt.datetime.fromisoformat(start)
        return {"uid": title, "title": title, "start": s, "end": s + dt.timedelta(minutes=minutes)}
    now = dt.datetime(2026, 11, 24, 7, 0)
    week = [ev("Gym", "2026-11-25T06:30"), ev("Project meeting", "2026-11-25T09:00")]
    e, taken = proactive.tomorrows_first_meeting(week, now)
    assert e["title"] == "Project meeting" and taken is None
    assert proactive.short_sleep_tomorrow_issue(week, now, 5.0)["tool"]["arguments"]["new_start"] \
        == "2026-11-25T10:00"


# ---------------- GET /api/story: token + Host checks, unlocked only
@pytest.fixture
def server(demo_data, monkeypatch):
    vault, cal = demo_data
    monkeypatch.setattr(proactive, "_now", lambda: NOW)
    app = web.App({"models": {"fast": "mock"}, "files_root": os.path.dirname(cal.path)})
    app.vault, app.calendar = vault, cal
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app
    srv.shutdown()


def _get(app, token=None, host=None):
    c = http.client.HTTPConnection(app.host, timeout=10)
    c.request("GET", "/api/story", headers={"Host": host or app.host,
                                            "X-Enclave-Token": app.token if token is None else token})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_route_unlocked_only_and_checks_token_and_host(server):
    status, body = _get(server)
    assert status == 200 and [s["step"] for s in body["steps"]][:2] == ["Last night's sleep", "Rough night"]
    assert _get(server, token="wrong")[0] == 403
    assert _get(server, host="evil.example:80")[0] == 403
    v, server.vault = server.vault, None                 # locked
    try:
        assert _get(server)[0] == 409
    finally:
        server.vault = v


def test_window_has_the_button():
    html = open(web.UI_FILE, encoding="utf-8").read()
    assert 'id="storyBtn"' in html and '"/api/story"' in html

"""Task 38b-1: the ideas (proactive check) read Google events too. No network: a fake
Google source stands in for gcal.GoogleCalendar, and the real class is tested with a fake
http function."""
import datetime as dt
import json
import os

from keystone import gcal, proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 7, 30)      # a Tuesday morning
TODAY = NOW.date()


class FakeRemote:
    """Looks like gcal.GoogleCalendar: event_rows(start, end) -> [{id, title, start, end, all_day}]."""

    def __init__(self, rows=(), fail=False):
        self.rows, self.fail, self.calls = list(rows), fail, []

    def event_rows(self, start, end):
        self.calls.append((start, end))
        if self.fail:
            raise gcal.GoogleError("can't reach Google (offline?)")
        return [r for r in self.rows if start <= r["start"] < end]

    def events(self, start, end):
        return [(r["start"], r["title"]) for r in self.event_rows(start, end)]


def row(id_, title, h, m=0, mins=60, day=TODAY, all_day=False):
    s = dt.datetime.combine(day, dt.time(h, m))
    return {"id": id_, "title": title, "start": s, "end": s + dt.timedelta(minutes=mins),
            "all_day": all_day}


def _vault(tmp, sleep=None):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    if sleep is not None:
        v.add(json.dumps({"date": TODAY.isoformat(), "sleep_hours": sleep, "steps": 4000}), kind="health")
    return v


def _cal(tmp, remote=None):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Evening class", "2026-11-24T19:00", 60)   # keeps the dinner rule quiet
    cal.remote = remote
    return cal


def seed(cal, title, start):
    """Put an event in the key's calendar.ics (with Google on, add_event would go to Google)."""
    remote, cal.remote = cal.remote, None
    cal.add_event(title, start, 60)
    cal.remote = remote


def _check(v, cal):
    return proactive.run_check(v, cal, MockLLM([{"content": "Move it?", "tool_calls": []}] * 3),
                               "fast", now=NOW)


def test_google_only_early_meeting_after_short_night_gives_move_idea(tmp):
    remote = FakeRemote([row("abc123", "Team sync", 9)])
    out = _check(_vault(tmp, sleep=5.0), _cal(tmp, remote))
    moves = [s for s in out if s["kind"] == "short_sleep"]
    assert len(moves) == 1
    assert moves[0]["tool"] == {"name": "move_event",
                                "arguments": {"title_or_id": "gcal:abc123",
                                              "new_start": "2026-11-24T10:00"}}
    assert len(remote.calls) == 1               # today + week come from one Google call


def test_flag_off_means_no_google_and_no_idea(tmp):
    v = _vault(tmp, sleep=5.0)
    gcal.save_creds(v, {"client_id": "c", "client_secret": "s", "refresh_token": "r"})
    remote = gcal.remote_for({}, v)             # "google_calendar" not set -> None
    assert remote is None
    out = _check(v, _cal(tmp, remote))
    assert [s for s in out if s["kind"] == "short_sleep"] == []


def test_offline_falls_back_to_key_calendar_without_error(tmp):
    cal = _cal(tmp, FakeRemote(fail=True))
    cal.add_event("Standup", "2026-11-24T09:00", 30)
    out = _check(_vault(tmp, sleep=5.0), cal)
    moves = [s for s in out if s["kind"] == "short_sleep"]
    assert len(moves) == 1 and "gcal:" not in moves[0]["tool"]["arguments"]["title_or_id"]


def test_clash_between_key_and_google_event(tmp):
    cal = _cal(tmp, FakeRemote([row("g1", "Dentist", 14, 30)]))
    seed(cal, "Study group", "2026-11-24T14:00")
    out = _check(_vault(tmp), cal)
    clash = [s for s in out if s["kind"] == "clash"]
    assert clash and clash[0]["tool"]["arguments"] == {"title_or_id": "gcal:g1",
                                                      "new_start": "2026-11-24T15:00"}


def test_same_event_in_both_is_listed_once_and_all_day_skipped(tmp):
    cal = _cal(tmp, FakeRemote([row("g1", "Standup", 9), row("g2", "Holiday", 0, all_day=True,
                                                             mins=24 * 60)]))
    seed(cal, "Standup", "2026-11-24T09:00")
    ev = proactive.todays_events(cal, TODAY)
    assert [e["title"] for e in ev] == ["Standup", "Evening class"]
    assert not ev[0]["uid"].startswith("gcal:")   # the key's copy wins


def test_week_includes_google_events_later_this_week(tmp):
    later = TODAY + dt.timedelta(days=3)
    cal = _cal(tmp, FakeRemote([row("g9", "Essay deadline", 17, day=later)]))
    week = proactive.week_events(cal, TODAY)
    assert any(e["title"] == "Essay deadline" and e["uid"] == "gcal:g9" for e in week)
    assert all(e["start"].date() != later for e in proactive.todays_events(cal, TODAY))


def test_real_class_event_rows_parse_id_end_and_all_day(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    gcal.save_creds(v, {"client_id": "c", "client_secret": "s", "refresh_token": "r"})
    s = dt.datetime(2026, 11, 25, 9, 0).astimezone()
    items = [{"id": "e1", "summary": "Sync", "start": {"dateTime": s.isoformat()},
              "end": {"dateTime": (s + dt.timedelta(minutes=30)).isoformat()}},
             {"id": "e2", "summary": "Trip", "start": {"date": "2026-11-26"},
              "end": {"date": "2026-11-27"}},
             {"id": "e3", "status": "cancelled", "start": {"date": "2026-11-26"}}]

    def http(method, url, data=None, headers=None):
        return {"access_token": "a", "expires_in": 3600} if url == gcal.TOKEN_URL else {"items": items}

    rows = gcal.GoogleCalendar(v, http=http).event_rows(NOW, NOW + dt.timedelta(days=7))
    assert [(r["id"], r["all_day"]) for r in rows] == [("e1", False), ("e2", True)]
    assert rows[0]["start"] == dt.datetime(2026, 11, 25, 9, 0)
    assert rows[0]["end"] == dt.datetime(2026, 11, 25, 9, 30)
    assert rows[1]["end"] == dt.datetime(2026, 11, 27)
    v.close()

"""Task 68: "Move back" after an idea moved a meeting.

Each move since unlock is kept in memory only (CalendarTools.undo, at most 5, gone on lock).
The idea that did the move shows "Move back"; it runs move_event through the Allow card
(an undo is a new change, so no "Do it is the OK" shortcut). Old slot taken -> no button.
No real model, no network: the demo story harness and the fake Google from test_gcal_write.
"""
import datetime as dt
import os

import pytest

from keystone import gcal, proactive
from keystone.tools import CalendarTools
from keystone.vault import Vault
from test_demo_story import TOMORROW, _drain, _events_on, _start_demo, story  # noqa: F401
from test_gcal_write import CLIENT, FakeGoogle, tomorrow


# ---- the list of moves (memory only)
def _key_cal(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Team sync", tomorrow(9).isoformat(), 30)
    return cal


def test_a_key_calendar_move_is_remembered_and_moving_back_clears_it(tmp):
    cal = _key_cal(tmp)
    cal.move_event("Team sync", tomorrow(10).isoformat())
    [m] = cal.undo
    assert m["title"] == "Team sync" and m["old"] == tomorrow(9) and m["new"] == tomorrow(10)
    assert m["ref"].endswith("@keystone") and m["length"] == dt.timedelta(minutes=30)
    assert proactive.move_back(cal, m["ref"])["line"] == "Move 'Team sync' back to 09:00"

    cal.move_event(m["ref"], tomorrow(9).isoformat())
    assert cal.undo == []                                   # nothing left to undo


def test_two_moves_go_back_to_the_first_time_and_at_most_five_are_kept(tmp):
    cal = _key_cal(tmp)
    cal.move_event("Team sync", tomorrow(10).isoformat())
    cal.move_event("Team sync", tomorrow(11).isoformat())
    [m] = cal.undo
    assert m["old"] == tomorrow(9) and m["new"] == tomorrow(11)
    for i in range(6):
        cal.add_event(f"Talk {i}", tomorrow(13 + i).isoformat(), 30)
        cal.move_event(f"Talk {i}", (tomorrow(13 + i) + dt.timedelta(minutes=30)).isoformat())
    assert len(cal.undo) == CalendarTools.MAX_UNDO
    assert [m["title"] for m in cal.undo] == [f"Talk {i}" for i in range(1, 6)]


def test_old_slot_taken_means_no_way_back(tmp):
    cal = _key_cal(tmp)
    cal.move_event("Team sync", tomorrow(10).isoformat())
    cal.add_event("Dentist", (tomorrow(9) + dt.timedelta(minutes=15)).isoformat(), 30)
    assert proactive.move_back(cal, cal.undo[0]["ref"]) == {"taken": "09:00 is taken now"}


def test_a_google_move_and_back(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        gcal.save_creds(v, CLIENT)
        fake = FakeGoogle()
        fake.put("abc123", "Team sync", tomorrow(9), 30)
        cal = CalendarTools(os.path.join(tmp, "c.ics"), gcal.GoogleCalendar(v, http=fake))
        cal.move_event("gcal:abc123", tomorrow(10).isoformat())
        assert cal.undo[0]["ref"] == "gcal:abc123" and cal.undo[0]["old"] == tomorrow(9)
        back = proactive.move_back(cal, "gcal:abc123")
        assert back["line"] == "Move 'Team sync' back to 09:00"
        cal.move_event(back["ref"], back["new_start"])
        assert cal.remote.get("abc123")["start"] == tomorrow(9)
        assert cal.undo == [] and cal.moved == []           # back where it was: no note to send
    finally:
        v.close()


# ---- through the app, on demo data
def _move_with_do_it(app):
    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    code, q = app.api_do({"id": move["id"]})
    assert code == 200
    [done] = _drain(q)
    assert done["ok"] is True
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    return move


def _window_idea(app, sid):
    code, out = app.api_ideas()
    assert code == 200
    return next(s for s in out["suggestions"] if s["id"] == sid)


def _move_back(app, sid, allow):
    code, q = app.api_move_back({"id": sid})
    assert code == 200
    events = _drain(q, on_approve=(app, allow))
    [card] = [e for e in events if e["type"] == "approve"]     # always asks, even after Do it
    assert card["tool"] == "move_event" and card["args"]["new_start"] == f"{TOMORROW}T09:00"
    assert card["label"].startswith("Project meeting")
    return events[-1]


def test_move_back_with_allow(story):
    app = story
    _start_demo(app)
    tools_before = sorted(app.agent.tools)
    move = _move_with_do_it(app)
    idea = _window_idea(app, move["id"])
    assert idea["move_back"] == "Move 'Project meeting' back to 09:00" and "undo" not in idea

    app.check()                                    # the idea is gone from a fresh check (the
    assert _window_idea(app, move["id"])["move_back"]   # meeting is at 10:00) but stays, done
    done = _move_back(app, move["id"], allow=True)
    assert done["ok"] is True
    assert ("Project meeting", "09:00") in _events_on(app, TOMORROW)
    idea = _window_idea(app, move["id"])
    assert "move_back" not in idea and idea["done"].startswith("Moved 'Project meeting'")
    assert app.api_move_back({"id": move["id"]})[0] == 409    # nothing left to move back
    assert sorted(app.agent.tools) == tools_before             # tool list unchanged


def test_move_back_with_dont_allow_changes_nothing(story):
    app = story
    _start_demo(app)
    move = _move_with_do_it(app)
    done = _move_back(app, move["id"], allow=False)
    assert done["ok"] is False
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    assert _window_idea(app, move["id"])["move_back"]          # still offered


def test_old_slot_taken_shows_a_line_and_no_button(story):
    app = story
    _start_demo(app)
    move = _move_with_do_it(app)
    app.calendar.add_event("Call with Marco", f"{TOMORROW}T09:00", 30)
    idea = _window_idea(app, move["id"])
    assert "move_back" not in idea and idea["move_back_taken"] == "09:00 is taken now"
    assert app.api_move_back({"id": move["id"]}) == (409, {"error": "09:00 is taken now"})


def test_lock_forgets_the_moves(story):
    app = story
    _start_demo(app)
    _move_with_do_it(app)
    cal = app.calendar
    assert len(cal.undo) == 1
    app.lock()
    assert app.calendar is None and app.suggestions == []
    _start_demo(app)
    assert app.calendar is not cal and app.calendar.undo == []


@pytest.mark.parametrize("body", [{"id": "nope"}, {}])
def test_move_back_needs_a_real_idea(story, body):
    app = story
    _start_demo(app)
    assert app.api_move_back(body)[0] == 404

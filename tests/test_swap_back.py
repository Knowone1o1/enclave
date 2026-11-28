"""Task 76: "Swap back" after the recovery idea swapped a workout for an easy run.

Each title/length change since unlock is kept in memory only (the same CalendarTools.undo list
as Move back, at most 5, gone on lock). The idea that made the change shows "Swap back"; it runs
change_event through the Allow card (an undo is a new change: no "Do it is the OK" shortcut).
Event gone or changed again by hand -> no button. No real model, no network.
"""
import datetime as dt
import os

import pytest

from keystone import action_log, gcal, proactive
from keystone.tools import CalendarTools
from keystone.vault import Vault
from test_demo_story import TOMORROW, _drain, _events_on, _start_demo, story  # noqa: F401
from test_do_both import _do_both
from test_gcal_write import CLIENT, FakeGoogle, tomorrow


# ---- the list of changes (memory only)
def _key_cal(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Intervals 6x800m", tomorrow(7).isoformat(), 60)
    return cal


def test_a_key_calendar_swap_is_remembered_and_swapping_back_clears_it(tmp):
    cal = _key_cal(tmp)
    cal.change_event("Intervals 6x800m", "Easy run 30 min (was: Intervals 6x800m)", 30)
    [m] = cal.undo
    assert m["kind"] == "change" and m["ref"].endswith("@keystone")
    assert (m["old_title"], m["old_min"], m["new_min"]) == ("Intervals 6x800m", 60, 30)
    back = proactive.swap_back(cal, m["ref"])
    assert back["line"] == "Swap back to 'Intervals 6x800m' (60 min)"
    assert back["arguments"] == {"title_or_id": m["ref"], "new_title": "Intervals 6x800m",
                                 "duration_minutes": 60}
    assert proactive.move_back(cal, m["ref"]) is None          # a swap is not a move

    cal.change_event(**back["arguments"])
    assert cal.current(m["ref"]) == {"title": "Intervals 6x800m", "minutes": 60}
    assert cal.undo == []                                      # nothing left to undo


def test_changed_again_by_hand_or_gone_means_no_way_back(tmp):
    cal = _key_cal(tmp)
    cal.change_event("Intervals 6x800m", "Easy run 30 min", 30)
    ref = cal.undo[0]["ref"]
    with open(cal.path) as fh:                                 # renamed in another app
        data = fh.read()
    with open(cal.path, "w") as fh:
        fh.write(data.replace("SUMMARY:Easy run 30 min", "SUMMARY:Rest day"))
    assert proactive.swap_back(cal, ref) is None
    cal.delete_event(ref)
    assert cal.current(ref) is None and proactive.swap_back(cal, ref) is None


def test_a_move_and_a_swap_live_side_by_side(tmp):
    cal = _key_cal(tmp)
    cal.add_event("Team sync", tomorrow(9).isoformat(), 30)
    cal.change_event("Intervals 6x800m", "Easy run 30 min", 30)
    cal.move_event("Team sync", tomorrow(10).isoformat())
    assert sorted(m.get("kind", "move") for m in cal.undo) == ["change", "move"]
    for i in range(6):                                         # still at most five in all
        cal.add_event(f"Talk {i}", tomorrow(13 + i).isoformat(), 30)
        cal.change_event(f"Talk {i}", duration_minutes=45)
    assert len(cal.undo) == CalendarTools.MAX_UNDO


def test_a_google_swap_and_back(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        gcal.save_creds(v, CLIENT)
        fake = FakeGoogle()
        fake.put("w1", "Intervals 6x800m", tomorrow(7), 60)
        cal = CalendarTools(os.path.join(tmp, "c.ics"), gcal.GoogleCalendar(v, http=fake))
        cal.change_event("gcal:w1", "Easy run 30 min (was: Intervals 6x800m)", 30)
        assert cal.undo[0]["ref"] == "gcal:w1"
        back = proactive.swap_back(cal, "gcal:w1")
        assert back["line"] == "Swap back to 'Intervals 6x800m' (60 min)"
        cal.change_event(**back["arguments"])
        g = cal.remote.get("w1")
        assert g["title"] == "Intervals 6x800m" and g["end"] - g["start"] == dt.timedelta(minutes=60)
        assert cal.undo == []
    finally:
        v.close()


# ---- through the app, on demo data
def _window_idea(app, sid):
    code, out = app.api_ideas()
    assert code == 200
    return next(s for s in out["suggestions"] if s["id"] == sid)


def _swap_with_do_it(app):
    rec = next(s for s in app.shown_ideas() if s["kind"] == "recovery")
    assert rec["tool"]["name"] == "change_event"
    code, q = app.api_do({"id": rec["id"]})
    assert code == 200
    assert _drain(q)[-1]["ok"] is True                         # Do it is the OK: no card
    assert ("Intervals 6x800m", "07:00") not in _events_on(app, TOMORROW)
    return rec


def _swap_back(app, sid, allow):
    code, q = app.api_swap_back({"id": sid})
    assert code == 200
    events = _drain(q, on_approve=(app, allow))
    [card] = [e for e in events if e["type"] == "approve"]     # always asks, even after Do it
    assert card["tool"] == "change_event" and card["args"]["new_title"] == "Intervals 6x800m"
    return events[-1]


def test_swap_back_with_allow(story):
    app = story
    _start_demo(app)
    tools_before = sorted(app.agent.tools)
    rec = _swap_with_do_it(app)
    idea = _window_idea(app, rec["id"])
    assert idea["swap_back"].startswith("Swap back to 'Intervals 6x800m'")
    assert "undo" not in idea and "undo_kind" not in idea and "move_back" not in idea

    done = _swap_back(app, rec["id"], allow=True)
    assert done["ok"] is True
    assert ("Intervals 6x800m", "07:00") in _events_on(app, TOMORROW)
    assert "swap_back" not in _window_idea(app, rec["id"])
    assert app.api_swap_back({"id": rec["id"]})[0] == 409     # nothing left to swap back
    assert "allowed" in [e["outcome"] for e in action_log.entries(app.vault)]
    assert sorted(app.agent.tools) == tools_before


def test_swap_back_with_dont_allow_changes_nothing(story):
    app = story
    _start_demo(app)
    rec = _swap_with_do_it(app)
    done = _swap_back(app, rec["id"], allow=False)
    assert done["ok"] is False
    assert ("Intervals 6x800m", "07:00") not in _events_on(app, TOMORROW)
    assert _window_idea(app, rec["id"])["swap_back"]          # still offered


def test_after_do_both_swap_back_and_move_back_work_one_by_one(story):
    app = story
    _start_demo(app)
    ideas = {s["kind"]: s for s in app.shown_ideas()}
    rec, move = ideas["recovery"], ideas["short_sleep_tomorrow"]
    _do_both(app, ok=True)
    assert _window_idea(app, rec["id"])["swap_back"]
    assert _window_idea(app, move["id"])["move_back"]

    assert _swap_back(app, rec["id"], allow=True)["ok"] is True
    code, q = app.api_move_back({"id": move["id"]})
    assert code == 200 and _drain(q, on_approve=(app, True))[-1]["ok"] is True
    tomorrow_ = _events_on(app, TOMORROW)
    assert ("Intervals 6x800m", "07:00") in tomorrow_ and ("Project meeting", "09:00") in tomorrow_


def test_lock_forgets_the_swaps(story):
    app = story
    _start_demo(app)
    _swap_with_do_it(app)
    assert any(m.get("kind") == "change" for m in app.calendar.undo)
    app.lock()
    _start_demo(app)
    assert app.calendar.undo == []
    assert all("swap_back" not in s for s in app.api_ideas()[1]["suggestions"])


@pytest.mark.parametrize("body", [{"id": "nope"}, {}])
def test_swap_back_needs_a_real_idea(story, body):
    app = story
    _start_demo(app)
    assert app.api_swap_back(body)[0] == 404

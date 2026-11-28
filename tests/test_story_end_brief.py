"""Task 91: the morning brief tells how the story ended.

After Do it / Allow, the brief ends with the newest move you allowed today:
"You slept 5.2 h · moved Team sync 09:00 → 10:00 (you allowed it at 07:12)". Read from the
Agent log in the vault (nothing new stored), built in plain Python, also in /api/phone/ideas.
"""
import datetime as dt
import os
import re

from keystone import action_log, proactive
from test_demo_story import _drain, _start_demo, story  # noqa: F401
from test_phone_link import call

TODAY = dt.date(2026, 11, 27)


def _e(id_, summary, outcome="allowed", tool="move_event", at="2026-11-27T07:12:03"):
    return {"id": id_, "at": at, "tool": tool, "summary": summary, "outcome": outcome}


# ---- the line itself (plain Python)
def test_move_with_old_time():
    line = proactive.story_end([_e(1, "Move ‘Team sync’ to 10:00")], TODAY, {1: "09:00"})
    assert line == "moved Team sync 09:00 → 10:00 (you allowed it at 07:12)"


def test_move_without_old_time_after_lock():
    assert proactive.story_end([_e(1, "Move ‘Team sync’ to 10:00")], TODAY) == \
        "moved Team sync to 10:00 (you allowed it at 07:12)"


def test_newest_only_and_move_back():
    entries = [_e(2, "Move ‘Team sync’ to 09:00", at="2026-11-27T07:20:00"),
               _e(1, "Move ‘Team sync’ to 10:00")]                  # newest first
    assert proactive.story_end(entries, TODAY, {1: "09:00"}) == \
        "moved Team sync back to 09:00 (you allowed it at 07:20)"


def test_refused_yesterday_and_other_tools_add_nothing():
    assert proactive.story_end([_e(1, "Move ‘Team sync’ to 10:00", outcome="refused")], TODAY) is None
    assert proactive.story_end([_e(1, "Move ‘Team sync’ to 10:00", at="2026-11-26T07:12:00")],
                               TODAY) is None
    assert proactive.story_end([_e(1, "Add ‘Run’ at 18:00", tool="add_event")], TODAY) is None
    assert proactive.story_end([_e(1, "x", at="not a date")], TODAY) is None
    assert proactive.story_end(None, TODAY) is None
    # a refused newer entry doesn't hide the allowed one before it
    entries = [_e(2, "Move ‘Team sync’ to 11:00", outcome="refused"), _e(1, "Move ‘Team sync’ to 10:00")]
    assert proactive.story_end(entries, TODAY).startswith("moved Team sync to 10:00")


def test_change_event():
    assert proactive.story_end([_e(1, "Change ‘Intervals 6x800m’", tool="change_event")], TODAY) == \
        "changed Intervals 6x800m (you allowed it at 07:12)"


def test_brief_ends_with_it_instead_of_nothing_to_change():
    h = {"today": {"sleep_hours": 5.2}, "yesterday": {}}
    end = "moved Team sync 09:00 → 10:00 (you allowed it at 07:12)"
    assert proactive.morning_brief(h, [], end) == f"You slept 5.2 h · {end}"
    assert proactive.morning_brief(h, []) == "You slept 5.2 h · nothing to change today"


# ---- on demo data, through the app
def _brief(app):
    code, out = app.api_ideas()
    assert code == 200
    return out["brief"]


def _move_idea(app):
    return next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")


ALLOWED = r"\(you allowed it at \d\d:\d\d\)$"


def test_do_it_then_brief_names_the_move_and_the_time(story):
    app = story
    _start_demo(app)
    code, q = app.api_do({"id": _move_idea(app)["id"]})
    assert code == 200 and _drain(q)[-1]["ok"] is True
    brief = _brief(app)
    assert brief.startswith("You slept 5.2 h")
    assert "moved Project meeting 09:00 → 10:00 (you allowed it at " in brief
    assert re.search(ALLOWED, brief) and "nothing to change today" not in brief


def test_phone_ideas_has_the_same_brief(story, tmp):
    app = story
    _start_demo(app)
    code, q = app.api_do({"id": _move_idea(app)["id"]})
    assert code == 200 and _drain(q)[-1]["ok"] is True
    app.phone.ensure_cert()
    app.phone_link.workdir = os.path.join(tmp, "phone")
    os.makedirs(app.phone_link.workdir)
    port = app.phone_link.start("127.0.0.1", 0)
    token = app.phone.redeem(app.phone.offer(host="127.0.0.1", port=port)["code"])
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200 and "moved Project meeting 09:00 → 10:00" in out["brief"]
    assert out["brief"] == app.api_ideas()[1]["brief"]


def test_dont_allow_leaves_the_brief_as_it_was(story):
    app = story
    _start_demo(app)
    before = _brief(app)
    code, q = app.api_chat({"text": "Move my 09:00 meeting tomorrow to 10:00.", "agent": True})
    assert code == 200
    _drain(q, on_approve=(app, False))
    assert action_log.entries(app.vault)[0]["outcome"] == "refused"
    assert _brief(app) == before and "allowed" not in before


def test_move_back_says_moved_back(story):
    app = story
    _start_demo(app)
    move = _move_idea(app)
    code, q = app.api_do({"id": move["id"]})
    assert code == 200 and _drain(q)[-1]["ok"] is True
    code, q = app.api_move_back({"id": move["id"]})
    assert code == 200
    assert _drain(q, on_approve=(app, True))[-1]["ok"] is True
    brief = _brief(app)
    assert "moved Project meeting back to 09:00 (you allowed it at " in brief


def test_entry_from_yesterday_is_ignored(story):
    app = story
    _start_demo(app)
    before = _brief(app)
    yday = dt.datetime.combine(proactive._now().date() - dt.timedelta(days=1), dt.time(7, 12))
    action_log.record(app.vault, "move_event", "Move ‘Project meeting’ to 10:00", "allowed", yday)
    assert _brief(app) == before

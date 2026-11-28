"""Task 58: a short night also offers to move tomorrow's first early meeting one hour later."""
import datetime as dt

from keystone import proactive

NOW = dt.datetime(2026, 11, 24, 7, 0)


def _ev(title, start, minutes=60):
    s = dt.datetime.fromisoformat(start)
    return {"uid": f"{title}@keystone", "title": title, "start": s,
            "end": s + dt.timedelta(minutes=minutes)}


def _idea(week, sleep=5.2):
    return proactive.short_sleep_tomorrow_issue(week, NOW, sleep)


def test_moves_tomorrows_first_meeting_one_hour_later():
    week = [_ev("Intervals 6x800m", "2026-11-25T07:00"), _ev("Project meeting", "2026-11-25T09:00")]
    i = _idea(week)
    assert i["kind"] == "short_sleep_tomorrow"
    assert i["fact"] == "You slept 5.2 h and 'Project meeting' is at 09:00 tomorrow. Move it to 10:00?"
    assert i["tool"] == {"name": "move_event", "arguments": {
        "title_or_id": "Project meeting@keystone", "new_start": "2026-11-25T10:00"}}


def test_clash_at_the_new_time_offers_the_next_free_time():
    # task 89: +1 h (10:00-11:00) clashes with the dentist, so the idea offers 11:00
    week = [_ev("Project meeting", "2026-11-25T09:00"), _ev("Dentist", "2026-11-25T10:30", 30)]
    assert _idea(week)["tool"]["arguments"]["new_start"] == "2026-11-25T11:00"
    # touching end to start is not a clash
    assert _idea([_ev("Project meeting", "2026-11-25T09:00"), _ev("Lab", "2026-11-25T11:00")])


def test_quiet_when_slept_enough_or_meeting_is_late_or_not_tomorrow():
    week = [_ev("Project meeting", "2026-11-25T09:00")]
    assert _idea(week, sleep=7.5) is None
    assert _idea(week, sleep=None) is None
    assert _idea([_ev("Project meeting", "2026-11-25T10:00")]) is None
    assert _idea([_ev("Project meeting", "2026-11-26T09:00")]) is None   # the day after


def test_first_meeting_counts_not_training_or_own_blocks():
    week = [_ev("Focus: essay", "2026-11-25T08:00"), _ev("Gym", "2026-11-25T06:30"),
            _ev("Standup", "2026-11-25T11:00")]
    assert _idea(week) is None            # first real meeting is at 11:00: not early


def test_shows_up_in_find_issues_with_todays_rule():
    week = [_ev("Standup", "2026-11-24T08:00", 30), _ev("Project meeting", "2026-11-25T09:00")]
    found = proactive.find_issues(5.0, week[:1], NOW, week)
    assert [f["kind"] for f in found] == ["short_sleep", "short_sleep_tomorrow"]


# ---------------- task 89: next free time when +1 h is taken

def test_plus_one_hour_free_is_unchanged():
    i = _idea([_ev("Project meeting", "2026-11-25T09:00"), _ev("Lunch", "2026-11-25T12:00")])
    assert i["tool"]["arguments"]["new_start"] == "2026-11-25T10:00"
    assert i["why"].endswith("10:00 is free") and "taken" not in i["why"]


def test_plus_one_hour_taken_offers_half_past_and_why_names_both():
    week = [_ev("Project meeting", "2026-11-25T09:00"), _ev("Lab", "2026-11-25T10:00", 30)]
    i = _idea(week)
    assert i["fact"].endswith("Move it to 10:30?")
    assert i["why"].endswith("10:00 taken by 'Lab' · 10:30 is free")
    assert i["change"] == "move Project meeting 09:00 → 10:30"
    assert i["tool"]["arguments"] == {"title_or_id": "Project meeting@keystone",
                                      "new_start": "2026-11-25T10:30"}


def test_whole_morning_full_means_no_idea():
    week = [_ev("Project meeting", "2026-11-25T09:00"), _ev("Lab", "2026-11-25T10:00", 90),
            _ev("Seminar", "2026-11-25T11:30", 60)]
    assert _idea(week) is None
    # the meeting must end by 12:00: 11:00-12:00 fits, 11:30-12:30 does not
    assert _idea([_ev("Project meeting", "2026-11-25T09:00"),
                  _ev("Lab", "2026-11-25T10:00", 60)])["tool"]["arguments"]["new_start"] \
        == "2026-11-25T11:00"
    assert _idea([_ev("Project meeting", "2026-11-25T09:00"),
                  _ev("Lab", "2026-11-25T10:00", 90)]) is None


def test_training_or_own_block_at_plus_one_hour_counts_as_taken():
    week = [_ev("Project meeting", "2026-11-25T09:00"), _ev("Intervals 6x800m", "2026-11-25T10:00")]
    i = _idea(week)
    assert i["tool"]["arguments"]["new_start"] == "2026-11-25T11:00"
    assert "10:00 taken by 'Intervals 6x800m'" in i["why"]
    week = [_ev("Project meeting", "2026-11-25T09:00"), _ev("Focus: essay", "2026-11-25T10:00", 90)]
    assert _idea(week) is None            # focus 10:00-11:30, then 11:30-12:30 is past 12:00

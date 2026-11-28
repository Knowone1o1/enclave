import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from keystone import proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 7, 30)      # a Tuesday morning
TODAY = NOW.date()


def _setup(tmp, sleep=None, events=(), busy_evening=True):
    """busy_evening adds an evening event so the dinner rule stays quiet in tests about other rules."""
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    if busy_evening:
        events = list(events) + [("Evening class", "2026-11-24T19:00", 60)]
    if sleep is not None:
        v.add(json.dumps({"date": TODAY.isoformat(), "sleep_hours": sleep, "steps": 4000}), kind="health")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    for title, start, mins in events:
        cal.add_event(title, start, mins)
    return v, cal


def _uid(cal, title):
    return next(e["UID"] for e in cal._events() if e["SUMMARY"] == title)


def test_short_sleep_and_early_meeting(tmp):
    v, cal = _setup(tmp, sleep=5.2, events=[("Standup", "2026-11-24T09:00", 30)])
    out = proactive.run_check(v, cal, MockLLM([{"content": "Rough night - push Standup to 10:00?",
                                                "tool_calls": []}]), "fast", now=NOW)
    assert len(out) == 1
    s = out[0]
    assert s["kind"] == "short_sleep" and s["text"] == "Rough night - push Standup to 10:00?"
    assert s["tool"] == {"name": "move_event",
                         "arguments": {"title_or_id": _uid(cal, "Standup"), "new_start": "2026-11-24T10:00"}}


def test_enough_sleep_or_late_meeting_is_quiet(tmp):
    v, cal = _setup(tmp, sleep=7.5, events=[("Standup", "2026-11-24T09:00", 30)])
    llm = MockLLM([])
    assert proactive.run_check(v, cal, llm, "fast", now=NOW) == []
    assert llm.calls == []                              # no model call when nothing stands out
    assert proactive.find_issues(5.0, [], NOW) == []                # no meetings to move, no late work


def test_sleep_from_yesterday_counts_and_bad_rows_are_skipped(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1")
    v.add("not json", kind="health")
    v.add(json.dumps({"date": (TODAY - dt.timedelta(days=1)).isoformat(), "sleep_hours": 5.5}), kind="health")
    v.add(json.dumps({"date": "2026-01-01", "sleep_hours": 3}), kind="health")
    assert proactive.latest_sleep(v, TODAY) == 5.5
    assert proactive.latest_sleep(v, TODAY + dt.timedelta(days=5)) is None


def test_clash(tmp):
    v, cal = _setup(tmp, events=[("Lecture", "2026-11-24T11:00", 90), ("Dentist", "2026-11-24T12:00", 30)])
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW)
    assert [s["kind"] for s in out] == ["clash"]
    assert out[0]["tool"]["arguments"] == {"title_or_id": _uid(cal, "Dentist"), "new_start": "2026-11-24T12:30"}


def test_deadline_gets_focus_block(tmp):
    v, cal = _setup(tmp, events=[("Thesis deadline", "2026-11-24T17:00", 15)])
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW)
    assert out[0]["kind"] == "deadline"
    assert out[0]["tool"] == {"name": "add_event", "arguments": {
        "title": "Focus: Thesis deadline", "start": "2026-11-24T16:00", "duration_minutes": 60}}


def test_other_days_and_past_events_ignored(tmp):
    v, cal = _setup(tmp, sleep=4, events=[("Tomorrow standup", "2026-11-25T08:00", 30),
                                          ("Gym", "2026-11-24T06:00", 60)])
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW)
    # today's short-sleep rule ignores both; only task 58's "tomorrow" idea picks up the standup
    assert [s["kind"] for s in out] == ["short_sleep_tomorrow"]


def test_at_most_three_and_fallback_wording(tmp):
    evs = [("Submit essay", f"2026-11-24T{h}:00", 15) for h in (12, 14, 16, 18)]
    v, cal = _setup(tmp, events=evs)

    class Broken(MockLLM):
        def chat(self, *a, **k):
            raise ConnectionError("model down")
    out = proactive.run_check(v, cal, Broken([]), "fast", now=NOW)
    assert len(out) == 3
    assert out[0]["text"].startswith("'Submit essay' is today at 12:00")   # plain fact used


def test_wording_prompt_is_fixed_and_short():
    llm = MockLLM([{"content": "Line one\nextra", "tool_calls": []}, {"content": "", "tool_calls": []}])
    assert proactive.word(llm, "fast", "fact A") == "Line one"
    assert proactive.word(llm, "fast", "fact B") == "fact B"           # empty reply -> plain fact
    a, b = (c["messages"][0]["content"] for c in llm.calls)
    assert a == b == proactive.WORDING_SYSTEM
    assert all(c["tools"] is None for c in llm.calls)


def test_suggestions_endpoint(tmp, monkeypatch):
    import threading, urllib.request, urllib.error
    from http.server import ThreadingHTTPServer
    import keystone.web as web

    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def get(token=app.token):
        req = urllib.request.Request(f"http://{app.host}/api/suggestions", headers={"X-Enclave-Token": token})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    app.vault = None
    try:
        for token, code in (("wrong", 403), (app.token, 409)):     # bad token; then locked
            with pytest.raises(urllib.error.HTTPError) as e:
                get(token)
            assert e.value.code == code

        v, cal = _setup(tmp)
        app.vault, app.calendar = v, cal
        app.llm = app.key_llm = MockLLM([])        # unlock sets both (laptop model)
        monkeypatch.setattr(proactive, "find_issues", lambda *a: [
            {"kind": "short_sleep", "fact": "Move Standup?", "tool": {"name": "move_event", "arguments": {}}}])
        app.check()
        app.ready = True
        body = get()
        assert body["ready"] is True and len(body["suggestions"]) == 1
        assert body["suggestions"][0]["text"] == "ok"                 # MockLLM's default reply
        assert body["suggestions"][0]["tool"]["name"] == "move_event"

        app.calendar = None                                          # broken input never crashes
        app.check()
        assert app.suggestions == []
    finally:
        srv.shutdown()
        if app.vault:
            app.vault.close()      # Handler.app keeps app alive, so close it ourselves (Windows)


def test_unlock_imports_inbox_before_check(tmp, monkeypatch):
    """A sleep file dropped in data/inbox/ shows up in the very first suggestions."""
    import threading, time, urllib.request
    from http.server import ThreadingHTTPServer
    import keystone.web as web

    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(proactive, "_now", lambda: NOW)
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    with open(os.path.join(inbox, "sleep.csv"), "w") as fh:
        fh.write(f"date,metric,value\n{TODAY.isoformat()},sleep_hours,5.0\n")
    cal = CalendarTools(os.path.join(tmp, "calendar.ics"))
    cal.add_event("Standup", "2026-11-24T09:00", 30)
    cal.add_event("Evening class", "2026-11-24T19:00", 60)      # keeps the dinner rule quiet

    mock = MockLLM([{"content": "", "tool_calls": []}, {"content": "", "tool_calls": []},   # warmup
                    {"content": "Short night - move Standup to 10:00?", "tool_calls": []}])
    monkeypatch.setattr(web, "make_backend", lambda cfg: mock)
    app = web.App({"models": {"fast": "mock", "smart": "mock", "vision": "mock"},
                   "files_root": os.path.join(tmp, "files")})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        app.unlock("1234", None)
        for _ in range(100):
            if app.ready:
                break
            time.sleep(0.05)
        req = urllib.request.Request(f"http://{app.host}/api/suggestions",
                                     headers={"X-Enclave-Token": app.token})
        with urllib.request.urlopen(req, timeout=5) as r:
            body = json.loads(r.read())
        assert body["ready"] is True
        assert [s["kind"] for s in body["suggestions"]] == ["short_sleep"]
        assert body["suggestions"][0]["text"] == "Short night - move Standup to 10:00?"
        assert body["suggestions"][0]["tool"]["arguments"]["new_start"] == "2026-11-24T10:00"
        assert os.listdir(inbox) == []                       # raw file deleted after import
    finally:
        srv.shutdown()
        if app.vault:
            app.vault.close()


# ---------------- task 4b: focus block + dinner plan
def test_focus_block_for_deadline_later_this_week(tmp):
    # task 32: the work-blocks card (3 x 90 min, one per day) replaces the single 2-h focus card
    v, cal = _setup(tmp, events=[("Lecture", "2026-11-24T08:00", 120),
                                 ("Lab", "2026-11-24T10:30", 60),
                                 ("Essay deadline", "2026-11-27T12:00", 15)])
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW)
    assert [s["kind"] for s in out] == ["work_blocks"]
    # 08:00-10:00 lecture, 10:00-10:30 too short, 10:30-11:30 lab -> first 90-min gap at 11:30
    assert [e["start"] for e in out[0]["tool"]["arguments"]["events"]] == [
        "2026-11-24T11:30", "2026-11-25T08:00", "2026-11-26T08:00"]
    assert "ask" not in out[0]


def test_focus_block_needs_free_time_and_a_deadline_this_week(tmp):
    full = [("Workshop", "2026-11-24T08:00", 13 * 60), ("Workshop 2", "2026-11-25T08:00", 13 * 60),
            ("Workshop 3", "2026-11-26T08:00", 13 * 60), ("Workshop 4", "2026-11-27T08:00", 4 * 60)]
    v, cal = _setup(tmp, events=full + [("Essay deadline", "2026-11-27T12:00", 15)], busy_evening=False)
    assert proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW) == []
    v.close()
    other = os.path.join(tmp, "b")
    os.makedirs(other)
    v, cal = _setup(other, events=[("Essay deadline", "2026-12-05T12:00", 15)])     # 11 days away
    assert proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW) == []
    # three focus blocks already planned before it -> no card
    for day in ("24", "25"):
        cal.add_event("Focus: Essay", f"2026-11-{day}T13:00", 90)
    cal.add_event("Focus: Essay", "2026-11-24T15:00", 90)
    cal.add_event("Essay deadline", "2026-11-26T12:00", 15)
    assert proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW) == []


def test_free_block_rounds_up_and_respects_day_end():
    at = dt.datetime(2026, 11, 24, 9, 10)
    assert proactive._free_block([], at, 120) == dt.datetime(2026, 11, 24, 9, 30)
    assert proactive._free_block([], dt.datetime(2026, 11, 24, 19, 5), 120) is None   # 19:30+2h > 21:00


def test_max_three_most_urgent_first():
    ev = lambda t, h, m=0, mins=60: {"uid": t, "title": t, "start": NOW.replace(hour=h, minute=m),
                                     "end": NOW.replace(hour=h, minute=m) + dt.timedelta(minutes=mins)}
    today = [ev("Standup", 9), ev("Lecture", 11, mins=90), ev("Dentist", 12), ev("Submit form", 15, mins=15)]
    week = today + [{"uid": "e", "title": "Essay deadline", "start": NOW + dt.timedelta(days=2),
                     "end": NOW + dt.timedelta(days=2, hours=1)}]
    found = proactive.find_issues(5.0, today, NOW, week, ["vegetarian"])
    # short sleep + clash + deadline today; focus is dropped
    assert [f["kind"] for f in found] == ["short_sleep", "clash", "deadline"]
    calm = [ev("Lecture", 13)]
    found = proactive.find_issues(8.0, calm, NOW, calm + week[-1:], None)
    assert [f["kind"] for f in found] == ["work_blocks"]         # task 32: replaces "focus"


# ---------------- prep reminder (task 4c)
def _notes(tmp, names):
    root = os.path.join(tmp, "files")
    for n in names:
        p = os.path.join(root, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write("notes")
    return root


def test_prep_reminder_when_meeting_soon_matches_a_file(tmp):
    root = _notes(tmp, ["school/Biology project.md", "Meeting notes.txt", "photo biology.jpg",
                        ".hidden/biology.md"])
    v, cal = _setup(tmp, events=[("Biology project meeting", "2026-11-24T09:00", 60)])
    llm = MockLLM([])
    out = proactive.run_check(v, cal, llm, "fast", now=NOW, files_root=root)
    assert [s["kind"] for s in out] == ["prep"]
    assert out[0]["tool"] == {"name": "read_file", "arguments": {"path": "school/Biology project.md"}}
    fact = llm.calls[0]["messages"][-1]["content"]        # what the model was asked to word
    assert "Biology project meeting" in fact and "09:00" in fact


def test_prep_quiet_without_match_or_when_meeting_far_away(tmp):
    root = _notes(tmp, ["Meeting notes.txt", "Shopping list.md"])
    files = proactive.note_files(root)
    soon = [{"uid": "1", "title": "Weekly sync with Anna", "start": NOW + dt.timedelta(hours=1),
             "end": NOW + dt.timedelta(hours=2)}]
    busy = [{"uid": "e", "title": "Evening class", "start": NOW.replace(hour=19),
             "end": NOW.replace(hour=20)}]
    assert proactive.find_issues(None, soon + busy, NOW, None, None, files) == []   # no match
    files = proactive.note_files(_notes(tmp, ["Anna 1-1.md"]))
    far = [dict(soon[0], start=NOW + dt.timedelta(hours=3), end=NOW + dt.timedelta(hours=4))]
    assert proactive.find_issues(None, far + busy, NOW, None, None, files) == []    # too far away
    found = proactive.find_issues(None, soon + busy, NOW, None, None, files)
    assert [f["kind"] for f in found] == ["prep"] and found[0]["tool"]["arguments"]["path"] == "Anna 1-1.md"


def test_note_files_lists_names_only_and_handles_missing_folder(tmp):
    assert proactive.note_files(None) == [] and proactive.note_files(os.path.join(tmp, "nope")) == []
    root = _notes(tmp, ["a.md", "b.pdf", "sub/c.txt"])
    assert proactive.note_files(root) == ["a.md", "sub/c.txt"]
    assert proactive.match_note("Chemistry exam prep", ["chem.md", "Chemistry exam.md",
                                                       "Exam timetable.md"]) == "Chemistry exam.md"


# ---------------- recovery (task 4d)
def _health(tmp, yesterday, today):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    for day, d in ((TODAY - dt.timedelta(days=1), yesterday), (TODAY, today)):
        if d is not None:
            v.add(json.dumps(dict(d, date=day.isoformat())), kind="health")
    v.add("not json", kind="health")
    return v


def test_recovery_after_hard_workout_and_short_sleep_or_low_body_battery(tmp):
    v = _health(tmp, {"vigorous_min": 48}, {"sleep_hours": 5.4, "body_battery_high": 38})
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Evening class", "2026-11-24T19:00", 60)
    out = proactive.run_check(v, cal, MockLLM([]), "fast", now=NOW)
    assert [s["kind"] for s in out] == ["recovery"]
    # no training planned -> Do it adds an easy target tomorrow (still needs approval)
    assert out[0]["tool"] == {"name": "add_event", "arguments": {
        "title": "Easy run 30 min (recovery)", "start": "2026-11-25T08:00", "duration_minutes": 30}}
    assert "48 vigorous minutes" in out[0]["ask"] and "5.4 h" in out[0]["ask"]
    assert "no medical advice" in out[0]["ask"]
    only_bb = proactive.recovery_issue({"yesterday": {"vigorous_min": 30},
                                        "today": {"sleep_hours": 8, "body_battery_high": 40}})
    assert only_bb and "Body Battery only reached 40" in only_bb["fact"]


def test_recovery_quiet_without_hard_workout_or_when_rested():
    rested = {"sleep_hours": 8.0, "body_battery_high": 85}
    tired = {"sleep_hours": 5.0}
    assert proactive.recovery_issue({"yesterday": {"vigorous_min": 60}, "today": rested}) is None
    assert proactive.recovery_issue({"yesterday": {"vigorous_min": 20}, "today": tired}) is None
    assert proactive.recovery_issue({"yesterday": {}, "today": tired}) is None
    assert proactive.recovery_issue({"yesterday": {"vigorous_min": 60}, "today": {}}) is None
    assert proactive.recovery_issue(None) is None
    # comes after short sleep / clash, before focus and dinner
    found = proactive.find_issues(8.0, [], NOW, None, None, None,
                                  {"yesterday": {"vigorous_min": 45}, "today": tired})
    assert [f["kind"] for f in found] == ["recovery"]


def test_recovery_lowers_planned_training(tmp):
    v = _health(tmp, {"vigorous_min": 48}, {"sleep_hours": 5.2, "body_battery_high": 38})
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Intervals 6x800m", "2026-11-25T07:00", 75)      # tomorrow
    cal.add_event("Easy jog", "2026-11-24T18:00", 30)              # already easy -> ignored
    out = proactive.run_check(v, cal, MockLLM([{"content": "Hard week - take it easy.",
                                                "tool_calls": []}]), "fast", now=NOW)
    rec = [s for s in out if s["kind"] == "recovery"][0]
    assert rec["tool"]["name"] == "change_event"
    assert rec["tool"]["arguments"]["new_title"] == "Easy run 30 min (was: Intervals 6x800m)"
    assert rec["tool"]["arguments"]["duration_minutes"] == 30
    assert "tomorrow's 'Intervals 6x800m' at 07:00" in rec["text"]   # model dropped the numbers -> plain text
    msg = cal.change_event(**rec["tool"]["arguments"])
    assert "renamed" in msg and "30 min" in msg
    ev = [e for e in proactive.events_between(cal, NOW.date(), NOW.date() + __import__("datetime").timedelta(days=1))
          if e["title"].startswith("Easy run")][0]
    assert (ev["end"] - ev["start"]).total_seconds() == 1800 and ev["start"].hour == 7


def test_change_event_tool_needs_approval(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    t = [x for x in cal.tools() if x.name == "change_event"][0]
    assert t.needs_approval and not t.never_auto


def test_recovery_ignores_work_events_that_look_like_training(tmp):
    """Review on #32: generic words ("session", "training", "track", "dry run") are not sport."""
    v = _health(tmp, {"vigorous_min": 48}, {"sleep_hours": 5.2, "body_battery_high": 38})
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    for i, title in enumerate(["Sprint planning session", "First aid training",
                               "Dry run of the presentation", "Track review", "Run-through with Sam"]):
        cal.add_event(title, f"2026-11-25T{9 + i:02d}:00", 60)
    out = proactive.run_check(v, cal, MockLLM([{"content": "Take it easy.", "tool_calls": []}]),
                              "fast", now=NOW)
    rec = [s for s in out if s["kind"] == "recovery"][0]
    assert rec["tool"]["name"] == "add_event"          # the easy-run fallback, no meeting renamed
    for title in ["Morning run", "Long run Sunday", "Swim 2k", "Gym", "Intervals 6x800m"]:
        assert proactive.TRAINING_WORDS.search(title), title


def test_change_event_title_stays_on_one_line(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Gym\r\nDTSTART:20300101T000000", "2026-11-25T07:00", 60)
    cal.change_event("Gym DTSTART:20300101T000000", new_title="Easy\r\nDTSTART:20300101T000000")
    data = open(os.path.join(tmp, "c.ics")).read()
    lines = data.splitlines()
    assert sum(ln.startswith("DTSTART") for ln in lines) == 1
    assert "SUMMARY:Easy DTSTART:20300101T000000" in lines


def test_change_event_says_when_length_cannot_change(tmp):
    path = os.path.join(tmp, "c.ics")
    with open(path, "w") as fh:
        fh.write("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x1\r\nDTSTART:20261125T070000\r\n"
                 "DURATION:PT1H\r\nSUMMARY:Gym\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    msg = CalendarTools(path).change_event("Gym", duration_minutes=30)
    assert "now 30 min" not in msg and "length not changed" in msg


def _recovery(tmp, events):
    v = _health(tmp, {"vigorous_min": 48}, {"sleep_hours": 5.2, "body_battery_high": 38})
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    for title, start, mins in events:
        cal.add_event(title, start, mins)
    out = proactive.run_check(v, cal, MockLLM([{"content": "Take it easy.", "tool_calls": []}] * 5),
                              "fast", now=NOW)
    return [s for s in out if s["kind"] == "recovery"][0]


def test_recovery_easy_run_already_planned_offers_nothing_new(tmp):
    """Sam's demo: Do it kept adding 'Easy run 30 min (recovery)' (4 copies)."""
    rec = _recovery(tmp, [("Easy run 30 min (recovery)", "2026-11-25T08:00", 30)])
    assert "tool" not in rec                                   # no Do it -> no second copy
    assert "already" in rec["text"] or "planned" in rec["text"]


def test_recovery_hard_and_easy_same_day_offers_to_cancel_the_hard_one(tmp):
    rec = _recovery(tmp, [("Easy run 30 min (recovery)", "2026-11-25T08:00", 30),
                          ("Intervals 6x800m", "2026-11-25T07:00", 60)])
    assert rec["tool"]["name"] == "delete_event"               # sensitive: still asks (+ PIN)
    assert "Cancel 'Intervals 6x800m'" in rec["text"]


def test_add_event_skips_exact_duplicate(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Easy run 30 min (recovery)", "2026-11-25T08:00", 30)
    msg = cal.add_event("easy run 30 min (recovery)", "2026-11-25T08:00", 30)
    assert "already" in msg and len(cal._events()) == 1
    cal.add_event("Easy run 30 min (recovery)", "2026-11-26T08:00", 30)   # other day is fine
    assert len(cal._events()) == 2

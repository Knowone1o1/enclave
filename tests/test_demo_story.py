"""Task 56: the whole demo story in one test, on demo data, through `App`.

    Start demo (PIN 1234) -> the check shows the recovery idea -> "Do it" -> tomorrow's
    intervals become an easy run. "Move my 09:00 meeting" in agent mode -> the Allow card
    lists the move -> Allow -> the meeting is at 10:00 (Don't allow -> nothing changes).
    The rule "if I sleep under 6h, block my first hour" -> unlock -> exactly one "Slow start"
    event and one "Done for you" line, in the window and on /api/phone/ideas.
    Task 75: Do it moves the meeting -> one Agent log entry; Move back + Allow -> 09:00 and a
    second entry; a chat stopped while its Allow card waits -> nothing changes, a `refused` entry,
    the next chat works; lock -> the undo list is gone and no new file in the demo folder.
    Task 90: the morning brief names the sleep and the move; a 6.3 h night counts once
    Settings say "under 6.5 h"; with +1 h taken the idea offers the next free time.

No real model (a scripted fake), no network, and the real vault is never touched.
"""
import datetime as dt
import os
import time

import pytest

import keystone.web as web
from keystone import action_log, demo, health, proactive, rules
from keystone.llm import MockLLM

from test_phone_link import call

# Today at 07:00: before the 08:00 "Slow start" slot and before the 14:00 clash.
# The demo's dates are relative to this clock, and the rules use the same one.
NOW = dt.datetime.combine(dt.date.today(), dt.time(7, 0))
TOMORROW = NOW.date() + dt.timedelta(days=1)
ASK_MOVE = "Move my 09:00 meeting tomorrow to 10:00."


class StoryLLM(MockLLM):
    """Stands in for the model. With tools and the user's move request last, it asks for
    move_event once; after the tool result it closes with one sentence. Everything else
    (warmup, idea wording, the memory step) gets an empty reply, so Enclave's own plain
    sentences are used."""

    def chat(self, model, messages, tools=None, max_tokens=None, on_token=None):
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        last = messages[-1] if messages else {}
        if tools and last.get("role") == "user" and ASK_MOVE in str(last.get("content")):
            return {"content": "", "tool_calls": [{"name": "move_event", "arguments": {
                "title_or_id": "Project meeting", "new_start": f"{TOMORROW}T10:00"}}]}
        if tools and last.get("role") == "tool":
            return {"content": "Done: your meeting is at 10:00.", "tool_calls": []}
        return {"content": "", "tool_calls": []}


@pytest.fixture
def story(tmp, monkeypatch):
    real = os.path.join(tmp, "data")
    os.makedirs(real)
    web.Vault(os.path.join(real, "vault.db"), "9999").close()     # the user's real vault
    with open(os.path.join(real, "vault.db"), "rb") as fh:
        before = fh.read()
    monkeypatch.setattr(web, "HOME", real)
    monkeypatch.setenv("KEYSTONE_DEMO_HOME", os.path.join(tmp, "demo"))
    monkeypatch.setattr(proactive, "_now", lambda: NOW)
    monkeypatch.setattr(web, "make_backend", lambda cfg: StoryLLM([]))
    app = web.App({"models": {"fast": "mock", "smart": "mock", "vision": "mock"},
                   "files_root": os.path.join(tmp, "my-files"), "check_minutes": 0})
    try:
        yield app
    finally:
        app.lock()
        app.phone_link.stop()
        # the real vault is byte-for-byte the same and nothing new appeared next to it
        with open(os.path.join(real, "vault.db"), "rb") as fh:
            assert fh.read() == before
        assert sorted(os.listdir(real)) == ["vault.db"]
        assert not os.path.exists(os.path.join(tmp, "my-files"))


def _ready(app, secs=10):
    end = time.monotonic() + secs
    while not app.ready and time.monotonic() < end:
        time.sleep(0.02)
    assert app.ready, "the warmup (check + rules) didn't finish"
    with app.busy:                     # the tidy-up thread may still hold it for a moment
        pass


def _start_demo(app):
    app.start_demo()
    _ready(app)
    assert app.state()["demo"] is True and app.vault.path.endswith(os.path.join("demo", "vault.db"))


def _drain(q, on_approve=None):
    """Read a streamed answer; answer approval cards through api_approve, like the window."""
    events = []
    while True:
        ev = q.get(timeout=10)
        if ev is None:
            return events
        events.append(ev)
        if ev["type"] == "approve":
            assert on_approve is not None, "nothing should ask for approval here"
            code, _ = on_approve[0].api_approve({"id": ev["id"], "ok": on_approve[1]})
            assert code == 200


def _events_on(app, day):
    return [(e["title"], f"{e['start']:%H:%M}") for e in proactive.events_between(app.calendar, day, day)]


def _ask_move(app, allow):
    code, q = app.api_chat({"text": ASK_MOVE, "agent": True})
    assert code == 200
    events = _drain(q, on_approve=(app, allow))
    [card] = [e for e in events if e["type"] == "approve"]
    assert card["tool"] == "move_event" and card.get("label", "").startswith("Project meeting")
    assert card["args"]["new_start"] == f"{TOMORROW}T10:00"
    assert any(e["type"] == "done" for e in events)
    return events


def test_the_whole_demo_story(story):
    app = story
    t0 = time.perf_counter()

    # 1. demo reset + unlock with 1234: the recovery idea (and the clash) are there
    _start_demo(app)
    ideas = {s["kind"]: s for s in app.shown_ideas()}
    assert "recovery" in ideas and "clash" in ideas
    rec = ideas["recovery"]
    assert "5.2 h" in rec["text"] and rec["tool"]["name"] == "change_event"

    # 2. "Do it" on the recovery idea: pressing it is the OK, no second card
    code, q = app.api_do({"id": rec["id"]})
    assert code == 200
    [done] = _drain(q)
    assert done["type"] == "done" and done["ok"] is True
    assert next(s for s in app.suggestions if s["id"] == rec["id"])["done"]
    tomorrow = _events_on(app, TOMORROW)
    assert ("Intervals 6x800m", "07:00") not in tomorrow and len(tomorrow) == 2
    assert app.api_do({"id": rec["id"]})[0] == 409                # no second "Do it"

    # 3. "move my meeting": the Allow card lists the move -> Allow -> it's at 10:00
    _ask_move(app, allow=True)
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    assert ("Project meeting", "09:00") not in _events_on(app, TOMORROW)

    # 4. the same with Don't allow on a fresh demo: the calendar is unchanged
    _start_demo(app)
    with open(app.calendar.path, encoding="utf-8") as fh:
        cal_before = fh.read()
    events = _ask_move(app, allow=False)
    with open(app.calendar.path, encoding="utf-8") as fh:
        assert fh.read() == cal_before
    assert not any(a.get("result", "").startswith("Moved")
                   for e in events if e["type"] == "done" for a in e["actions"])

    assert time.perf_counter() - t0 < 5


def test_sleep_rule_runs_once_on_unlock_and_shows_on_the_phone(story, tmp):
    app = story
    _start_demo(app)
    assert app.done_for_you() == []
    rules.save_rule(app.vault, rules.parse_rule("if I sleep under 6h, block my first hour", NOW),
                    app.calendar.tools())

    for _ in range(2):                                     # unlock twice: it still runs once
        app.lock()
        app.unlock(demo.DEMO_PIN, None)
        _ready(app)
        today = _events_on(app, NOW.date())
        assert [e for e in today if e[0] == "Slow start"] == [("Slow start", "08:00")]
        [line] = app.done_for_you()
        assert line["line"] == 'Blocked 08:00–09:00 ("Slow start") because you slept 5.2 h.'
        code, body = app.api_ideas()
        assert code == 200 and [d["line"] for d in body["done_for_you"]] == [line["line"]]

    # the phone's "For you" shows the same single line (paired over the local link)
    app.phone.ensure_cert()
    app.phone_link.workdir = os.path.join(tmp, "phone")
    os.makedirs(app.phone_link.workdir)
    port = app.phone_link.start("127.0.0.1", 0)
    token = app.phone.redeem(app.phone.offer(host="127.0.0.1", port=port)["code"])
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200 and len(out["done_for_you"]) == 1
    assert "because you slept 5.2 h" in out["done_for_you"][0]["line"]
    assert "recovery" in [s["kind"] for s in out["suggestions"]]


def test_short_night_moves_tomorrows_early_meeting(story):
    """Task 58: after the demo's 5.2 h night, an idea offers to move tomorrow's 09:00 meeting
    (not the 07:00 intervals: training isn't a meeting). Do it is the OK: no Allow card."""
    app = story
    _start_demo(app)
    ideas = {s["kind"]: s for s in app.shown_ideas()}
    assert "recovery" in ideas and "clash" in ideas           # the story's ideas are still there
    move = ideas["short_sleep_tomorrow"]
    assert "5.2 h" in move["text"] and "09:00" in move["text"] and "10:00" in move["text"]
    assert move["tool"]["name"] == "move_event"
    assert move["tool"]["arguments"]["new_start"] == f"{TOMORROW}T10:00"

    code, q = app.api_do({"id": move["id"]})
    assert code == 200
    [done] = _drain(q)                                        # no approval card in between
    assert done["type"] == "done" and done["ok"] is True
    tomorrow = _events_on(app, TOMORROW)
    assert ("Project meeting", "10:00") in tomorrow and ("Project meeting", "09:00") not in tomorrow
    assert ("Intervals 6x800m", "07:00") in tomorrow           # the training stays put


# ---- task 75: the steps added since (Move back 68, Agent log 70, Stop 71)
def _all_files(folder):
    return sorted(os.path.relpath(os.path.join(d, f), folder)
                  for d, _, names in os.walk(folder) for f in names)


def _log(app):
    return [(e["outcome"], e["summary"]) for e in action_log.entries(app.vault)]


def test_story_move_back_agent_log_stop_and_lock(story):
    app = story
    t0 = time.perf_counter()
    _start_demo(app)
    demo_dir = os.path.dirname(app.vault.path)
    files_before = _all_files(demo_dir)
    assert _log(app) == []

    # 1. Do it on the short-night idea moves the meeting to 10:00 -> one Agent log entry
    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    code, q = app.api_do({"id": move["id"]})
    assert code == 200
    [done] = _drain(q)
    assert done["ok"] is True
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    assert _log(app) == [("allowed", "Move ‘Project meeting’ to 10:00")]

    # 2. Move back + Allow -> back at 09:00, a second entry (newest first)
    code, out = app.api_ideas()
    idea = next(s for s in out["suggestions"] if s["id"] == move["id"])
    assert idea["move_back"] == "Move 'Project meeting' back to 09:00"
    code, q = app.api_move_back({"id": move["id"]})
    assert code == 200
    events = _drain(q, on_approve=(app, True))
    assert [e["type"] for e in events].count("approve") == 1     # an undo always asks
    assert events[-1]["ok"] is True
    tomorrow = _events_on(app, TOMORROW)
    assert ("Project meeting", "09:00") in tomorrow and ("Project meeting", "10:00") not in tomorrow
    assert _log(app) == [("allowed", "Move ‘Project meeting’ to 09:00"),
                         ("allowed", "Move ‘Project meeting’ to 10:00")]
    assert app.calendar.undo == []                               # nothing left to move back

    # 3. a chat turn stopped while its Allow card waits: nothing changes, a `refused` entry
    with open(app.calendar.path, encoding="utf-8") as fh:
        cal_before = fh.read()
    code, q = app.api_chat({"text": ASK_MOVE, "agent": True})
    assert code == 200
    events = []
    while (ev := q.get(timeout=10)) is not None:
        events.append(ev)
        if ev["type"] == "approve":
            assert app.stop_chat() is True                       # the Stop button
    [stopped] = [e for e in events if e["type"] == "done"]
    assert stopped["stopped"] is True
    with open(app.calendar.path, encoding="utf-8") as fh:
        assert fh.read() == cal_before
    assert _log(app)[0] == ("refused", "Move ‘Project meeting’ to 10:00") and len(_log(app)) == 3
    assert app.pending == {} and not app.agent.stop.is_set()

    # ... and the next chat works normally: Allow -> moved, a fourth (allowed) entry
    events = _ask_move(app, allow=True)
    assert not next(e for e in events if e["type"] == "done").get("stopped")
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    assert _log(app)[0] == ("allowed", "Move ‘Project meeting’ to 10:00") and len(_log(app)) == 4
    assert len(app.calendar.undo) == 1                           # this move could be undone

    # 4. lock: the undo list is gone with the calendar, and no new file was written
    app.lock()
    assert app.calendar is None and app.suggestions == []
    assert _all_files(demo_dir) == files_before                  # only vault.db changed
    app.unlock(demo.DEMO_PIN, None)
    _ready(app)
    assert app.calendar.undo == []
    code, out = app.api_ideas()
    assert not any("move_back" in s for s in out["suggestions"])
    assert len(_log(app)) == 4                                   # the log itself is kept (vault)

    assert time.perf_counter() - t0 < 5


# ---- task 90: the steps added since (rough-night settings 86, morning brief 87, next free 89)
def _recheck(app):
    """Run the proactive check now, after any background check a setting change started."""
    with app.busy:
        app.check()


def _brief(app):
    code, out = app.api_ideas()
    assert code == 200
    return out["brief"]


def _set_last_night(app, hours):
    health._store(app.vault, {NOW.date().isoformat(): {"sleep_hours": hours}},
                  sources=health.SRC_DEMO)


def test_story_morning_brief_names_the_sleep_and_the_move(story):
    app = story
    _start_demo(app)
    brief = _brief(app)
    assert brief.startswith("You slept 5.2 h · Body Battery 38")
    assert "move Project meeting 09:00 → 10:00" in brief

    # Do it on the move idea: the brief stops suggesting it at once (no new check needed)
    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    code, q = app.api_do({"id": move["id"]})
    assert code == 200 and _drain(q)[0]["ok"] is True
    brief = _brief(app)
    assert brief.startswith("You slept 5.2 h") and "move Project meeting" not in brief
    assert "moved Project meeting 09:00 → 10:00 (you allowed it at " in brief    # task 91


def test_story_rough_night_threshold_from_settings(story):
    app = story
    _start_demo(app)
    _set_last_night(app, 6.3)                        # a bad night on real data, not the demo's 5.2 h
    _recheck(app)
    assert "short_sleep_tomorrow" not in [s["kind"] for s in app.shown_ideas()]   # default 6.0

    app.set_prefs({"short_sleep_h": "6.5"})          # Settings -> For you: "under [6.5] h"
    _recheck(app)
    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    assert "6.3 h" in move["text"]
    assert move["tool"]["arguments"]["new_start"] == f"{TOMORROW}T10:00"
    assert "under 6.5 h" in move["why"]
    assert "You slept 6.3 h" in _brief(app) and "move Project meeting 09:00 → 10:00" in _brief(app)


def test_story_next_free_time_when_plus_one_hour_is_taken(story):
    app = story
    _start_demo(app)
    app.calendar.add_event("Lab", f"{TOMORROW}T10:00", 30)   # the +1 h slot is now taken
    _recheck(app)
    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    assert move["tool"]["arguments"]["new_start"] == f"{TOMORROW}T10:30"
    assert "10:30" in move["text"]
    assert "10:00 taken by 'Lab'" in move["why"] and "10:30 is free" in move["why"]
    assert "move Project meeting 09:00 → 10:30" in _brief(app)

    code, q = app.api_do({"id": move["id"]})
    assert code == 200 and _drain(q)[0]["ok"] is True
    tomorrow = _events_on(app, TOMORROW)
    assert ("Project meeting", "10:30") in tomorrow and ("Lab", "10:00") in tomorrow
    assert ("Project meeting", "09:00") not in tomorrow

    # the whole morning full -> no move idea, and "Why no idea?" says so
    _start_demo(app)
    app.calendar.add_event("Workshop", f"{TOMORROW}T10:00", 120)
    _recheck(app)
    assert "short_sleep_tomorrow" not in [s["kind"] for s in app.shown_ideas()]
    code, out = app.api_story()
    assert code == 200
    assert "No free time before 12:00 tomorrow" in str(out["steps"])

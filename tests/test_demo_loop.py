"""Task 83: `python -m keystone.demo check` also walks the demo's last step.

In the throw-away demo folder: Do it on "move tomorrow's 09:00 meeting" -> 10:00, Move back
(Allow answered in code) -> 09:00, two `allowed` entries in the Agent log. MockLLM, key
calendar only (no Google), no network; the folder is gone afterwards.
"""
import datetime as dt
import os

from keystone import action_log, demo, proactive
from keystone.tools import CalendarTools

NOW = dt.datetime.combine(dt.date.today(), dt.time(7, 0))
TOMORROW = NOW.date() + dt.timedelta(days=1)


def test_loop_passes_on_a_fresh_folder_and_leaves_nothing(tmp):
    ideas, failed = demo.story_run(tmp, NOW, real_home=os.path.join(tmp, "data"))
    assert failed is None
    assert ideas["short_sleep_tomorrow"]["tool"]["name"] == "move_event"
    assert os.listdir(tmp) == []


def test_loop_moves_then_moves_back_and_logs_twice(tmp):
    path = demo.reset(os.path.join(tmp, "d"), NOW, real_home=os.path.join(tmp, "data"))
    vault = demo.Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    try:
        cal = CalendarTools(os.path.join(path, "calendar.ics"))
        out = proactive.run_check(vault, cal, demo.MockLLM([]), "mock", now=NOW,
                                  files_root=os.path.join(path, "files"))
        move = next(s for s in out if s["kind"] == "short_sleep_tomorrow")
        assert demo.demo_loop(vault, cal, move, NOW) is None
        [e] = [e for e in proactive.events_between(cal, TOMORROW, TOMORROW)
               if e["title"] == "Project meeting"]
        assert e["start"].hour == 9 and e["start"].minute == 0      # back where it was
        log = action_log.entries(vault)
        assert [x["outcome"] for x in log] == ["allowed", "allowed"]
        assert log[1]["summary"] == "Move ‘Project meeting’ to 10:00"
        assert log[0]["summary"] == "Move ‘Project meeting’ to 09:00"
    finally:
        vault.close()


def test_move_back_broken_names_move_back(tmp, monkeypatch):
    monkeypatch.setattr(demo.proactive, "move_back", lambda cal, ref: None)
    _, failed = demo.story_run(tmp, NOW, real_home=os.path.join(tmp, "data"))
    assert failed == "Move back"
    assert os.listdir(tmp) == []


def test_check_line_says_which_step_failed(tmp, monkeypatch):
    monkeypatch.setattr(demo.proactive, "move_back", lambda cal, ref: None)
    monkeypatch.setattr(demo, "_ollama_models", lambda host: ["m"])
    key = os.path.join(tmp, "key")
    os.makedirs(key)
    steps = demo.check({"models": {"fast": "m"}}, where=key, now=NOW,
                       real_home=os.path.join(key, "data"), port=1)
    ok, line = next(s for s in steps if s[1].startswith("Demo loop"))
    assert not ok and line.startswith("Demo loop: Move back didn't work.")
    assert "the demo will fail at that step" in line
    assert os.listdir(key) == []


def test_check_line_when_it_works(tmp, monkeypatch):
    monkeypatch.setattr(demo, "_ollama_models", lambda host: ["m"])
    key = os.path.join(tmp, "key")
    os.makedirs(key)
    steps = demo.check({"models": {"fast": "m"}}, where=key, now=NOW,
                       real_home=os.path.join(key, "data"), port=1)
    assert (True, "Demo loop: move → move back → log.") in steps


def test_no_move_idea_means_do_it_failed(tmp):
    path = demo.reset(os.path.join(tmp, "d"), NOW, real_home=os.path.join(tmp, "data"))
    vault = demo.Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    try:
        cal = CalendarTools(os.path.join(path, "calendar.ics"))
        assert demo.demo_loop(vault, cal, None, NOW) == "Do it"
        assert action_log.entries(vault) == []
    finally:
        vault.close()

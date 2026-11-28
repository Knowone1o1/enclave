"""Task 36: laptop activity (app minutes, breaks, late nights, Wi-Fi places)."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone import activity as act
from keystone import proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

T0 = dt.datetime(2026, 11, 24, 12, 0)


class FakeProbe:
    supported = True

    def __init__(self):
        self.app, self.idle, self.wifi = r"C:\Program Files\Code\Code.exe", 0.0, "Olive-Guest"

    def foreground_app(self):
        return self.app

    def idle_seconds(self):
        return self.idle

    def wifi_name(self):
        return self.wifi

    def wifi_blocked(self):
        return False


def _run(tr, start, minutes):
    for i in range(minutes):
        tr.sample(start + dt.timedelta(minutes=i))


def test_counts_apps_streak_places_and_never_titles():
    p = FakeProbe()
    tr = act.Tracker(p, places={"Olive-Guest": "home"})
    _run(tr, T0, 100)
    s = tr.summary()
    assert s["apps"] == {"VS Code": 100} and s["active_min"] == 100
    assert s["places"] == {"home": 100}
    assert s["first"] == "12:00" and s["last"] == "13:39" and s["night_last"] is None
    assert tr.streak(T0 + dt.timedelta(minutes=99)) == {"minutes": 100, "app": "VS Code"}
    assert "Code.exe" not in json.dumps(s)                    # friendly names only


def test_idle_ends_the_streak_and_isnt_counted():
    p = FakeProbe()
    tr = act.Tracker(p)
    _run(tr, T0, 30)
    p.idle = 600                                              # away 10 min
    tr.sample(T0 + dt.timedelta(minutes=30))
    assert tr.streak(T0 + dt.timedelta(minutes=30)) is None
    p.idle = 0
    _run(tr, T0 + dt.timedelta(minutes=40), 5)
    assert tr.streak(T0 + dt.timedelta(minutes=44))["minutes"] == 5
    assert tr.summary()["active_min"] == 35


def test_late_night_and_new_day():
    tr = act.Tracker(FakeProbe())
    _run(tr, dt.datetime(2026, 11, 23, 23, 50), 10)           # 23:50-23:59
    finished = tr.sample(dt.datetime(2026, 11, 24, 0, 45))    # past midnight -> new day
    assert finished["date"] == "2026-11-23" and finished["active_min"] == 10
    assert tr.summary()["night_last"] == "00:45"


def test_parse_netsh_and_friendly():
    out = "    Name : Wi-Fi\n    SSID                   : Riverside Cafe\n    BSSID : aa:bb\n"
    assert act.parse_netsh(out) == "Riverside Cafe"
    assert act.parse_netsh("There is no wireless interface") is None
    assert act.friendly(r"C:\x\WINWORD.EXE") == "Word"
    assert act.friendly("LockApp.exe") is None and act.friendly("myapp.exe") == "myapp"


def test_save_load_describe(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    tr = act.Tracker(FakeProbe(), places={"Olive-Guest": "home"})
    _run(tr, T0, 75)
    act.save_day(v, tr.summary(), today=T0.date())
    act.save_day(v, tr.summary(), today=T0.date())            # same day = update, not a copy
    assert len(v.items(("activity",))) == 1
    tr2 = act.Tracker(FakeProbe())
    tr2.load(act.load_days(v)["2026-11-24"][1])
    assert tr2.summary()["active_min"] == 75
    text = act.describe(v, tr, T0 + dt.timedelta(minutes=74))
    assert "active 1 h 15 min" in text and "VS Code 1 h 15 min" in text and "home" in text
    assert "Right now: 1 h 15 min without a break (mostly VS Code), on 'home'." in text
    assert act.describe(v, None, T0, 1).startswith("2026-11-24")
    raw = open(os.path.join(tmp, "v.db"), "rb").read()
    assert b"VS Code" not in raw and b"Olive" not in raw        # encrypted on the key


def _ev(t, h, m, mins):
    s = T0.replace(hour=h, minute=m)
    return {"uid": t, "title": t, "start": s, "end": s + dt.timedelta(minutes=mins)}


def test_break_card_after_long_stretch():
    snap = {"enabled": True, "streak": {"minutes": 125, "app": "VS Code"}, "today": {}}
    now = T0.replace(hour=14, minute=32)
    found = proactive.find_issues(None, [_ev("Call", 14, 35, 30)], now, activity=snap)
    assert found == []                                        # a meeting in 3 min is the break
    found = proactive.find_issues(None, [], now, activity=snap)
    assert found[0]["kind"] == "break"
    assert found[0]["fact"].startswith("You've been working 2 h 05 min without a break (mostly VS Code).")
    assert found[0]["tool"] == {"name": "add_event", "arguments": {
        "title": "Break", "start": "2026-11-24T14:35", "duration_minutes": 15}}
    short = dict(snap, streak={"minutes": 40, "app": None})
    assert proactive.find_issues(None, [], now, activity=short) == []
    assert proactive.find_issues(None, [], now, activity=dict(short, break_after=30))[0]["kind"] == "break"


def test_late_night_moves_early_meeting_unless_short_sleep_did():
    snap = {"enabled": True, "today": {"night_last": "01:10"}}
    now = T0.replace(hour=7, minute=30)
    found = proactive.find_issues(None, [_ev("Standup", 9, 0, 30)], now, activity=snap)
    assert found[0]["kind"] == "late_night"
    assert "working until 01:10 last night" in found[0]["fact"]
    assert found[0]["tool"]["arguments"]["new_start"] == "2026-11-24T10:00"
    both = proactive.find_issues(5.0, [_ev("Standup", 9, 0, 30)], now, activity=snap)
    assert [f["kind"] for f in both] == ["short_sleep"]       # no double card


def test_setup_card_once_until_answered():
    off = {"enabled": False, "supported": True}
    found = proactive.find_issues(None, [], T0, activity=off)
    assert found[0]["kind"] == "activity_setup"
    assert found[0]["tool"] == {"name": "set_activity", "arguments": {"on": True}}
    assert "no window titles" in found[0]["fact"]
    assert proactive.find_issues(None, [], T0, activity=dict(off, declined=True)) == []
    assert proactive.find_issues(None, [], T0, activity=dict(off, supported=False)) == []
    assert proactive.find_issues(None, [], T0) == []          # no activity info at all


def test_web_set_activity_starts_and_lock_saves(tmp, monkeypatch):
    import keystone.web as web
    from keystone.agent import Agent
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.llm = MockLLM([])
    app.agent = Agent(app.llm, app.vault, {"fast": "mock"}, app.calendar.tools(), app._approve)
    app.probe = FakeProbe()
    snap = app.activity_snapshot()
    assert snap["enabled"] is False and snap["supported"] is True and snap["declined"] is False
    msg = app.set_activity(True)
    assert "on" in msg and app.activity_on() and app.tracker is not None
    app.tracker.sample(dt.datetime.now())
    assert app.name_this_place("home") == "This Wi-Fi network is now 'home'."
    assert act.load_cfg(app.vault)[1] == {"places": {"Olive-Guest": "home"}}
    app.lock()
    assert app.tracker is None and app.activity_stop is None
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    assert len(act.load_days(v)) == 1                         # today's minutes saved on lock
    v.set_setting("activity", "0")
    assert v.get_setting("activity") == "0"
    v.close()


import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only readings (runs in CI on Windows)")
def test_windows_probe_reads_without_crashing():
    p = act.WindowsProbe()
    assert isinstance(p.idle_seconds(), float)
    app = p.foreground_app()
    assert app is None or isinstance(app, str)
    w = p.wifi_name()
    assert w is None or isinstance(w, str)


# ---------------- right now, without tracking (user: "how long have I been working now")
class NowProbe(act.NullProbe):
    supported = True

    def __init__(self, wake, idle=30.0, battery=None):
        self._wake, self._idle, self._bat = wake, idle, battery

    def last_wake(self):
        return self._wake

    def idle_seconds(self):
        return self._idle

    def battery(self):
        return self._bat


def test_describe_now_without_tracking(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    now = dt.datetime(2026, 11, 22, 13, 55)
    probe = NowProbe(dt.datetime(2026, 11, 22, 9, 12), idle=20,
                     battery={"percent": 64, "charging": False})
    text = act.describe(v, None, now, 1, probe=probe, unlocked_at=dt.datetime(2026, 11, 22, 13, 20))
    assert text.startswith("Now: Sunday 22 November, 13:55.")
    assert "woke up at 09:12 (4 h 43 min ago)" in text
    assert "Keyboard/mouse: in use right now." in text
    assert "Enclave unlocked at 13:20 (35 min ago)." in text
    assert "Battery 64%, not charging." in text
    assert "tracking is off" in text and "No laptop activity" not in text
    v.close()


def test_describe_now_wake_yesterday_and_idle():
    probe = NowProbe(dt.datetime(2026, 11, 21, 23, 40), idle=12 * 60)
    lines = act.describe_now(probe, dt.datetime(2026, 11, 22, 1, 0))
    assert any("woke up at Sat 21 Nov 23:40 (1 h 20 min ago)" in l for l in lines)
    assert "Keyboard/mouse: last used 12 min ago." in lines


def test_describe_now_survives_a_broken_probe():
    class Broken(act.NullProbe):
        def last_wake(self):
            raise OSError("no event log")

        def battery(self):
            raise OSError("no battery api")
    lines = act.describe_now(Broken(), dt.datetime(2026, 11, 22, 8, 0))
    assert lines == ["Now: Sunday 22 November, 08:00."]


def test_parse_event_time():
    xml = "<Event><System><TimeCreated SystemTime='2026-11-22T17:12:03.1234567Z'/></System></Event>"
    t = act.parse_event_time(xml)
    utc = dt.datetime(2026, 11, 22, 17, 12, 3, tzinfo=dt.timezone.utc)
    assert t == utc.astimezone().replace(tzinfo=None)
    assert act.parse_event_time("") is None


def test_working_questions_go_to_the_tool():
    from keystone.agent import TOOL_HINTS
    for q in ("how long have I been working now", "what time is it", "how's my battery",
              "since when is my laptop on", "how long have i been on my laptop"):
        assert TOOL_HINTS.search(q), q


def test_ordinary_chat_stays_out_of_agent_mode():
    # Bare "working", "been on" and "what time" were too broad (review on #42):
    # these must stay in fast chat mode.
    from keystone.agent import TOOL_HINTS
    for q in ("is my code working?", "my phone is not working",
              "I have been on holiday", "what time works for you"):
        assert not TOOL_HINTS.search(q), q


def test_breaks_are_not_a_setting_but_chat_can_change_them(tmp):
    """User: noticing work/breaks is one of Enclave's proactive ideas, not a Settings switch."""
    import keystone.web as web
    html = open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"), encoding="utf-8").read()
    assert "prefActivity" not in html and "prefBreak" not in html and "Notice my work and breaks" not in html
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.probe = FakeProbe()
    msg = app.set_activity(break_minutes=60)                  # "remind me to take a break every hour"
    assert "60 minutes" in msg and app.activity_on() and app.break_minutes() == 60
    assert "already on" in app.set_activity(on=True)
    assert app.set_activity(break_minutes=5) and app.break_minutes() == 20   # kept sensible
    assert "off" in app.set_activity(on=False) and not app.activity_on()
    app.lock()

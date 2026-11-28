"""Task 87: a one-line morning brief above the ideas.

`proactive.morning_brief(health, ideas)` builds one grey line in plain Python (no model, no
network): last night's sleep, Body Battery or HRV when known, and the open ideas. No sleep
imported -> no line. The window and /api/phone/ideas get it as `brief`. Memory only.
"""
import os

from keystone import proactive
from test_demo_story import _drain, _start_demo, story  # noqa: F401
from test_phone_link import call

MOVE = {"id": "a", "kind": "short_sleep_tomorrow", "text": "…",
        "change": "move Team sync 09:00 → 10:00",
        "tool": {"name": "move_event", "arguments": {}}}


def _health(**today):
    return {"today": dict(today), "yesterday": {}}


# ---- the line itself (plain Python)
def test_sleep_body_battery_and_one_change():
    line = proactive.morning_brief(_health(sleep_hours=5.2, body_battery_high=38), [MOVE])
    assert line == "You slept 5.2 h · Body Battery 38 · 1 change suggested: move Team sync 09:00 → 10:00"


def test_good_night_and_nothing_to_do():
    assert proactive.morning_brief(_health(sleep_hours=7.4), []) == "You slept 7.4 h · nothing to change today"


def test_no_sleep_means_no_brief():
    assert proactive.morning_brief(_health(body_battery_high=38), [MOVE]) is None
    assert proactive.morning_brief(None, [MOVE]) is None
    assert proactive.morning_brief({}, []) is None


def test_yesterdays_row_is_used_when_today_has_no_sleep():
    health = {"today": {}, "yesterday": {"sleep_hours": 6.8}}
    assert proactive.morning_brief(health, []).startswith("You slept 6.8 h · ")


def test_hrv_when_no_body_battery():
    line = proactive.morning_brief(_health(sleep_hours=6.1, hrv=41, hrv_status="LOW"), [])
    assert line == "You slept 6.1 h · HRV 41 ms (low) · nothing to change today"


def test_done_ideas_dont_count_and_several_are_counted():
    done = dict(MOVE, done="Moved 'Team sync' to 10:00")
    other = {"id": "b", "kind": "clash", "tool": {"name": "move_event", "arguments": {}}}
    read = {"id": "c", "kind": "prep", "ask": "Open my notes"}
    h = _health(sleep_hours=5.2)
    assert proactive.morning_brief(h, [done]).endswith("nothing to change today")
    assert proactive.morning_brief(h, [done, other]).endswith("· 1 change suggested")
    assert proactive.morning_brief(h, [MOVE, other]).endswith(
        "· 2 changes suggested: move Team sync 09:00 → 10:00 + 1 more")
    assert proactive.morning_brief(h, [read]).endswith("· 1 idea to read")


# ---- on demo data, through the app
def test_demo_brief_names_sleep_and_the_move_then_updates_after_do_it(story):
    app = story
    _start_demo(app)
    tools_before = sorted(app.agent.tools)
    code, body = app.api_ideas()
    assert code == 200
    brief = body["brief"]
    assert brief.startswith("You slept 5.2 h · Body Battery 38 · ")
    assert "move Project meeting 09:00 → 10:00" in brief
    open_before = len([s for s in body["suggestions"] if s.get("tool") and not s.get("done")])
    assert len(body["suggestions"]) <= proactive.MAX_SUGGESTIONS     # the brief isn't an idea

    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    code, q = app.api_do({"id": move["id"]})
    assert code == 200 and _drain(q)[-1]["ok"] is True
    after = app.api_ideas()[1]["brief"]
    assert "move Project meeting" not in after                    # no longer suggested
    left = open_before - 1
    head, ended = after.rsplit(" · moved Project meeting 09:00 → 10:00 (you allowed it at ", 1)
    assert ended.endswith(")")                                    # task 91: how it ended
    if left:
        assert head.endswith(f"{left} change{'s' if left > 1 else ''} suggested")
    assert sorted(app.agent.tools) == tools_before                   # tool list unchanged


def test_no_sleep_imported_no_brief(story):
    app = story
    _start_demo(app)
    for m in list(app.vault.items(("health",))):
        app.vault.delete(m.id)
    assert app.api_ideas()[1]["brief"] is None


def test_phone_endpoint_returns_the_brief(story, tmp):
    app = story
    _start_demo(app)
    app.phone.ensure_cert()
    app.phone_link.workdir = os.path.join(tmp, "phone")
    os.makedirs(app.phone_link.workdir)
    port = app.phone_link.start("127.0.0.1", 0)
    token = app.phone.redeem(app.phone.offer(host="127.0.0.1", port=port)["code"])
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200 and out["brief"].startswith("You slept 5.2 h")
    assert out["brief"] == app.api_ideas()[1]["brief"]

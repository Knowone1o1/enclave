"""Task 74: "Do both" after a rough night — one Allow card for two ideas.

On demo data a short night gives the recovery idea (swap tomorrow's intervals) and the
short_sleep_tomorrow idea (move tomorrow's 09:00 meeting). The top one of the two gets
"Do both": both tool calls go on one list Allow card (never the "Do it is the OK" shortcut),
each idea is then done or left on its own, and each call adds its own Agent log entry.
No real model, no network: the demo story harness.
"""
from keystone import action_log
from test_demo_story import TOMORROW, _events_on, _start_demo, story  # noqa: F401


def _window(app):
    code, out = app.api_ideas()
    assert code == 200
    return out["suggestions"]


def _pair(app):
    ideas = {s["kind"]: s for s in app.shown_ideas()}
    return ideas["recovery"], ideas["short_sleep_tomorrow"]


def _do_both(app, ok, picks=None):
    """Press Do both on the top card and answer the Allow card like the window does."""
    top = next(s for s in _window(app) if s.get("do_both"))
    code, q = app.api_do_both({"id": top["id"]})
    assert code == 200, q
    events = []
    while True:
        ev = q.get(timeout=10)
        if ev is None:
            return events
        events.append(ev)
        if ev["type"] == "approve":
            body = {"id": ev["id"], "ok": ok}
            if ok:
                body["picks"] = picks if picks is not None else list(range(len(ev["items"])))
            assert app.api_approve(body)[0] == 200


def _card(events):
    [card] = [e for e in events if e["type"] == "approve"]     # always one card, even for Do both
    return card


def _outcomes(app):
    return sorted(e["outcome"] for e in action_log.entries(app.vault))


def test_only_the_top_of_the_two_gets_do_both(story):
    app = story
    _start_demo(app)
    shown = app.shown_ideas()
    rec, move = _pair(app)
    top = min((rec, move), key=shown.index)
    window = _window(app)
    assert [s["id"] for s in window if s.get("do_both")] == [top["id"]]
    line = next(s for s in window if s["id"] == top["id"])["do_both"]
    assert "Project meeting" in line and "10:00" in line             # plain words, from Python
    assert "tool" not in str(line)


def test_do_both_allow_all(story):
    app = story
    _start_demo(app)
    tools_before = sorted(app.agent.tools)
    rec, move = _pair(app)
    events = _do_both(app, ok=True)
    card = _card(events)
    assert sorted(i["tool"] for i in card["items"]) == sorted(
        [rec["tool"]["name"], move["tool"]["name"]])
    assert any(i.get("label", "").startswith("Project meeting") for i in card["items"])
    done = events[-1]
    assert done["type"] == "done" and done["ok"] is True
    assert [r["ok"] for r in done["both"]] == [True, True]

    tomorrow = _events_on(app, TOMORROW)
    assert ("Project meeting", "10:00") in tomorrow
    assert ("Intervals 6x800m", "07:00") not in tomorrow              # the easy run is in
    assert rec["done"] and move["done"]
    assert _outcomes(app) == ["allowed", "allowed"]
    # Move back still works for the moved meeting, and Do both is gone (both done)
    window = {s["id"]: s for s in _window(app)}
    assert window[move["id"]]["move_back"] == "Move 'Project meeting' back to 09:00"
    assert not any(s.get("do_both") for s in window.values())
    assert app.api_do_both({"id": rec["id"]})[0] == 409
    assert sorted(app.agent.tools) == tools_before                    # tool list unchanged


def test_do_both_dont_allow_changes_nothing(story):
    app = story
    _start_demo(app)
    before = _events_on(app, TOMORROW)
    rec, move = _pair(app)
    done = _do_both(app, ok=False)[-1]
    assert done["ok"] is False and [r["ok"] for r in done["both"]] == [False, False]
    assert _events_on(app, TOMORROW) == before
    assert not rec.get("done") and not move.get("done")
    assert _outcomes(app) == ["refused", "refused"]
    assert any(s.get("do_both") for s in _window(app))                 # still offered


def test_do_both_allow_one_only(story):
    app = story
    _start_demo(app)
    rec, move = _pair(app)
    top = next(s for s in _window(app) if s.get("do_both"))
    first = rec if top["id"] == rec["id"] else move                   # card order = shown order
    events = _do_both(app, ok=True, picks=[0])
    assert _card(events)["items"][0]["tool"] == first["tool"]["name"]
    tomorrow = _events_on(app, TOMORROW)
    if first is move:
        assert ("Project meeting", "10:00") in tomorrow and ("Intervals 6x800m", "07:00") in tomorrow
    else:
        assert ("Project meeting", "09:00") in tomorrow and ("Intervals 6x800m", "07:00") not in tomorrow
    assert first.get("done") and not (move if first is rec else rec).get("done")
    assert _outcomes(app) == ["allowed", "refused"]
    assert not any(s.get("do_both") for s in _window(app))             # one left: plain Do it


def test_one_idea_shown_means_no_do_both(story):
    app = story
    _start_demo(app)
    rec, move = _pair(app)
    assert app.api_dismiss({"id": move["id"]})[0] == 200
    assert not any(s.get("do_both") for s in _window(app))
    assert app.api_do_both({"id": rec["id"]})[0] == 409


def test_do_both_never_runs_a_tool_sent_by_the_window(story):
    app = story
    _start_demo(app)
    rec, _ = _pair(app)
    assert app.api_do_both({"id": rec["id"], "tool": {"name": "delete_event"}})[0] == 400
    assert app.api_do_both({"id": "nope"})[0] in (404,)
    assert action_log.entries(app.vault) == []

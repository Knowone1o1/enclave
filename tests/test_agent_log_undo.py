"""Task 82: "Undo" in Settings -> Agent log.

A meeting moved by asking in chat has no idea card to show Move back on. Its Agent log entry
gets an Undo button instead, while the move is still in CalendarTools.undo (memory only, gone
on lock). Undo is a new change: it always gets the Allow card and adds its own log entry.
The vault log entry stays {at, tool, summary, outcome}; the link lives in memory only.
No real model, no network: the demo story harness (StoryLLM is a MockLLM).
"""
import pytest

from keystone import action_log, demo, proactive
from keystone.tools import CalendarTools
from test_demo_story import TOMORROW, _ask_move, _drain, _events_on, _start_demo, story  # noqa: F401
from test_agent_log import _http


def _log(app):
    return app.agentlog_entries()           # what GET /api/agentlog sends


def _undo(app, eid, allow):
    code, q = app.api_log_undo({"id": eid})
    assert code == 200
    events = _drain(q, on_approve=(app, allow))
    [card] = [e for e in events if e["type"] == "approve"]     # always asks
    assert card["tool"] == "move_event" and card["args"]["new_start"] == f"{TOMORROW}T09:00"
    assert card["label"].startswith("Project meeting")
    return events[-1]


def test_chat_move_then_undo_from_the_log(story):
    app = story
    _start_demo(app)
    tools_before = sorted(app.agent.tools)
    _ask_move(app, allow=True)
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    [entry] = [e for e in _log(app) if e["tool"] == "move_event"]
    assert entry["outcome"] == "allowed"
    assert entry["undo"] == "Move 'Project meeting' back to 09:00"

    done = _undo(app, entry["id"], allow=True)
    assert done["ok"] is True
    assert ("Project meeting", "09:00") in _events_on(app, TOMORROW)
    moves = [e for e in _log(app) if e["tool"] == "move_event"]
    assert [e["outcome"] for e in moves] == ["allowed", "allowed"]     # the undo has its own
    assert not any("undo" in e for e in moves)                          # button gone
    assert app.api_log_undo({"id": entry["id"]}) == (409, {"error": "Nothing to undo."})
    assert sorted(app.agent.tools) == tools_before                      # tool list unchanged


def test_dont_allow_changes_nothing(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    [entry] = [e for e in _log(app) if e["tool"] == "move_event"]
    done = _undo(app, entry["id"], allow=False)
    assert done["ok"] is False
    assert ("Project meeting", "10:00") in _events_on(app, TOMORROW)
    moves = [e for e in _log(app) if e["tool"] == "move_event"]
    assert [e["outcome"] for e in moves] == ["refused", "allowed"]
    assert moves[1]["undo"]                                             # still offered


def test_the_vault_entry_keeps_only_its_four_fields(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    for e in action_log.entries(app.vault):
        assert set(e) == {"at", "tool", "summary", "outcome"}


def test_after_lock_and_unlock_there_is_no_button(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    app.lock()
    assert app.api_log_undo({"id": 1}) == (409, {"error": "Locked."})
    app.unlock(demo.DEMO_PIN, None)
    moves = [e for e in _log(app) if e["tool"] == "move_event"]
    assert moves and not any("undo" in e or "undo_taken" in e for e in moves)


def test_moved_again_by_hand_or_gone_means_no_button(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    [entry] = [e for e in _log(app) if e["tool"] == "move_event"]
    ref = app.agent.undo_links[entry["id"]]["ref"]
    # changed by hand in the calendar file (not through Enclave): the undo item stays, but the
    # event is no longer where Enclave put it, so no button
    path = app.calendar.path
    with open(path) as fh:
        text = fh.read()
    with open(path, "w") as fh:
        fh.write(text.replace(f"{TOMORROW:%Y%m%d}T100000", f"{TOMORROW:%Y%m%d}T113000"))
    assert ("Project meeting", "11:30") in _events_on(app, TOMORROW)
    [entry] = [e for e in _log(app) if e["tool"] == "move_event"]
    assert "undo" not in entry
    assert app.api_log_undo({"id": entry["id"]})[0] == 409
    app.calendar.delete_event(ref)                                      # gone
    assert "undo" not in [e for e in _log(app) if e["tool"] == "move_event"][0]


def test_old_slot_taken_shows_a_line_and_no_button(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    app.calendar.add_event("Call with Marco", f"{TOMORROW}T09:00", 30)
    [entry] = [e for e in _log(app) if e["tool"] == "move_event"]
    assert "undo" not in entry and entry["undo_taken"] == "09:00 is taken now"
    assert app.api_log_undo({"id": entry["id"]}) == (409, {"error": "09:00 is taken now"})


def test_an_idea_card_move_still_shows_move_back(story):
    app = story
    _start_demo(app)
    move = next(s for s in app.shown_ideas() if s["kind"] == "short_sleep_tomorrow")
    code, q = app.api_do({"id": move["id"]})
    assert code == 200 and _drain(q)[-1]["ok"] is True
    code, out = app.api_ideas()
    idea = next(s for s in out["suggestions"] if s["id"] == move["id"])
    assert idea["move_back"] == "Move 'Project meeting' back to 09:00"


def test_over_http_the_log_has_the_button_and_clear_drops_the_links(story):
    app = story
    _start_demo(app)
    _ask_move(app, allow=True)
    app.pin_failed = lambda: 4      # the lockout counter would add a file to HOME
    srv, call = _http(app)
    try:
        code, out = call("/api/agentlog")
        assert code == 200 and out["entries"][0]["undo"].startswith("Move 'Project meeting'")
        assert call("/api/agentlog/undo", {"id": "x"})[0] == 400
        assert app.agent.undo_links
        assert call("/api/agentlog/clear", {"pin": demo.DEMO_PIN})[0] == 200
        assert app.agent.undo_links == {}
        assert call("/api/agentlog/undo", {"id": out["entries"][0]["id"]})[0] == 409
    finally:
        srv.shutdown()


@pytest.mark.parametrize("body", [{"id": "1"}, {}, {"id": True}])
def test_undo_needs_a_real_entry(story, body):
    app = story
    _start_demo(app)
    assert app.api_log_undo(body)[0] == 400
    assert app.api_log_undo({"id": 999999}) == (409, {"error": "Nothing to undo."})


def test_a_move_back_to_the_first_time_links_nothing(tmp):
    """Moving an event back where it was leaves no undo item, so its log entry gets no link."""
    from keystone.agent import Agent
    from keystone.llm import MockLLM
    from keystone.vault import Vault
    import os
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        cal = CalendarTools(os.path.join(tmp, "c.ics"))
        cal.add_event("Team sync", f"{TOMORROW}T09:00", 30)
        agent = Agent(MockLLM([]), v, {"fast": "m"}, cal.tools(), lambda t, a: True)
        agent.undo_items = lambda: cal.undo
        agent._run({"name": "move_event", "arguments": {"title_or_id": "Team sync",
                                                       "new_start": f"{TOMORROW}T10:00"}})
        assert len(agent.undo_links) == 1
        agent._run({"name": "move_event", "arguments": {"title_or_id": "Team sync",
                                                       "new_start": f"{TOMORROW}T09:00"}})
        assert len(agent.undo_links) == 1 and cal.undo == []
        assert proactive.move_back(cal, next(iter(agent.undo_links.values()))["ref"]) is None
    finally:
        v.close()


def test_a_swap_can_be_put_back_from_the_log_too(story):
    app = story
    _start_demo(app)
    rec = next(s for s in app.shown_ideas() if s["kind"] == "recovery")
    code, q = app.api_do({"id": rec["id"]})
    assert code == 200 and _drain(q)[-1]["ok"] is True
    assert ("Intervals 6x800m", "07:00") not in _events_on(app, TOMORROW)
    [entry] = [e for e in _log(app) if e["tool"] == "change_event"]
    assert entry["undo"].startswith("Swap back to 'Intervals 6x800m'")
    code, q = app.api_log_undo({"id": entry["id"]})
    assert code == 200
    events = _drain(q, on_approve=(app, True))
    assert [e["tool"] for e in events if e["type"] == "approve"] == ["change_event"]
    assert events[-1]["ok"] is True
    assert ("Intervals 6x800m", "07:00") in _events_on(app, TOMORROW)
    assert not any("undo" in e for e in _log(app))

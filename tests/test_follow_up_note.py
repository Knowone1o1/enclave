"""Task 35: meeting follow-up note."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone import proactive
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools, FileTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 15, 0)


def _ev(title, start, minutes=60):
    s = dt.datetime.fromisoformat("2026-11-24T" + start)
    return {"uid": "", "title": title, "start": s, "end": s + dt.timedelta(minutes=minutes)}


def test_card_for_a_meeting_that_ended_an_hour_ago():
    w = proactive.follow_up_issue([_ev("Design review", "13:00", 60)], NOW, [])
    assert w["kind"] == "follow_up"
    assert w["fact"] == "'Design review' just ended. Make a follow-up note?"
    assert w["tool"]["name"] == "new_note"
    args = w["tool"]["arguments"]
    assert args["path"] == "Follow-ups/2026-11-24 Design review.md"
    for part in ("# Design review — follow-up", "13:00–14:00", "## Decisions",
                 "## To-dos (who · by when)", "## Open questions"):
        assert part in args["content"]


def test_no_card_after_two_hours_or_before_the_end():
    assert proactive.follow_up_issue([_ev("Design review", "11:00", 60)], NOW, []) is None  # 3 h ago
    assert proactive.follow_up_issue([_ev("Design review", "14:30", 60)], NOW, []) is None  # still on
    assert proactive.follow_up_issue([_ev("Design review", "12:00", 60)], NOW, []) is not None  # 2 h


def test_no_card_when_a_matching_note_exists():
    events = [_ev("Design review", "13:00", 60)]
    assert proactive.follow_up_issue(events, NOW, ["Notes/design ideas.md"]) is None
    assert proactive.follow_up_issue(events, NOW, ["Follow-ups/2026-11-24 Design review.md"]) is None
    assert proactive.follow_up_issue(events, NOW, ["shopping.txt"]) is not None


def test_latest_meeting_first_and_no_card_for_blocks_training_or_deadlines():
    events = [_ev("Budget call", "13:00", 30), _ev("Design review", "13:30", 60)]
    assert "Design review" in proactive.follow_up_issue(events, NOW, [])["fact"]
    for title in ("Focus: Essay", "Lunch break", "Break", "Intervals 6x800m", "Essay due"):
        assert proactive.follow_up_issue([_ev(title, "13:00", 60)], NOW, []) is None


def test_odd_titles_become_safe_file_names():
    w = proactive.follow_up_issue([_ev('Q4: plan/budget? "v2"', "13:00", 60)], NOW, [])
    assert w["tool"]["arguments"]["path"] == "Follow-ups/2026-11-24 Q4 plan budget v2.md"


def test_find_issues_includes_the_card():
    kinds = [f["kind"] for f in proactive.find_issues(8.0, [_ev("Design review", "13:00")], NOW,
                                                      files=[])]
    assert "follow_up" in kinds


# ---------------- the new_note tool
def test_new_note_never_overwrites(tmp):
    ft = FileTools(tmp)
    out = ft.new_note("Follow-ups/a.md", "first")
    assert out.startswith("Made Follow-ups/a.md") and "first" in out
    again = ft.new_note("Follow-ups/a.md", "second")
    assert again.startswith("Error")
    with open(os.path.join(tmp, "Follow-ups", "a.md"), encoding="utf-8") as fh:
        assert fh.read() == "first"


def test_new_note_stays_in_the_files_folder(tmp):
    ft = FileTools(tmp)
    try:
        ft.new_note("../outside.md", "x")
        assert False, "should refuse"
    except PermissionError:
        pass
    assert not os.path.exists(os.path.join(os.path.dirname(tmp), "outside.md"))


def test_new_note_needs_approval_and_stays_out_of_the_model_tool_list(tmp):
    ft = FileTools(tmp)
    call = {"name": "new_note", "arguments": {"path": "n.md", "content": "x"}}
    asked = []
    a = Agent(MockLLM([]), Vault(os.path.join(tmp, "v.db"), "1"), {"fast": "mock"},
              ft.tools(), approve=lambda t, args: asked.append(t) or False)
    try:
        assert a.tools["new_note"].needs_approval
        assert "new_note" not in [s["function"]["name"] for s in a._schemas()]
        a._run(call)                                     # Deny -> no file
        assert asked == ["new_note"] and not os.path.exists(os.path.join(tmp, "n.md"))
    finally:
        a.vault.close()


def _app(tmp):
    import keystone.web as web
    files = os.path.join(tmp, "files")
    os.makedirs(files)
    app = web.App({"models": {"fast": "mock"}, "files_root": files})
    app.files_root = files
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.agent = Agent(MockLLM([]), app.vault, {"fast": "mock"},
                      FileTools(files).tools() + app.calendar.tools(), app._approve)
    app.ready = True
    return app, files


def _run(app, sid):
    status, q = app.api_do({"id": sid})
    assert status == 200
    return [ev for ev in iter(lambda: q.get(timeout=5), None) if ev.get("type") == "done"]


def test_do_it_makes_the_note_and_shows_it(tmp):
    app, files = _app(tmp)
    try:
        issue = proactive.follow_up_issue([_ev("Design review", "13:00")], NOW, [])
        app.suggestions = [{"id": "f1", "kind": "follow_up", "text": issue["fact"],
                            "tool": issue["tool"]}]
        done = _run(app, "f1")
        assert done and done[0]["ok"] and done[0]["show"]
        assert "## Decisions" in done[0]["result"]
        assert os.path.exists(os.path.join(files, "Follow-ups", "2026-11-24 Design review.md"))
        assert app.api_do({"id": "f1"})[0] == 409                          # not twice
    finally:
        app.vault.close()


def test_do_it_never_overwrites_an_existing_note(tmp):
    app, files = _app(tmp)
    try:
        issue = proactive.follow_up_issue([_ev("Design review", "13:00")], NOW, [])
        path = os.path.join(files, *issue["tool"]["arguments"]["path"].split("/"))
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("my own notes")
        app.suggestions = [{"id": "f2", "kind": "follow_up", "text": issue["fact"],
                            "tool": issue["tool"]}]
        done = _run(app, "f2")
        assert done and not done[0]["ok"] and "show" not in done[0]
        with open(path, encoding="utf-8") as fh:
            assert fh.read() == "my own notes"
    finally:
        app.vault.close()


def test_window_has_icon_and_plain_sentence():
    page = open(os.path.join(os.path.dirname(proactive.__file__), "ui", "index.html"),
                encoding="utf-8").read()
    assert 'follow_up: ["🗒️", "Follow-up"]' in page
    assert 'case "new_note":' in page and 'new_note: "make a note"' in page
    assert "ev.show" in page

"""Task 84: Undo an approved file write.

Before write_file overwrites a file, the old content is kept in memory only (at most 5, gone
on lock, nothing for files over 200 KB). The write's Agent log entry gets an Undo button that
writes the old content back through the Allow card. A new file gets no Undo (that would be a
delete). No real model, no network: MockLLM and the demo story harness.
"""
import os

from keystone import action_log, demo
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import FILE_NEW, FILE_TOO_BIG, FILE_UNDO_KEEP, FileTools
from keystone.vault import Vault
from test_demo_story import _drain, _start_demo, story  # noqa: F401


def _all_files(root):
    return sorted(os.path.relpath(os.path.join(d, f), root)
                  for d, _, fs in os.walk(root) for f in fs)


# ---------------- FileTools on its own

def test_old_content_is_kept_in_memory_and_can_go_back(tmp):
    ft = FileTools(tmp)
    ft.write_file("notes/plan.txt", "old plan")
    ft.write_file("notes/plan.txt", "new plan")
    [item] = ft.undo
    assert item["old"] == "old plan" and item["path"] == os.path.join("notes", "plan.txt")
    back = ft.undo_back(item)
    assert back["line"] == "Put back the old ‘notes/plan.txt’"
    assert back["arguments"]["content"] == "old plan"
    ft.write_file(**back["arguments"])                       # the undo itself
    with open(os.path.join(tmp, "notes", "plan.txt")) as fh:
        assert fh.read() == "old plan"
    assert ft.undo == [] and ft.undo_back(item) is None      # nothing left to undo
    assert _all_files(tmp) == [os.path.join("notes", "plan.txt")]   # no temp or backup file


def test_a_new_file_has_nothing_to_undo(tmp):
    ft = FileTools(tmp)
    assert FILE_NEW in ft.write_file("fresh.txt", "hi")
    [item] = ft.undo
    assert item["old"] is None and ft.undo_back(item) == {"taken": FILE_NEW}


def test_a_big_file_keeps_no_undo_and_says_so(tmp):
    ft = FileTools(tmp)
    with open(os.path.join(tmp, "big.txt"), "w") as fh:
        fh.write("x" * 300 * 1024)
    out = ft.write_file("big.txt", "small now")
    assert out.endswith(f"({FILE_TOO_BIG})") and ft.undo == []


def test_changed_again_since_means_no_way_back(tmp):
    ft = FileTools(tmp)
    ft.write_file("a.txt", "one")
    ft.write_file("a.txt", "two")
    [item] = ft.undo
    with open(os.path.join(tmp, "a.txt"), "w") as fh:        # edited by hand
        fh.write("three")
    assert ft.undo_back(item) is None


def test_at_most_five_are_kept(tmp):
    ft = FileTools(tmp)
    for i in range(FILE_UNDO_KEEP + 2):
        ft.write_file(f"f{i}.txt", "old")
        ft.write_file(f"f{i}.txt", "new")
    assert len(ft.undo) == FILE_UNDO_KEEP
    assert [m["path"] for m in ft.undo] == [f"f{i}.txt" for i in range(2, FILE_UNDO_KEEP + 2)]


def test_the_agent_links_the_write_to_its_log_entry(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        root = os.path.join(tmp, "files")
        ft = FileTools(root)
        ft.write_file("plan.txt", "old")
        agent = Agent(MockLLM([]), v, {"fast": "m"}, ft.tools(), lambda t, a: True)
        agent.undo_items = lambda: ft.undo
        agent._run({"name": "write_file", "arguments": {"path": "plan.txt", "content": "new"}})
        [(log_id, item)] = agent.undo_links.items()
        assert item["old"] == "old"
        [entry] = action_log.entries(v, ids=True)
        assert entry["id"] == log_id and entry["tool"] == "write_file"
        assert set(action_log.entries(v)[0]) == {"at", "tool", "summary", "outcome"}
    finally:
        v.close()


# ---------------- the whole loop in the app (Agent log -> Undo -> Allow card)

def _approved_write(app, path, content):
    """A write the user allowed (the pre-approval stands in for pressing Allow)."""
    args = {"path": path, "content": content}
    app.preapproved = ("write_file", args)
    out = app.agent._run({"name": "write_file", "arguments": dict(args)})
    assert out.startswith("Wrote")
    return out


def _writes(app):
    return [e for e in app.agentlog_entries() if e["tool"] == "write_file"]


def _read(app, path):
    with open(os.path.join(app.files_root, path), encoding="utf-8") as fh:
        return fh.read()


def _undo(app, eid, allow):
    code, q = app.api_log_undo({"id": eid})
    assert code == 200
    events = _drain(q, on_approve=(app, allow))
    [card] = [e for e in events if e["type"] == "approve"]           # always asks
    assert card["tool"] == "write_file"
    return card, events[-1]


def test_write_then_undo_from_the_log(story):
    app = story
    _start_demo(app)
    tools_before = sorted(app.agent.tools)
    with open(os.path.join(app.files_root, "plan.txt"), "w", encoding="utf-8") as fh:
        fh.write("run 5 km on Sunday")
    files_before = _all_files(app.files_root)
    _approved_write(app, "plan.txt", "run 10 km on Sunday")
    [entry] = _writes(app)
    assert entry["outcome"] == "allowed" and entry["undo"] == "Put back the old ‘plan.txt’"

    card, done = _undo(app, entry["id"], allow=True)
    assert card["args"] == {"path": "plan.txt", "content": "run 5 km on Sunday"}
    assert done["ok"] is True and _read(app, "plan.txt") == "run 5 km on Sunday"
    writes = _writes(app)
    assert [e["outcome"] for e in writes] == ["allowed", "allowed"]   # the undo has its own
    assert not any("undo" in e for e in writes)                       # button gone
    assert app.api_log_undo({"id": entry["id"]}) == (409, {"error": "Nothing to undo."})
    assert sorted(app.agent.tools) == tools_before                    # tool list unchanged
    assert _all_files(app.files_root) == files_before                 # no new file anywhere


def test_dont_allow_changes_nothing(story):
    app = story
    _start_demo(app)
    with open(os.path.join(app.files_root, "plan.txt"), "w", encoding="utf-8") as fh:
        fh.write("old")
    _approved_write(app, "plan.txt", "new")
    [entry] = _writes(app)
    _, done = _undo(app, entry["id"], allow=False)
    assert done["ok"] is False and _read(app, "plan.txt") == "new"
    writes = _writes(app)
    assert [e["outcome"] for e in writes] == ["refused", "allowed"]
    assert writes[1]["undo"]                                          # still offered


def test_a_new_file_gets_no_button_but_a_line(story):
    app = story
    _start_demo(app)
    _approved_write(app, "brand-new.txt", "hello")
    [entry] = _writes(app)
    assert "undo" not in entry and entry["undo_taken"] == FILE_NEW
    assert app.api_log_undo({"id": entry["id"]}) == (409, {"error": FILE_NEW})
    assert os.path.exists(os.path.join(app.files_root, "brand-new.txt"))   # never deleted


def test_after_lock_nothing_is_kept(story):
    app = story
    _start_demo(app)
    with open(os.path.join(app.files_root, "plan.txt"), "w", encoding="utf-8") as fh:
        fh.write("old")
    _approved_write(app, "plan.txt", "new")
    files = app.files
    app.lock()
    assert app.files is None and app.api_log_undo({"id": 1}) == (409, {"error": "Locked."})
    app.unlock(demo.DEMO_PIN, None)
    assert app.files is not files and app.files.undo == []
    assert not any("undo" in e or "undo_taken" in e for e in _writes(app))


def test_a_big_file_says_no_undo_on_the_card_result(story):
    app = story
    _start_demo(app)
    with open(os.path.join(app.files_root, "big.txt"), "w", encoding="utf-8") as fh:
        fh.write("x" * 300 * 1024)
    out = _approved_write(app, "big.txt", "small")
    assert FILE_TOO_BIG in out and app.files.undo == []
    [entry] = _writes(app)
    assert "undo" not in entry and "undo_taken" not in entry


def test_a_calendar_move_still_links_next_to_file_writes(story):
    """Both undo lists feed one Agent: a file write must not steal a move's link."""
    from test_demo_story import _ask_move
    app = story
    _start_demo(app)
    with open(os.path.join(app.files_root, "plan.txt"), "w", encoding="utf-8") as fh:
        fh.write("old")
    _approved_write(app, "plan.txt", "new")
    _ask_move(app, allow=True)
    [move] = [e for e in app.agentlog_entries() if e["tool"] == "move_event"]
    assert move["undo"].startswith("Move 'Project meeting' back")
    assert _writes(app)[0]["undo"] == "Put back the old ‘plan.txt’"

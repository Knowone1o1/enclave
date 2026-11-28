"""Task 95: the Agent log is tamper-evident.

Each entry stores prev = SHA-256 of the entry before it, so action_log.check() notices an entry
removed from the middle or changed. Made-up entries only; no model, no network.
"""
import datetime as dt
import json
import os

from keystone import action_log
from keystone.vault import Vault

AT = dt.datetime(2026, 11, 26, 7, 0)


def _vault(tmp):
    return Vault(os.path.join(tmp, "v.db"), "1234")


def _three(v):
    action_log.record(v, "add_event", "Add ‘Run’ at 07:00", "allowed", AT)
    action_log.record(v, "move_event", "Move ‘Team sync’ to 10:00", "allowed",
                      AT + dt.timedelta(minutes=12))
    action_log.record(v, "delete_event", "Delete ‘Dentist’", "refused",
                      AT + dt.timedelta(minutes=30))
    return v.items((action_log.KIND,))


def test_three_entries_check_ok_and_chain_links(tmp):
    v = _vault(tmp)
    try:
        rows = _three(v)
        assert json.loads(rows[0].text)["prev"] == ""                      # first in the chain
        assert json.loads(rows[1].text)["prev"] == action_log._hash(rows[0].text)
        assert action_log.check(v) == (True, "Log checked: 3 entries")
        assert "prev" not in action_log.entries(v)[0]                      # window shows no hash
    finally:
        v.close()


def test_one_entry_and_empty_log(tmp):
    v = _vault(tmp)
    try:
        assert action_log.check(v) == (True, "Log checked: 0 entries")
        action_log.record(v, "new_note", "Make a new note", "allowed", AT)
        assert action_log.check(v) == (True, "Log checked: 1 entry")
    finally:
        v.close()


def test_deleting_the_middle_entry_is_noticed(tmp):
    v = _vault(tmp)
    try:
        rows = _three(v)
        assert v.delete(rows[1].id)
        ok, line = action_log.check(v)
        assert not ok
        assert line == "Log was changed before “Delete ‘Dentist’” (07:30)"   # entry after the gap
    finally:
        v.close()


def test_changing_an_entry_is_noticed(tmp):
    v = _vault(tmp)
    try:
        rows = _three(v)
        e = json.loads(rows[0].text)
        e["outcome"] = "refused"                                           # rewrite history
        assert v.update(rows[0].id, json.dumps(e))
        ok, line = action_log.check(v)
        assert not ok and "Move ‘Team sync’" in line and "(07:12)" in line
    finally:
        v.close()


def test_trimming_past_keep_is_still_ok(tmp):
    v = _vault(tmp)
    try:
        for i in range(action_log.KEEP + 5):
            action_log.record(v, "add_event", f"Add ‘E{i}’", "allowed", AT)
        rows = v.items((action_log.KIND,))
        assert len(rows) == action_log.KEEP
        assert json.loads(rows[0].text)["prev"] != ""                      # points to a trimmed one
        assert action_log.check(v) == (True, f"Log checked: {action_log.KEEP} entries")
    finally:
        v.close()


def test_old_entries_without_prev_are_fine(tmp):
    v = _vault(tmp)
    try:
        for i in range(2):                                                 # as written before task 95
            v.add(json.dumps({"at": AT.isoformat(), "tool": "add_event",
                              "summary": f"Add ‘Old{i}’", "outcome": "allowed"}), action_log.KIND)
        action_log.record(v, "add_event", "Add ‘New’", "allowed", AT)
        assert action_log.check(v) == (True, "Log checked: 3 entries")
    finally:
        v.close()


def test_clear_starts_a_new_chain(tmp):
    v = _vault(tmp)
    try:
        _three(v)
        action_log.clear(v)
        action_log.record(v, "add_event", "Add ‘Run’", "allowed", AT)
        assert json.loads(v.items((action_log.KIND,))[0].text)["prev"] == ""
        assert action_log.check(v) == (True, "Log checked: 1 entry")
    finally:
        v.close()


def test_only_the_vault_is_written(tmp):
    v = _vault(tmp)
    try:
        _three(v)
        action_log.check(v)
        assert sorted(f for f in os.listdir(tmp) if not f.startswith("v.db")) == []
    finally:
        v.close()

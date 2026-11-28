"""Agent log (task 70): what the agent changed and what you allowed or refused.

Every call that goes through the approval gate (an Allow card, "Do it" on an idea, a list
card) and every standing rule that ran adds one short entry to the vault, kind "action_log":

    {"at": "2026-11-26T07:12:03", "tool": "move_event",
     "summary": "Move ‘Team sync’ to 10:00", "outcome": "allowed"}

outcome is "allowed", "refused", "timed-out" (an Allow card nobody answered, task 79),
"done-by-rule" or "failed". The summary is one plain line
built here in Python: no other tool arguments, no chat text, no model output. Only the newest
KEEP entries are kept. Everything lives in the encrypted vault only (never files or logs).
"""
import datetime as dt
import json
import os

KIND = "action_log"
KEEP = 200
OUTCOMES = ("allowed", "refused", "timed-out", "done-by-rule", "failed")
MAX_LINE = 120


def _hhmm(value) -> str | None:
    try:
        return f"{dt.datetime.fromisoformat(str(value)):%H:%M}"
    except (TypeError, ValueError):
        return None


def _name(ref, label=None) -> str:
    """The event's readable name: the calendar's label without "(Thu 26 Nov 09:00, Google)"."""
    text = None
    if label is not None and ref:
        try:
            text = label(str(ref))
        except Exception:
            text = None
    if text and text.endswith(")") and " (" in text:
        text = text.rsplit(" (", 1)[0]
    return str(text or ref or "an event")


def summary(tool: str, args: dict, label=None) -> str:
    """One plain line for the log, e.g. "Move ‘Team sync’ to 10:00".
    label: optional function ref -> readable event name (CalendarTools.label)."""
    a = args if isinstance(args, dict) else {}
    ref = a.get("title_or_id")
    if tool == "move_event":
        line = f"Move ‘{_name(ref, label)}’"
        if _hhmm(a.get("new_start")):
            line += f" to {_hhmm(a.get('new_start'))}"
    elif tool == "add_event":
        line = f"Add ‘{a.get('title') or 'an event'}’"
        if _hhmm(a.get("start")):
            line += f" at {_hhmm(a.get('start'))}"
    elif tool == "add_events":
        n = len(a.get("events") or []) if isinstance(a.get("events"), list) else 0
        line = f"Add {n} events" if n != 1 else "Add 1 event"
    elif tool == "change_event":
        line = f"Change ‘{_name(ref, label)}’"
    elif tool == "delete_event":
        line = f"Delete ‘{_name(ref, label)}’"
    elif tool == "write_file":
        line = f"Write the file {os.path.basename(str(a.get('path') or '')) or 'a file'}"
    elif tool == "new_note":
        line = "Make a new note"
    else:
        line = f"Use {tool}"
    line = " ".join(line.split())                    # no line breaks from odd titles
    return line if len(line) <= MAX_LINE else line[:MAX_LINE - 1] + "…"


def record(vault, tool: str, line: str, outcome: str, at: dt.datetime | None = None) -> int:
    """Add one entry, then drop the oldest past KEEP. Returns the entry's vault id."""
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown outcome {outcome!r}")
    at = at or dt.datetime.now()
    new_id = vault.add(json.dumps({"at": at.isoformat(timespec="seconds"), "tool": str(tool),
                                   "summary": str(line)[:MAX_LINE], "outcome": outcome}), KIND)
    old = vault.items((KIND,))                       # oldest first (by id)
    for m in old[:max(0, len(old) - KEEP)]:
        vault.delete(m.id)
    return new_id


def entries(vault, ids: bool = False) -> list[dict]:
    """The log, newest first. ids=True adds each entry's vault id (for the window's Undo
    button, task 82); the id is the row number, nothing more is stored."""
    out = []
    for m in vault.items((KIND,)):
        try:
            e = json.loads(m.text)
        except (TypeError, ValueError):
            continue
        if isinstance(e, dict):
            row = {k: e.get(k) for k in ("at", "tool", "summary", "outcome")}
            if ids:
                row["id"] = m.id
            out.append(row)
    out.reverse()
    return out


def clear(vault) -> int:
    """Delete every entry. Returns how many were removed."""
    n = 0
    for m in vault.items((KIND,)):
        n += bool(vault.delete(m.id))
    return n

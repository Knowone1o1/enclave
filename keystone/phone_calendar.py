"""Your phone's calendar, sent by the paired phone app (POST /api/phone/calendar).

The phone reads its own calendar (every account on it: Google, Samsung, Outlook, work) for
yesterday .. two weeks ahead and sends titles and times only: no places, notes or guests.
The laptop keeps the latest copy encrypted in the vault (one item of kind "phone_calendar",
replaced on every send), so the ideas can use it right after the next unlock too.

Phone events are read-only for Enclave: it can list them, plan around them and mention them
in ideas, but it never moves, renames or deletes them (they live in the phone's calendar
app). Ideas about a phone event therefore carry no "Do it".
"""
from __future__ import annotations

import datetime as dt
import json

KIND = "phone_calendar"
PREFIX = "phone:"            # ids of phone events in the merged list ("phone:<id>")
MAX_EVENTS = 400
MAX_TITLE = 200


def _one_line(text, limit: int) -> str:
    return " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())[:limit]


def _time(value) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(value))
    if t.tzinfo is not None:                 # the phone sends local time; be lenient anyway
        t = t.astimezone().replace(tzinfo=None)
    return t


def parse(data) -> list[dict]:
    """The phone's JSON -> [{id, title, start, end, all_day, calendar}] sorted by start.
    Raises ValueError when there is no "events" list. Bad single events are skipped."""
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        raise ValueError("no events list")
    out = []
    for e in events[:MAX_EVENTS]:
        if not isinstance(e, dict):
            continue
        try:
            start = _time(e["start"])
            end = _time(e.get("end") or e["start"])
        except (KeyError, TypeError, ValueError):
            continue
        if end < start:
            end = start
        out.append({"id": _one_line(e.get("id") or f"{start:%Y%m%d%H%M}", 80),
                    "title": _one_line(e.get("title"), MAX_TITLE) or "(no title)",
                    "start": start, "end": end, "all_day": bool(e.get("all_day")),
                    "calendar": _one_line(e.get("calendar"), 60)})
    out.sort(key=lambda e: e["start"])
    return out


def _dump(events: list[dict], sent: dt.datetime) -> str:
    return json.dumps({"sent": sent.isoformat(timespec="seconds"),
                       "events": [dict(e, start=e["start"].isoformat(timespec="minutes"),
                                       end=e["end"].isoformat(timespec="minutes")) for e in events]})


def store(vault, events: list[dict], sent: dt.datetime | None = None) -> None:
    """Replace the saved copy (encrypted, like every vault item)."""
    for m in vault.all(KIND):
        vault.delete(m.id)
    vault.add(_dump(events, sent or dt.datetime.now()), kind=KIND)


def load(vault) -> tuple[list[dict], dt.datetime | None]:
    """The last copy the phone sent, or ([], None)."""
    try:
        saved = vault.all(KIND)
        if not saved:
            return [], None
        d = json.loads(saved[-1].text)
        return parse(d), dt.datetime.fromisoformat(d["sent"])
    except Exception:
        return [], None


def ref_is_phone(ref) -> bool:
    return str(ref or "").strip().startswith(PREFIX)


READ_ONLY = ("'{title}' is in your phone's calendar. Enclave can only read that calendar, "
             "so change it in your phone's calendar app.")

"""Health import (task 25a): the day summaries the Enclave Garmin watch widget sends.

The widget (task 25b, Monkey C under watch/) reads the watch itself, builds one small summary
per day and sends it to the Enclave Android app (task 25c), which drops it in data/inbox/ as
garmin_watch_<YYYYMMDD_HHMMSS>.json. No Garmin cloud, no Garmin login. Full format with an
example: docs/GARMIN_WIDGET.md. In short:

    {"source": "garmin-watch", "version": 1, "device": "fr165", "sent": "2026-11-25T08:12:00",
     "days": [{"date": "2026-11-25", "resting_hr": 52, "steps": 8123, ...}, ...]}

Every day field is optional except "date": a field the watch could not read is simply left out.
A value that is not a number, is negative or is impossible (more than 100 Body Battery, more
than 1440 minutes in a day...) is dropped, never guessed. A file with a newer "version" than
this Enclave knows is not imported: it stays in the inbox and the import says why in one plain
sentence. Plain Python, no model, nothing goes on the network.
"""
from __future__ import annotations

import datetime as dt
import math

SOURCE = "garmin-watch"
VERSION = 1             # the newest format this Enclave reads; see docs/GARMIN_WIDGET.md
MAX_DAYS = 14           # the watch queues a few days while the phone is away; more is a bad file

# field -> highest sensible value (all numbers; the lowest is always 0)
NUMBERS = {
    "resting_hr": 250, "steps": 200_000, "stress_avg": 100,
    "body_battery_low": 100, "body_battery_high": 100,
    "vigorous_min": 1440, "moderate_min": 1440,
    "workout_min": 1440, "workout_km": 1000, "workout_hr": 250,
}
TEXTS = ("workout_type",)       # short text, e.g. "running"


class FormatError(ValueError):
    """The file is a watch file, but one we can't read. str(e) is a plain sentence."""


def is_payload(data) -> bool:
    """True for anything the watch widget sent (any version)."""
    return isinstance(data, dict) and data.get("source") == SOURCE


def _num(v):
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _date(v) -> str | None:
    if not isinstance(v, str) or len(v) != 10:
        return None
    try:
        return dt.date.fromisoformat(v).isoformat()
    except ValueError:
        return None


def parse_payload(data) -> dict[str, dict]:
    """A watch file -> {date: {metric: value}} in the same shape as the other health sources.
    Raises FormatError (with a plain sentence) for an unknown version or no usable day."""
    if not is_payload(data):
        raise FormatError("this is not a file from the Enclave watch widget")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise FormatError("the watch file has no format version, so it was not imported")
    if version > VERSION:
        raise FormatError(f"the watch sent format version {version}, but this Enclave only "
                          f"reads up to version {VERSION}; update Enclave, then it will import")
    if version < 1:
        raise FormatError(f"the watch file has an unknown format version ({version})")
    items = data.get("days")
    if not isinstance(items, list) or not items:
        raise FormatError("the watch file has no days in it")
    days: dict[str, dict] = {}
    for item in items[:MAX_DAYS]:
        if not isinstance(item, dict):
            continue
        day = _date(item.get("date"))
        if not day:
            continue
        d = days.setdefault(day, {})          # the same date twice: the later entry wins
        for key, top in NUMBERS.items():
            x = _num(item.get(key))
            if x is not None and 0 <= x <= top:
                d[key] = x
        for key in TEXTS:
            v = item.get(key)
            if isinstance(v, str) and v.strip():
                d[key] = v.strip()[:40]
    if not days:
        raise FormatError("the watch file has no day with a valid date")
    return days

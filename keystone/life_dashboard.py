"""Health import (task 62): the export files of the Life Dashboard Android app.

Life Dashboard (github.com/owen282000/life-dashboard-companion-app, MIT, free on F-Droid) reads
Health Connect on the phone. Under More > Export data it shares two kinds of file:

  * JSON  health_data_<YYYYMMDD_HHMMSS>.json / screen_time_<...>.json
          The same object its webhook sends (docs/webhook.md in that repo):
          {"timestamp", "timezone", "source": "health_connect" | "screen_time",
           "daily_totals": [{"date", "steps", ...}],
           "sleep": [{"session_end_time", "duration_seconds", "stages": [{"stage", ...}]}],
           "resting_heart_rate": [{"bpm", "time"}],
           "heart_rate_variability": [{"heart_rate_variability_millis", "time"}],
           "steps": [{"count", "start_time", "end_time"}],
           "screen_time": [{"date", "apps": [{"package", "name", "minutes"}]}], ...}
  * CSV   the same records as one table (DataExportCsv.kt): header "data_type,<fields...>",
          one row per record, nested values (sleep stages, apps) as JSON in their cell.

Every time in the file is UTC. We put a record on the local day it happened on, using the
file's "timezone" when this computer knows it, otherwise this computer's own time zone
(Windows has no time zone database without the tzdata package; the CSV has no "timezone").

What we keep per day (plain Python, no model):
  sleep_hours  time asleep in the longest sleep session that ended that day (dated by the
               morning, like Garmin); asleep = light + deep + rem + "sleeping" stages, or the
               whole session when it has no stages. Naps and duplicate copies don't add up.
  resting_hr   the last resting heart rate reading of the day
  hrv          average RMSSD (ms) of the day's HRV readings
  steps        Health Connect's own daily total (counts phone + watch once); the raw step
               records are only added up for a day that has no total.
  screen_time  {"App name": minutes} from a screen_time export
Nothing goes on the network: this only reads a file that is already in data/inbox/.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import math

SOURCES = ("health_connect", "screen_time")
_ASLEEP = {"light", "deep", "rem", "sleeping"}


def is_payload(data) -> bool:
    """True for a Life Dashboard JSON export (or webhook payload)."""
    return (isinstance(data, dict) and data.get("source") in SOURCES
            and isinstance(data.get("app_version"), str))


def is_csv(text: str) -> bool:
    first = text.lstrip("﻿").split("\n", 1)[0].strip()
    return first == "data_type" or first.startswith("data_type,")


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _zone(name):
    """The file's IANA zone, or None (= this computer's local time)."""
    if not isinstance(name, str) or not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                 # unknown name, or no tz database (Windows without tzdata)
        return None


def _when(value) -> dt.datetime | None:
    """'2026-10-04T06:12:00Z' (0, 3, 6 or 9 decimals) -> aware UTC datetime."""
    if not isinstance(value, str) or len(value) < 19:
        return None
    try:
        base = dt.datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return base.replace(tzinfo=dt.timezone.utc)


def _here():
    """This computer's own time zone (separate so tests can pin it)."""
    return dt.datetime.now().astimezone().tzinfo


def _local_day(value, zone) -> str | None:
    t = _when(value)
    if t is None:
        return None
    return t.astimezone(zone or _here()).date().isoformat()


def _list(payload: dict, key: str) -> list[dict]:
    value = payload.get(key)
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _asleep_hours(session: dict) -> float | None:
    stages = session.get("stages")
    if isinstance(stages, list) and stages:
        secs = sum(_num(s.get("duration_seconds")) or 0 for s in stages
                   if isinstance(s, dict) and s.get("stage") in _ASLEEP)
        if secs > 0:
            return secs / 3600
    total = _num(session.get("duration_seconds"))
    return total / 3600 if total and total > 0 else None


def parse_payload(payload: dict) -> dict[str, dict]:
    """One Life Dashboard export (already loaded JSON) -> {date: {metric: value}}.
    Raises ValueError if there is not a single dated value in it."""
    if not isinstance(payload, dict):
        raise ValueError("not a Life Dashboard export")
    zone = _zone(payload.get("timezone"))
    days: dict[str, dict] = {}

    best_sleep: dict[str, float] = {}
    for s in _list(payload, "sleep"):
        day, hours = _local_day(s.get("session_end_time"), zone), _asleep_hours(s)
        if day and hours is not None and 0 < hours <= 24:
            best_sleep[day] = max(best_sleep.get(day, 0), hours)
    for day, hours in best_sleep.items():
        days.setdefault(day, {})["sleep_hours"] = hours

    last_rhr: dict[str, tuple] = {}
    for r in _list(payload, "resting_heart_rate"):
        day, bpm = _local_day(r.get("time"), zone), _num(r.get("bpm"))
        if day and bpm is not None and 20 <= bpm <= 250:
            key = (str(r.get("time")), bpm)
            last_rhr[day] = max(last_rhr.get(day, key), key)
    for day, (_, bpm) in last_rhr.items():
        days.setdefault(day, {})["resting_hr"] = bpm

    hrv: dict[str, list] = {}
    for r in _list(payload, "heart_rate_variability"):
        if "bucket_start" in r:       # sent as averages per time window
            day, ms = _local_day(r.get("bucket_start"), zone), _num(r.get("avg"))
        else:
            day, ms = _local_day(r.get("time"), zone), _num(r.get("heart_rate_variability_millis"))
        if day and ms is not None and 0 < ms <= 500:
            hrv.setdefault(day, []).append(ms)
    for day, values in hrv.items():
        days.setdefault(day, {})["hrv"] = sum(values) / len(values)

    totals = {}
    for t in _list(payload, "daily_totals"):
        steps = _num(t.get("steps"))
        if isinstance(t.get("date"), str) and steps is not None and 0 <= steps <= 200_000:
            totals[t["date"][:10]] = steps
    raw_steps: dict[str, float] = {}
    for r in _list(payload, "steps"):
        start = r.get("bucket_start", r.get("start_time"))
        day = _local_day(start, zone)
        n = _num(r.get("total") if "bucket_start" in r else r.get("count"))
        if day and n is not None and n >= 0:
            raw_steps[day] = raw_steps.get(day, 0) + n
    for day, steps in {**{d: s for d, s in raw_steps.items() if s <= 200_000}, **totals}.items():
        days.setdefault(day, {})["steps"] = steps

    for st in _list(payload, "screen_time"):
        day = st.get("date")
        apps = st.get("apps")
        if not isinstance(day, str) or not isinstance(apps, list):
            continue
        minutes = {}
        for a in apps:
            if not isinstance(a, dict):
                continue
            name = a.get("name") or a.get("package")
            m = _num(a.get("minutes"))
            if isinstance(name, str) and name.strip() and m is not None:
                minutes[name.strip()] = minutes.get(name.strip(), 0) + m
        if minutes:
            days.setdefault(day[:10], {})["screen_time"] = minutes

    if not days:
        raise ValueError("no dated health values in this Life Dashboard export")
    return days


_NESTED = ("stages", "apps")          # cells that hold JSON in the CSV export


def parse_csv(text: str) -> dict[str, dict]:
    """The CSV export: rows back into {data_type: [records]}, then parse_payload."""
    rows = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    payload: dict[str, list] = {}
    for row in rows:
        kind = (row.get("data_type") or "").strip()
        if not kind:
            continue
        rec = {}
        for k, v in row.items():
            if not isinstance(k, str) or k == "data_type" or v in (None, ""):
                continue
            if k in _NESTED:
                try:
                    v = json.loads(v)
                except ValueError:
                    continue
            rec[k] = v
        payload.setdefault(kind, []).append(rec)
    return parse_payload(payload)

"""Health import: turn files dropped in data/inbox/ into one summary per day.

Plain Python, no model. Supported files:
  * generic CSV with a header  date,metric,value   (e.g. 2026-11-21,sleep_hours,6.5)
  * Android Health Connect, exported as CSV by the Health.md app
    (header Date,Category,Metric,Value,Unit,Timestamp; see docs/RESEARCH.md)
  * Garmin Connect data export: the whole .zip, or its JSON files
      - UDSFile_*.json                 daily steps, resting heart rate, intensity minutes
                                       and Body Battery lowest/highest
      - *_sleepData.json               sleep stages per night
      - DI-Connect-Uploaded-Files/*.zip  zips of FIT files (wellness/monitoring + sleep;
        workout files are skipped), read with keystone/fit.py
  * single .fit files, e.g. copied from the watch's GARMIN/Monitor or GARMIN/Sleep folder
    over USB. FIT numbers only fill gaps: the JSON day summaries win when both exist.
  * enclave*.json from the Enclave Android app (task 37): one day, or {"days": [...]},
    already in our summary shape, plus "screen_time": {"Instagram": 74, ...} (minutes).
    See parse_enclave_json for the exact format.
  * Life Dashboard exports (task 62): health_data_*.json / .csv and screen_time_*.json / .csv
    from the free Life Dashboard Android app (Health Connect). See keystone/life_dashboard.py.
  * garmin_watch*.json from the Enclave Garmin watch widget (task 25), via the phone. See
    keystone/garmin_watch.py and docs/GARMIN_WIDGET.md. A newer format version than we know
    stays in the inbox, with a plain sentence in the import result's "notes".

Each day is stored in the vault as kind "health", text = JSON like
  {"date": "2026-11-21", "sleep_hours": 6.4, "resting_hr": 52, "steps": 8123,
   "vigorous_min": 40, "moderate_min": 20, "body_battery_low": 15, "body_battery_high": 70}
Only the fields a source has are filled in (the workout and Body Battery ones come from
the Garmin daily summary, or from the generic CSV).
A file is deleted after it was imported. Files we don't understand stay put
and are reported, so nothing is thrown away by mistake.
"""
from __future__ import annotations

import csv
import io
import datetime as dt
import json
import math
import os
import re
import zipfile

from . import fit, garmin_watch, life_dashboard
from .vault import Vault

KIND = "health"
METRICS = ("sleep_hours", "resting_hr", "steps",
           "vigorous_min", "moderate_min", "body_battery_low", "body_battery_high",
           # task 28: from a real Garmin watch export
           "hrv", "hrv_base_low", "hrv_base_high", "sleep_score", "stress_avg",
           "workout_min", "workout_km", "workout_hr", "workout_te")
TEXT_METRICS = ("hrv_status", "workout_type")    # stored as short text, not rounded

# Where a day's numbers came from (Sam 2026-11-24: every piece of data gets a source).
# Stored on each day as "sources": [...] plus "updated": "YYYY-MM-DD HH:MM", and shown by
# describe_days, so the model can say where a number came from instead of guessing.
SRC_PHONE = "phone app (Health Connect + screen time)"
SRC_GARMIN = "Garmin export"
SRC_CSV = "health CSV file"
SRC_DEMO = "demo data"
SRC_LIFE_DASHBOARD = "Life Dashboard"
SRC_WATCH = "Garmin watch (Enclave widget)"


def source_of(filename: str) -> str:
    """The source name for a file dropped in the inbox."""
    low = os.path.basename(filename).lower()
    if low.startswith("enclave") and low.endswith(".json"):
        return SRC_PHONE
    if low.startswith(("health_data_", "screen_time_")) and low.endswith((".json", ".csv")):
        return SRC_LIFE_DASHBOARD
    if low.startswith("garmin_watch") and low.endswith(".json"):
        return SRC_WATCH
    if low.endswith(".csv"):
        return SRC_CSV
    return SRC_GARMIN                 # .zip, UDSFile/sleep/activity JSON, .fit
SCREEN_APPS = 10          # screen time: keep the 10 most-used apps per day (minutes each)
_ONE_DECIMAL = ("sleep_hours", "workout_km", "workout_te")

# names people (and export apps) use for the same thing in the generic CSV
_ALIASES = {
    "sleep_hours": "sleep_hours", "sleep": "sleep_hours", "sleep_h": "sleep_hours",
    "sleep_minutes": "sleep_minutes", "sleep_min": "sleep_minutes",
    "resting_hr": "resting_hr", "resting_heart_rate": "resting_hr", "rhr": "resting_hr",
    "steps": "steps", "step_count": "steps",
    "vigorous_min": "vigorous_min", "vigorous_minutes": "vigorous_min",
    "moderate_min": "moderate_min", "moderate_minutes": "moderate_min",
    "body_battery_low": "body_battery_low", "body_battery_min": "body_battery_low",
    "body_battery_high": "body_battery_high", "body_battery_max": "body_battery_high",
}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _day(value) -> str | None:
    """Garmin writes calendarDate as "2026-11-21" or {"date": "2026-11-21"}."""
    if isinstance(value, dict):
        value = value.get("date")
    if isinstance(value, str) and _DATE.match(value):
        return value[:10]
    return None


def _num(v):
    """A finite number, or None. "inf"/"nan" (or JSON Infinity/NaN) count as no number."""
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


# ---------------- parsers: each returns {date: {metric: value}}
def parse_csv(text: str) -> dict[str, dict]:
    rows = csv.DictReader(io.StringIO(text))
    cols = {f.strip().lower() for f in rows.fieldnames or []}
    if {"date", "metric", "value"} - cols:
        raise ValueError("CSV needs the columns date,metric,value")
    if {"category", "unit"} <= cols:          # Health.md (Android Health Connect) export
        return parse_healthmd_csv(rows)
    days: dict[str, dict] = {}
    for row in rows:
        # extra cells end up under the key None as a list: ignore them
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if isinstance(k, str)}
        day, metric, value = _day(row["date"]), _ALIASES.get(row["metric"].lower()), _num(row["value"])
        if not day or not metric or value is None:
            continue
        d = days.setdefault(day, {})
        if metric == "sleep_minutes":
            metric, value = "sleep_hours", value / 60
        if metric == "steps":                 # several step rows on one day add up
            d["steps"] = d.get("steps", 0) + value
        else:
            d[metric] = value
    return days


# Health.md CSV: (category, metric) -> our metric. Rows are daily totals, so a value
# replaces (never adds to) the one before. Sleep "Total Duration" is time asleep, without
# awake time; the row's date is the morning the night ended (like Garmin's calendarDate).
_HEALTHMD = {
    ("sleep", "total duration"): "sleep_hours",
    ("activity", "steps"): "steps",
    ("heart", "resting heart rate"): "resting_hr",
}
_TO_HOURS = {"seconds": 1 / 3600, "s": 1 / 3600, "minutes": 1 / 60, "min": 1 / 60,
             "hours": 1, "h": 1}


def parse_healthmd_csv(rows) -> dict[str, dict]:
    """CSV from the Health.md Android app: Date,Category,Metric,Value,Unit,Timestamp.
    Only the daily rows are used; rows with a Timestamp are single samples (heart-rate
    readings, sleep stages) and are skipped."""
    days: dict[str, dict] = {}
    for row in rows:
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if isinstance(k, str)}
        if row.get("timestamp"):
            continue
        metric = _HEALTHMD.get((row["category"].lower(), row["metric"].lower()))
        day, value = _day(row["date"]), _num(row["value"])
        if not day or not metric or value is None:
            continue
        if metric == "sleep_hours":
            factor = _TO_HOURS.get(row["unit"].lower())
            if factor is None:                # a unit we don't know: don't guess
                continue
            value *= factor
        days.setdefault(day, {})[metric] = value
    return days


def parse_garmin_uds(records: list) -> dict[str, dict]:
    days: dict[str, dict] = {}
    for r in records:
        day = _day(r.get("calendarDate"))
        if not day:
            continue
        d = days.setdefault(day, {})
        if _num(r.get("totalSteps")) is not None:
            d["steps"] = _num(r["totalSteps"])
        rhr = _num(r.get("restingHeartRate")) or _num(r.get("currentDayRestingHeartRate"))
        if rhr:
            d["resting_hr"] = rhr
        for src, ours in (("vigorousIntensityMinutes", "vigorous_min"),
                          ("moderateIntensityMinutes", "moderate_min")):
            if _num(r.get(src)) is not None:
                d[ours] = _num(r[src])
        d.update(_body_battery(r.get("bodyBattery")))
        stress = _stress_avg(r.get("allDayStress"))
        if stress is not None:
            d["stress_avg"] = stress
    return days


def _stress_avg(st) -> float | None:
    """UDSFile "allDayStress": {"aggregatorList": [{"type": "TOTAL", "averageStressLevel": 40}, ...]}.
    Garmin uses -1/-2 for 'not enough data'."""
    for a in (st.get("aggregatorList") if isinstance(st, dict) else None) or []:
        if isinstance(a, dict) and a.get("type") == "TOTAL":
            v = _num(a.get("averageStressLevel"))
            return v if v is not None and 0 <= v <= 100 else None
    return None


_BB_TYPES = {"LOWEST": "body_battery_low", "HIGHEST": "body_battery_high"}


def _body_battery(bb) -> dict:
    """UDSFile "bodyBattery": {"bodyBatteryStatList": [{"bodyBatteryStatType": "HIGHEST",
    "statsValue": 72, ...}, ...]}. We keep the day's LOWEST and HIGHEST values."""
    out = {}
    stats = bb.get("bodyBatteryStatList") if isinstance(bb, dict) else None
    for st in stats if isinstance(stats, list) else []:
        if not isinstance(st, dict):
            continue
        ours, value = _BB_TYPES.get(st.get("bodyBatteryStatType")), _num(st.get("statsValue"))
        if ours and value is not None and 0 <= value <= 100:
            out[ours] = value
    return out


def parse_garmin_sleep(records: list) -> dict[str, dict]:
    days: dict[str, dict] = {}
    for r in records:
        day = _day(r.get("calendarDate"))
        secs = sum(_num(r.get(k)) or 0 for k in ("deepSleepSeconds", "lightSleepSeconds", "remSleepSeconds"))
        if day and secs > 0:                  # nights Garmin couldn't measure have no stage seconds
            days[day] = {"sleep_hours": secs / 3600}
            score = _num((r.get("sleepScores") or {}).get("overallScore")) if isinstance(r.get("sleepScores"), dict) else None
            if score is not None and 0 <= score <= 100:
                days[day]["sleep_score"] = score
    return days


def parse_garmin_health_status(records: list) -> dict[str, dict]:
    """*_healthStatusData.json: per day a "metrics" list; we keep HRV (overnight average, ms)
    with the user's own baseline range and Garmin's status (IN_RANGE / LOW / HIGH)."""
    days: dict[str, dict] = {}
    for r in records if isinstance(records, list) else []:
        day = _day(r.get("calendarDate")) if isinstance(r, dict) else None
        for m in (r.get("metrics") or []) if day else []:
            if not isinstance(m, dict) or m.get("type") != "HRV":
                continue
            v = _num(m.get("value"))
            if v is None or not 0 < v < 400:
                continue
            d = days.setdefault(day, {"hrv": v})
            lo, hi = _num(m.get("baselineLowerLimit")), _num(m.get("baselineUpperLimit"))
            if lo and hi and lo < hi:
                d["hrv_base_low"], d["hrv_base_high"] = lo, hi
            status = m.get("status")
            if isinstance(status, str) and status.isupper() and len(status) < 20:
                d["hrv_status"] = status
    return days


_SPORT = {"running": "run", "treadmill_running": "treadmill run", "trail_running": "trail run",
          "cycling": "ride", "indoor_cycling": "indoor ride", "road_biking": "ride",
          "lap_swimming": "swim", "swimming": "swim", "open_water_swimming": "swim",
          "walking": "walk", "hiking": "hike", "indoor_cardio": "cardio workout",
          "strength_training": "strength workout"}


def parse_garmin_activities(data) -> dict[str, dict]:
    """*_summarizedActivities.json: [{"summarizedActivitiesExport": [activity, ...]}].
    Per day we keep the hardest workout (highest aerobic training effect, then longest).
    Units in the export: duration in ms, distance in cm, startTimeLocal = local wall time in ms."""
    acts = []
    for block in data if isinstance(data, list) else []:
        if isinstance(block, dict) and isinstance(block.get("summarizedActivitiesExport"), list):
            acts += block["summarizedActivitiesExport"]
    best: dict[str, tuple] = {}
    for a in acts:
        if not isinstance(a, dict):
            continue
        t = _num(a.get("startTimeLocal"))
        if t is None:
            continue
        try:
            day = dt.datetime.fromtimestamp(t / 1000, dt.timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            continue
        mins = (_num(a.get("duration")) or 0) / 60000
        te = _num(a.get("aerobicTrainingEffect")) or 0
        if mins <= 0 or mins > 24 * 60:
            continue
        key = (te, mins)
        if day in best and best[day][0] >= key:
            continue
        w = {"workout_type": _SPORT.get(str(a.get("activityType")), str(a.get("activityType") or "workout").replace("_", " ")),
             "workout_min": mins}
        km = (_num(a.get("distance")) or 0) / 100000
        if 0 < km < 1000:
            w["workout_km"] = km
        if _num(a.get("avgHr")):
            w["workout_hr"] = _num(a["avgHr"])
        if te:
            w["workout_te"] = te
        best[day] = (key, w)
    return {day: w for day, (_, w) in best.items()}


# Enclave Android app (task 37): names it may use for exercise / sleep, mapped to ours
_APP_ALIASES = {**_ALIASES, "exercise_min": "workout_min", "exercise_type": "workout_type",
                "exercise_km": "workout_km"}
# highest believable value per metric in an app file; above it (or below 0) it is dropped
_APP_MAX = {"sleep_hours": 24, "resting_hr": 250, "steps": 200_000, "vigorous_min": 1440,
            "moderate_min": 1440, "body_battery_low": 100, "body_battery_high": 100,
            "hrv": 500, "hrv_base_low": 500, "hrv_base_high": 500, "sleep_score": 100,
            "stress_avg": 100, "workout_min": 1440, "workout_km": 1000, "workout_hr": 250,
            "workout_te": 5}


def _screen_time(raw) -> dict | None:
    """{"Instagram": 74, ...} -> the SCREEN_APPS biggest apps, whole minutes, short names.
    Bad entries (no name, not a number, negative, more than a day) are dropped."""
    if not isinstance(raw, dict):
        return None
    apps = {}
    for app, mins in raw.items():
        m = _num(mins)
        if not isinstance(app, str) or not app.strip() or m is None or not 0 < m <= 24 * 60:
            continue
        name = app.strip()[:40]
        apps[name] = apps.get(name, 0) + m
    top = sorted(apps.items(), key=lambda kv: (-kv[1], kv[0]))[:SCREEN_APPS]
    return {k: int(round(v)) for k, v in top} or None


def parse_enclave_json(data) -> dict[str, dict]:
    """JSON written by the Enclave Android app. Accepted shapes:
         {"date": "2026-11-21", "sleep_hours": 6.4, "steps": 8123, "resting_hr": 52,
          "workout_type": "running", "workout_min": 42, "workout_km": 7.1,
          "screen_time": {"Instagram": 74, "YouTube": 30}}
       {"days": [<day>, ...]}   or just   [<day>, ...]
    Extra keys ("source", "version", ...) are ignored. Like Garmin, sleep is dated by the
    morning the night ended. A value that is not a finite number, is negative, or is above
    _APP_MAX (e.g. sleep over 24 h, more than 1440 minutes) is dropped, never guessed.
    Raises ValueError if there is not a single dated day."""
    if isinstance(data, dict) and isinstance(data.get("days"), list):
        data = data["days"]
    items = data if isinstance(data, list) else [data]
    days: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict) or not _day(item.get("date")):
            continue
        d = days.setdefault(_day(item["date"]), {})
        for key, value in item.items():
            metric = _APP_ALIASES.get(str(key).lower(), str(key).lower())
            x = _num(value)
            if metric == "sleep_minutes" and x is not None:
                metric, x = "sleep_hours", x / 60
            if metric in METRICS and x is not None:
                if 0 <= x <= _APP_MAX.get(metric, math.inf):
                    d[metric] = x
            elif metric in TEXT_METRICS and isinstance(value, str) and value.strip():
                d[metric] = value.strip()
        apps = _screen_time(item.get("screen_time"))
        if apps:
            d["screen_time"] = apps
    if not days:
        raise ValueError("no dated day in this Enclave JSON")
    return days


def parse_file(name: str, data: bytes) -> dict[str, dict] | None:
    """Parse one file by its name. None = not a format we know."""
    base = os.path.basename(name)
    low = base.lower()
    if low.endswith(".zip"):
        return _parse_zip(io.BytesIO(data))
    if low.endswith(".csv"):
        text = data.decode("utf-8-sig")
        if life_dashboard.is_csv(text):
            return life_dashboard.parse_csv(text)
        return parse_csv(text)
    if low.endswith(".json") and base.startswith("UDSFile"):
        return parse_garmin_uds(json.loads(data))
    if low.endswith("_sleepdata.json"):
        return parse_garmin_sleep(json.loads(data))
    if low.endswith("_healthstatusdata.json"):
        return parse_garmin_health_status(json.loads(data))
    if low.endswith("_summarizedactivities.json"):
        return parse_garmin_activities(json.loads(data))
    if low.endswith(".fit"):
        return fit.daily_health(data)
    if low.endswith(".json") and low.startswith("enclave"):
        return parse_enclave_json(json.loads(data))
    if low.endswith(".json") and low.startswith(("health_data_", "screen_time_")):
        payload = json.loads(data)
        if life_dashboard.is_payload(payload):
            return life_dashboard.parse_payload(payload)
    if low.endswith(".json") and low.startswith("garmin_watch"):
        return garmin_watch.parse_payload(json.loads(data))
    return None


def parse_path(path: str) -> dict[str, dict] | None:
    """Parse one file on disk. A zip is opened from its path, so only the small
    JSON/CSV files inside are read into memory (a Garmin export can be GBs)."""
    if path.lower().endswith(".zip"):
        return _parse_zip(path)
    with open(path, "rb") as fh:
        return parse_file(path, fh.read())


def _parse_zip(src) -> dict[str, dict] | None:
    parts = _zip_parts(src)
    if parts is None:
        return None
    days, fit_days = parts
    _merge(days, fit_days, gentle=True)
    return days


# anything a corrupted FIT file could raise; one bad file must never sink a whole export
_FIT_ERRORS = (ValueError, TypeError, OverflowError, OSError)


def _zip_parts(src, depth=0) -> tuple[dict, dict] | None:
    """Read the Garmin export zip (a path or file object); nothing is extracted to disk.
    Zips inside it (the FIT files) are streamed from the outer zip, never read whole.
    Returns (days from JSON/CSV, days from FIT files), or None if nothing was known."""
    days, fit_days, known = {}, {}, False
    with zipfile.ZipFile(src) as z:
        for info in z.infolist():
            low = info.filename.lower()
            if low.endswith(".zip"):
                if depth > 0:
                    continue                  # Garmin nests one level deep; don't go further
                with z.open(info) as inner:
                    try:
                        parts = _zip_parts(inner, depth + 1)
                    except zipfile.BadZipFile:
                        parts = None
                if parts is not None:
                    known = True
                    _merge(days, parts[0])
                    _merge(fit_days, parts[1], gentle=True)
                continue
            if not low.endswith((".json", ".csv", ".fit")):
                continue
            try:
                parsed = parse_file(info.filename, z.read(info))
            except _FIT_ERRORS:
                if not low.endswith(".fit"):
                    raise
                parsed = None                 # one broken FIT among thousands: skip it
            if parsed is not None:
                known = True
                _merge(fit_days if low.endswith(".fit") else days, parsed, gentle=low.endswith(".fit"))
    return (days, fit_days) if known else None


def _merge(into: dict, new: dict, gentle: bool = False):
    """Add `new` days to `into`. Normally the new values win. gentle (FIT data):
    only fill metrics that are missing, except steps, where the highest count wins
    (a monitoring file holds the steps so far that day)."""
    for day, metrics in new.items():
        d = into.setdefault(day, {})
        if not gentle:
            d.update(metrics)
            continue
        for k, v in metrics.items():
            d[k] = max(d.get(k, 0), v) if k == "steps" else d.get(k, v)


# ---------------- vault
META = ("sources", "updated")        # where/when a day came from, not health numbers


def summaries(vault: Vault, meta: bool = False) -> dict[str, dict]:
    """All stored day summaries, {date: summary}. meta=True keeps "sources"/"updated"."""
    out = {}
    for m in vault.all(KIND):
        d = json.loads(m.text)
        if not meta:
            d = {k: v for k, v in d.items() if k not in META}
        out[d["date"]] = d
    return out


def _store(vault: Vault, days: dict[str, dict], fit_days: dict[str, dict] | None = None,
           sources: str | dict[str, set] | None = None):
    """Save day summaries. `days` add to / override what is stored; `fit_days` only
    fill gaps (and raise the step count), so a FIT file never undoes a Garmin summary.
    `sources`: one source name for every day, or {day: {names}}; added to what the day
    already lists, with the time it was saved."""
    existing = {json.loads(m.text)["date"]: m for m in vault.all(KIND)}
    fit_days = fit_days or {}
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    for day in sorted(set(days) | set(fit_days)):
        summary = {"date": day}
        if day in existing:
            summary.update(json.loads(existing[day].text))
        new_src = ({sources} if isinstance(sources, str)
                   else set((sources or {}).get(day, ())))
        old_src = summary.get("sources")
        old_src = {x for x in old_src if isinstance(x, str)} if isinstance(old_src, list) else set()
        summary["sources"] = sorted(old_src | new_src) or ["unknown"]
        summary["updated"] = now
        merged = {k: v for k, v in summary.items() if k in METRICS or k in TEXT_METRICS}
        _merge({day: merged}, {day: days.get(day, {})})
        _merge({day: merged}, {day: fit_days.get(day, {})}, gentle=True)
        for k in METRICS:
            if k in merged and isinstance(merged[k], (int, float)):
                v = merged[k]
                summary[k] = round(v, 1) if k in _ONE_DECIMAL else int(round(v))
        for k in TEXT_METRICS:
            if isinstance(merged.get(k), str):
                summary[k] = merged[k][:40]
        apps = _screen_time(days.get(day, {}).get("screen_time") or summary.get("screen_time"))
        if apps:                              # a new export replaces that day's screen time
            summary["screen_time"] = apps
        else:
            summary.pop("screen_time", None)
        text = json.dumps(summary, sort_keys=True)    # built in full before the old row goes
        if day in existing:
            vault.delete(existing[day].id)
        vault.add(text, kind=KIND)


def store_days(vault: Vault, days: dict[str, dict], source: str = SRC_PHONE) -> None:
    """Save parsed day summaries (e.g. sent by the phone app, task 52) like an inbox import."""
    _store(vault, days, sources=source)


def import_inbox(inbox: str, vault: Vault) -> dict:
    """Import every known file in `inbox`.
    Returns {"days": [...], "skipped": [...], "not_deleted": [...]} (file names only), plus
    "notes" (one plain sentence per skipped file, never file contents) when we know why."""
    result = {"days": [], "skipped": [], "not_deleted": []}
    if not os.path.isdir(inbox):
        return result
    days: dict[str, dict] = {}
    fit_days: dict[str, dict] = {}
    day_src: dict[str, set] = {}
    done = []
    paths = []
    for root, dirs, files in os.walk(inbox):          # also inside folders, e.g. DI_CONNECT/
        dirs.sort()
        paths += [os.path.join(root, f) for f in sorted(files)]
    for path in paths:
        name = os.path.basename(path)
        try:
            if name.lower().endswith(".zip"):
                parts = _zip_parts(path)
            else:
                parsed = parse_path(path)
                is_fit = name.lower().endswith(".fit")
                parts = None if parsed is None else ({}, parsed) if is_fit else (parsed, {})
        except garmin_watch.FormatError as e:        # e.g. a newer watch format: say why
            result["skipped"].append(name)
            result.setdefault("notes", []).append(f"{name}: {e}.")
            continue
        except (ValueError, KeyError, AttributeError, TypeError, OSError, OverflowError,
                zipfile.BadZipFile):
            parts = None                      # (UnicodeDecodeError/JSON errors are ValueErrors)
        if parts is None:
            result["skipped"].append(name)
            continue
        _merge(days, parts[0])
        _merge(fit_days, parts[1], gentle=True)
        for day in set(parts[0]) | set(parts[1]):
            day_src.setdefault(day, set()).add(source_of(name))
        done.append(path)
    _store(vault, days, fit_days, day_src)    # save first, delete the raw files after
    for path in done:
        try:
            os.remove(path)
        except OSError:                       # e.g. open in another program on Windows;
            result["not_deleted"].append(os.path.basename(path))  # re-import is harmless
    for root, dirs, files in os.walk(inbox, topdown=False):   # tidy folders left empty
        if root != inbox and not os.listdir(root):
            try:
                os.rmdir(root)
            except OSError:
                pass
    result["days"] = sorted(set(days) | set(fit_days))
    return result


_LABELS = [("sleep_hours", "sleep {:.1f} h"), ("resting_hr", "resting HR {:.0f}"),
           ("steps", "{:,.0f} steps"), ("body_battery_high", "Body Battery peak {:.0f}"),
           ("body_battery_low", "low {:.0f}"), ("vigorous_min", "{:.0f} vigorous min"),
           ("moderate_min", "{:.0f} moderate min"), ("hrv", "HRV {:.0f} ms"),
           ("sleep_score", "sleep score {:.0f}"), ("stress_avg", "avg stress {:.0f}")]


def describe_days(vault: Vault, days: int = 7, date: str | None = None) -> str:
    """Plain-text health summary for the chat (read-only): one line per day, newest first.
    `date` (YYYY-MM-DD) = just that day; otherwise the last `days` days that have data."""
    allv = summaries(vault, meta=True)
    if not allv:
        return "No health data imported yet."
    if date:
        picked = [date] if date in allv else []
        if not picked:
            return f"No health data for {date}. Data exists from {min(allv)} to {max(allv)}."
    else:
        picked = sorted(allv, reverse=True)[:max(1, min(int(days or 7), 60))]
    lines = []
    for d in picked:
        v = allv[d]
        bits = []
        for key, fmt in _LABELS:
            x = v.get(key)
            if isinstance(x, (int, float)):
                bits.append(fmt.format(x))
        if isinstance(v.get("hrv_status"), str) and "hrv" in v:
            bits.append(f"HRV status {v['hrv_status'].replace('_', ' ').lower()}"
                        + (f" (your normal {v['hrv_base_low']:.0f}-{v['hrv_base_high']:.0f})"
                           if "hrv_base_low" in v and "hrv_base_high" in v else ""))
        if isinstance(v.get("workout_type"), str):
            w = v["workout_type"]
            if "workout_km" in v:
                w = f"{v['workout_km']:.1f} km {w}"
            if "workout_min" in v:
                w += f", {v['workout_min']:.0f} min"
            if "workout_hr" in v:
                w += f", avg HR {v['workout_hr']:.0f}"
            bits.append("workout: " + w)
        apps = v.get("screen_time")
        if isinstance(apps, dict) and apps:
            apps = {a: m for a, m in apps.items() if isinstance(m, (int, float))}
            total = sum(apps.values())
            biggest = sorted(apps.items(), key=lambda kv: -kv[1])[:3]   # stored sorted by name
            top = ", ".join(f"{a} {m:.0f} min" for a, m in biggest)
            bits.append(f"phone screen time {total // 60:.0f} h {total % 60:.0f} min ({top})")
        lines.append(f"{d}: " + (", ".join(bits) or "no values"))
    # Source: said once when every day has the same one (cheap for the model to read),
    # per day only when they differ.
    srcs = {d: _source_text(allv[d]) for d in picked}
    if len(set(srcs.values())) == 1:
        newest = max((allv[d].get("updated", "") for d in picked), default="")
        head = f"[Source: {srcs[picked[0]]}" + (f", sent {newest}" if newest else "") + "]"
    else:
        head = "[Source: per day, in brackets]"
        lines = [f"{line} [{srcs[d]}]" for line, d in zip(lines, picked)]
    lines.insert(0, head)
    lines.append("(Sleep is dated by the morning you woke up.)")
    return "\n".join(lines)


def _source_text(day: dict) -> str:
    src = day.get("sources")
    if isinstance(src, list) and src and src != ["unknown"]:
        return " + ".join(str(x) for x in src)
    return "imported before sources were recorded"


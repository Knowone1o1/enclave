"""Weather-proof your run (backlog task 31).

A run/ride/outdoor training today or tomorrow, and the forecast at that hour is bad (rain
>= 60 %, feels-like >= 28 °C or wind >= 40 km/h) -> offer to move it to the best free hour
between 07:00 and 20:00 that day. "Do it" is a normal move_event, so it goes through the
approval gate like every other idea.

Privacy: this is Enclave's first call to the internet, so it is OFF unless config.json has
"weather": true. Only the home location leaves the laptop, rounded to 2 decimals (about
1 km). Nothing about the user's calendar or health is sent. The forecast is kept in memory
only (never on disk) and fetched at most once per hour. Offline -> no weather idea, no error.

Forecast: Open-Meteo (free, no key). Its free API is for non-commercial use only: a paid
plan is needed before Enclave is sold.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.parse
import urllib.request

from . import netlog

API = "https://api.open-meteo.com/v1/forecast"
TIMEOUT = 5              # seconds; offline must never slow the check down for long
RETRY_SECS = 600         # after a failed fetch, wait 10 min before trying again
RAIN_PCT, HOT_C, WIND_KMH = 60, 28, 40
FIRST_HOUR, LAST_HOUR = 7, 20          # a moved session starts between 07:00 and 20:00
# Outdoor sports only (no gym, swim or treadmill). "run" doesn't count in "dry run"/"run through".
OUTDOOR = re.compile(r"(?<!dry )\brun\b(?![\s-]*through)|\b(running|jog|jogging|long run|"
                     r"intervals?|tempo|fartlek|hills?|ride|bike|cycling|cycle|hike|hiking|"
                     r"football|soccer|tennis|outdoor)\b", re.I)
INDOOR = re.compile(r"\b(indoor|treadmill|gym|turbo|zwift|spinning|swim|pool)\b", re.I)


# ---------------- home location
def parse_location(text) -> tuple[float, float] | None:
    """'52.37, 4.90' -> (52.37, 4.9). None if it isn't a valid lat, lon pair."""
    nums = re.findall(r"-?\d+(?:\.\d+)?", str(text or ""))
    if len(nums) != 2:
        return None
    lat, lon = float(nums[0]), float(nums[1])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return round(lat, 2), round(lon, 2)


# ---------------- forecast
def forecast_url(lat: float, lon: float) -> str:
    q = {"latitude": f"{lat:.2f}", "longitude": f"{lon:.2f}",
         "hourly": "precipitation_probability,apparent_temperature,wind_speed_10m",
         "timezone": "auto", "forecast_days": 2}
    return API + "?" + urllib.parse.urlencode(q)


def _fetch(url: str) -> dict:
    with netlog.urlopen(url, "Weather forecast", timeout=TIMEOUT) as r:
        return json.loads(r.read())


def parse(data: dict) -> dict[dt.datetime, dict]:
    """Open-Meteo's hourly arrays -> {hour: {"rain": %, "feels": °C, "wind": km/h}}."""
    h = (data or {}).get("hourly") or {}
    out = {}
    cols = (h.get("precipitation_probability") or [], h.get("apparent_temperature") or [],
            h.get("wind_speed_10m") or [])
    for i, t in enumerate(h.get("time") or []):
        try:
            hour = dt.datetime.fromisoformat(t).replace(minute=0, tzinfo=None)
        except (TypeError, ValueError):
            continue
        vals = [c[i] if i < len(c) else None for c in cols]
        out[hour] = {"rain": vals[0], "feels": vals[1], "wind": vals[2]}
    return out


class Forecast:
    """One forecast per clock hour, in memory only. get() never raises: offline -> None."""

    def __init__(self, fetch=_fetch):
        self.fetch = fetch
        self.key, self.hours, self.failed_at = None, None, 0.0

    def get(self, lat: float, lon: float, now: dt.datetime) -> dict | None:
        key = (lat, lon, now.strftime("%Y%m%d%H"))
        if key == self.key and self.hours is not None:
            return self.hours
        if time.monotonic() - self.failed_at < RETRY_SECS and self.failed_at:
            return None
        try:
            hours = parse(self.fetch(forecast_url(lat, lon)))
        except Exception:
            self.failed_at = time.monotonic()
            return None
        self.key, self.hours, self.failed_at = key, hours, 0.0
        return hours


# ---------------- the rule
def why_bad(w: dict | None) -> str | None:
    """'Rain at 07:00 (80 %)'-style reason without the time, or None if the hour is fine."""
    if not w:
        return None
    rain, feels, wind = w.get("rain"), w.get("feels"), w.get("wind")
    if rain is not None and rain >= RAIN_PCT:
        return f"Rain ({rain:.0f} %)"
    if feels is not None and feels >= HOT_C:
        return f"Feels like {feels:.0f} °C"
    if wind is not None and wind >= WIND_KMH:
        return f"Wind {wind:.0f} km/h"
    return None


def _free(events: list[dict], skip: dict, start: dt.datetime, end: dt.datetime) -> bool:
    return not any(e is not skip and e["start"] < end and e["end"] > start for e in events)


def best_hour(session: dict, events: list[dict], hours: dict, now: dt.datetime):
    """Driest good-weather hour on the session's day (07:00-20:00, free, still to come).
    Ties go to the hour closest to the original time. None if there is none."""
    length = session["end"] - session["start"]
    day = session["start"].replace(minute=0, second=0, microsecond=0)
    best = None
    for h in range(FIRST_HOUR, LAST_HOUR + 1):
        t = day.replace(hour=h)
        w = hours.get(t)
        if t <= now or t == day.replace(hour=session["start"].hour) or why_bad(w) is not None:
            continue
        if not _free(events, session, t, t + length):
            continue
        score = (w.get("rain") or 0, abs(h - session["start"].hour))
        if best is None or score < best[0]:
            best = (score, t, w)
    return (best[1], best[2]) if best else None


def weather_issue(events: list[dict], now: dt.datetime, hours: dict | None) -> dict | None:
    """The idea card for the next outdoor session (today, still to come, or tomorrow) with bad
    weather at its start hour. `events` = [{uid, title, start, end}] for today + tomorrow."""
    if not hours:
        return None
    tomorrow = now.date() + dt.timedelta(days=1)
    for e in events:
        if e["start"] < now or e["start"].date() > tomorrow:
            continue
        if not OUTDOOR.search(e["title"]) or INDOOR.search(e["title"]):
            continue
        reason = why_bad(hours.get(e["start"].replace(minute=0, second=0, microsecond=0)))
        if not reason:
            continue
        day = "today" if e["start"].date() == now.date() else "tomorrow"
        head = f"{reason} at {e['start']:%H:%M} {day} for '{e['title']}'."
        pick = best_hour(e, events, hours, now)
        if pick is None:
            return {"kind": "weather",
                    "fact": f"{head} No better free hour that day.",
                    "ask": f"{head} Suggest an indoor alternative for this session."}
        t, w = pick
        bits = [f"rain {w['rain']:.0f} %" if w.get("rain") is not None else "",
                f"feels {w['feels']:.0f} °C" if w.get("feels") is not None else ""]
        extra = ", ".join(b for b in bits if b)
        return {"kind": "weather",
                "fact": f"{head} Move it to {t:%H:%M}" + (f" ({extra})" if extra else "") + "?",
                "tool": {"name": "move_event",
                         "arguments": {"title_or_id": e["uid"] or e["title"],
                                       "new_start": t.strftime("%Y-%m-%dT%H:%M")}}}
    return None

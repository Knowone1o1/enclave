"""Proactive check: look at recent health + today's calendar, suggest up to 3 actions.

The rules that decide *what* stands out are plain Python (fast, testable, no
model). The model only rewrites each finding as one friendly line; if it fails,
the plain sentence is used instead.

Each suggestion carries either a ready tool call, e.g.
  "tool": {"name": "move_event", "arguments": {"title_or_id": "<uid>", "new_start": "2026-11-24T10:00"}}
or, when there is nothing to run, a prompt for the chat box:
  "ask": "Suggest an easy plan for today. ..."
Nothing runs here. Running a suggestion must go through the normal approval
gate (that is task 4, the suggestion cards).

Rules:
  * short sleep    last night under SHORT_SLEEP_H hours and a meeting before EARLY_HOUR
                   -> move that meeting one hour later
  * short sleep,   last night under SHORT_SLEEP_H hours and tomorrow's first meeting starts
    tomorrow       before EARLY_HOUR -> move it one hour later, only if nothing else is
                   booked at the new time (training and Enclave's own blocks are not meetings)
  * clash          two of today's events overlap -> move the later one to when the
                   earlier one ends
  * deadline       an event today whose title says deadline/due/submit
                   -> block a focus hour before it
  * late night     laptop activity shows work after 00:30 and a meeting before EARLY_HOUR
                   -> move it one hour later (only if short sleep didn't already)
  * break          laptop activity: BREAK_AFTER_MIN without a 5-min break and nothing in the
                   next 20 min -> add a 15-min "Break" at the next free 5-minute mark
  * activity setup activity tracking not turned on yet (Windows) -> one card to turn it on
  * work blocks    a deadline later this week (next 7 days) and fewer than 3 "Focus:" blocks
                   before it -> block the missing 90-min slots, earliest first, one per day,
                   08:00-21:00 (add_events, one change). Replaces the focus block card.
  * focus block    a deadline later this week (next 7 days) and >= 2 h free today
                   -> block 2 h for it (add_event); only when work blocks found no slot
  * prep           a meeting in the next PREP_HOURS hours whose title shares a word with
                   a file name in the files folder -> "Open your notes for <meeting>?"
                   (read-only read_file call; file names only, contents are not read)
  * recovery       hard workout yesterday (>= HARD_VIGOROUS_MIN vigorous intensity minutes)
                   and last night's sleep short, today's Body Battery peak low, or HRV low
                   against your own last 28 days (task 64; Garmin's own status wins)
                   -> lower the next hard training event today/tomorrow to an easy 30-min run
                   (change_event), or add an easy 30-min target tomorrow if none is planned
                   (add_event); "Ask about this" for a rest/food plan. No diagnosis.
  * wind down      evening (from WIND_FROM_HOUR), first event tomorrow before WIND_EARLY_HOUR,
                   or last night was short and there is an event tomorrow
                   -> add a 30-min "Wind down — screens off" at
                   first event - 1 h prep - 8 h sleep - 30 min (task 34)
  * lunch          >= 90 min of 11:30-14:00 booked today and no "Lunch" event -> a free 30-min gap
                   between 11:30 and 14:00 (closest to 12:30) gets "Block 12:30-13:00?"
                   (add_event "Lunch break"); no gap -> shorten one of the user's own
                   Enclave-made events in that stretch by 15 min (change_event); other
                   people's meetings are never touched, so then nothing is shown (task 33)
  * follow-up      a meeting ended in the last 2 h and no file name in the files folder
                   shares a word with its title -> "Make a follow-up note?" (new_note
                   "Follow-ups/<date> <title>.md" with a short template; never overwrites)
  * moved note     a Google Calendar event with other people that Enclave moved since unlock
                   (Do it or chat) and email is on -> "Draft a note to Anna?" (mail_draft:
                   approval card, saved to Drafts, never sent; task 65)
  * weather        an outdoor session today/tomorrow with rain/heat/wind at its hour
                   -> move it to the best free hour (keystone/weather.py; off unless
                   config.json has "weather": true)

Most urgent first: short sleep / clash > deadline today / prep / recovery > focus block.
(The dinner-recipe card was removed; ordering food is parked, backlog task 30.)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import hashlib

from .tools import CalendarTools
from .vault import Vault
from .weather import weather_issue

SHORT_SLEEP_H = 6.0     # defaults; Settings -> Ideas can change both (task 86)
EARLY_HOUR = 10          # a meeting starting before 10:00 counts as early
SLEEP_RANGE = (4.0, 8.0)  # allowed values for "a rough night is under _ h" (step 0.5)
EARLY_RANGE = (7, 12)     # allowed values for "an early meeting starts before _:00"
MAX_SUGGESTIONS = 3
DEADLINE_WORDS = re.compile(r"\b(deadline|due|submit|submission|hand[- ]?in)\b", re.I)
WEEK_DAYS = 7            # "this week" = today and the next 6 days
FOCUS_MIN = 120          # a free block must be at least 2 h
DAY_START, DAY_END = 8, 21   # only look for focus time between 08:00 and 21:00
FOOD_WORDS = re.compile(r"\b(vegetarian|vegan|pescatarian|gluten|lactose|dairy|allerg\w*|halal|"
                        r"healthy|eat clean|high[- ]protein|low[- ]carb|junk food|comfort food|"
                        r"kosher|diet|don'?t eat|do not eat|favou?rite (food|dish|meal))\b", re.I)
PREP_HOURS = 2           # a meeting starting within 2 h gets a "notes" reminder
MAX_FILES = 500          # stop listing the files folder after this many files
NOTE_EXTS = {".txt", ".md", ".markdown", ".rst", ".csv", ".json", ".html", ".org"}  # read_file is text-only
# Words too common to link a meeting to a file ("Meeting notes.md" must not match every meeting).
STOP_WORDS = {"meeting", "meetings", "call", "with", "and", "the", "for", "notes", "note",
              "sync", "chat", "weekly", "daily", "today", "tomorrow", "about", "from", "draft",
              "final", "copy", "new", "untitled", "document", "file"}
HARD_TRAINING_EFFECT = 3.5   # Garmin aerobic training effect: 3.5+ = 'improving'/'highly improving'
HARD_VIGOROUS_MIN = 30   # vigorous intensity minutes that make a day a "hard workout" day
EASY_MIN = 30           # a lowered session becomes an easy run of at most 30 min
# Sport words only: generic words like "session", "training", "track" or "speed" also show up in
# work events ("Sprint planning session", "First aid training"), so they don't count on their own.
# "run" doesn't count in "dry run", "run through" or "run-through".
TRAINING_WORDS = re.compile(r"(?<!dry )\brun\b(?![\s-]*through)|\b(running|jog|jogging|intervals?|"
                            r"tempo|threshold|hills?|fartlek|long run|gym|crossfit|"
                            r"bike|cycling|swim|swimming|race prep)\b", re.I)
EASY_WORDS = re.compile(r"\b(easy|recovery|rest|walk|stretch|yoga|mobility)\b", re.I)
EASY_FALLBACK_HOUR = 8   # no training in the calendar -> add an easy target tomorrow at 08:00
LOW_BODY_BATTERY = 50    # today's Body Battery peak below this = didn't recharge overnight
ROUGH_BB = 30            # task 92: a peak under this makes a nearly-short night a rough one
HRV_HISTORY_DAYS = 28    # own HRV baseline (task 64): look back this many days ...
HRV_MIN_DAYS = 5         # ... and need at least this many days with an HRV number
HRV_LOW_SD = 1.0         # below mean - this many standard deviations = "LOW" (tune here)
BREAK_AFTER_MIN = 90     # laptop activity: this long without a 5-min break -> suggest one
BREAK_MIN = 15
# Lower number = more urgent.
PRIORITY = {"short_sleep": 0, "short_sleep_tomorrow": 1, "clash": 0, "deadline": 1, "prep": 1, "recovery": 1, "weather": 1,
            "focus": 2, "work_blocks": 2, "late_night": 0, "break": 1, "activity_setup": 3, "wind_down": 1,
            "lunch": 2, "follow_up": 2, "moved_note": 1}
WORK_BLOCKS, WORK_MIN = 3, 90   # task 32: 3 x 90 min of focus before a deadline
WIND_FROM_HOUR = 18      # the wind-down card shows from 18:00 ...
WIND_EARLY_HOUR = 9      # ... when tomorrow's first event starts before 09:00 ...
WIND_PREP_H, WIND_SLEEP_H, WIND_MIN = 1, 8, 30   # first event - 1 h prep - 8 h sleep - 30 min
WIND_LATEST = dt.time(23, 0)   # after a short night: never later than 23:00, whatever tomorrow holds
WIND_TITLE = "Wind down — screens off"
LUNCH_FROM, LUNCH_UNTIL = dt.time(11, 30), dt.time(14, 0)   # task 33: the lunch window
LUNCH_MIN, LUNCH_AIM = 30, dt.time(12, 30)   # a 30-min break, as close to 12:30 as possible
LUNCH_TITLE = "Lunch break"
SHORTEN_MIN = 15
LUNCH_BUSY_MIN = 90      # "meetings around lunch" = at least 90 of the 150 min are booked
SHORTEN_MAX_MIN = 120    # only offer to shorten a meeting, not a 13-h workshop
OWN_UID = "@keystone"    # add_event writes UID:<uuid>@keystone: an event made in Enclave
FOLLOW_UP_HOURS = 2      # task 35: a meeting that ended in the last 2 h gets a follow-up card
FOLLOW_UP_DIR = "Follow-ups"
# Blocks Enclave adds itself (and breaks) are not meetings: no follow-up note for them.
NOT_MEETINGS = re.compile(r"^\s*(focus\b|lunch|wind down|break\b)", re.I)

# Byte-identical every call (prefix caching).
WORDING_SYSTEM = ("You write one short, friendly sentence (max 25 words) suggesting an action "
                  "to the user. Use the facts given, invent nothing. Keep every number, time and "
                  "event name, and end with the suggested action as a question. "
                  "Reply with the sentence only.\n/no_think")


# ---------------- inputs
def latest_sleep(vault: Vault, today: dt.date) -> float | None:
    """Sleep hours for last night. Health summaries are vault kind "health", text =
    JSON {"date": "YYYY-MM-DD", "sleep_hours": 6.4, ...} (see keystone/health.py).
    Garmin dates a night by the morning you wake up, so we look for today, then yesterday."""
    by_day = {}
    for m in vault.items(("health",)):
        try:
            d = json.loads(m.text)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(d, dict) and d.get("sleep_hours") is not None:
            by_day[str(d.get("date"))] = d["sleep_hours"]
    for day in (today, today - dt.timedelta(days=1)):
        if day.isoformat() in by_day:
            try:
                return float(by_day[day.isoformat()])
            except (TypeError, ValueError):
                return None
    return None


def health_days(vault: Vault, today: dt.date) -> dict[str, dict]:
    """{"today": summary, "yesterday": summary} from the vault (missing days = {}).
    A day with an HRV number but no status (Life Dashboard, the watch widget) gets one
    worked out from your own earlier days (hrv_with_status); nothing new is stored."""
    want = {today.isoformat(): "today", (today - dt.timedelta(days=1)).isoformat(): "yesterday"}
    out = {"today": {}, "yesterday": {}}
    hrv_by_day: dict[str, float] = {}
    for m in vault.items(("health",)):
        try:
            d = json.loads(m.text)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(d, dict):
            continue
        if _n(d, "hrv") is not None:
            hrv_by_day[str(d.get("date"))] = _n(d, "hrv")
        if str(d.get("date")) in want:
            out[want[str(d["date"])]] = d
    for name in out:
        out[name] = hrv_with_status(out[name], hrv_by_day)
    return out


def hrv_with_status(day: dict, hrv_by_day: dict[str, float]) -> dict:
    """`day` plus hrv_status "LOW"/"IN_RANGE" and hrv_base_low, from the HRV of the
    HRV_HISTORY_DAYS days before it (need HRV_MIN_DAYS; fewer -> left as it is).
    Low = below mean - HRV_LOW_SD standard deviations of your own numbers. A status the
    source gave (Garmin) always wins. Returns a copy; the stored day is not changed."""
    hrv = _n(day, "hrv")
    if hrv is None or day.get("hrv_status") or not day.get("date"):
        return day
    try:
        date = dt.date.fromisoformat(str(day["date"]))
    except ValueError:
        return day
    first = (date - dt.timedelta(days=HRV_HISTORY_DAYS)).isoformat()
    past = [v for k, v in hrv_by_day.items() if first <= k < date.isoformat()]
    if len(past) < HRV_MIN_DAYS:
        return day
    mean = sum(past) / len(past)
    sd = (sum((v - mean) ** 2 for v in past) / len(past)) ** 0.5
    low = mean - HRV_LOW_SD * sd
    return dict(day, hrv_status="LOW" if hrv < low else "IN_RANGE", hrv_base_low=round(low))


def _n(d: dict, key: str) -> float | None:
    try:
        return float(d[key])
    except (KeyError, TypeError, ValueError):
        return None


def _workout_words(day: dict) -> str | None:
    """'a hard 8.4 km run' / 'a hard 45 min swim', from the day's hardest workout (task 28)."""
    kind = day.get("workout_type")
    if not isinstance(kind, str):
        return None
    km, mins = _n(day, "workout_km"), _n(day, "workout_min")
    if km and km >= 1:
        return f"a hard {km:.1f} km {kind}"
    if mins:
        return f"a hard {mins:.0f} min {kind}"
    return f"a hard {kind}"


def training_session(events: list[dict], now: dt.datetime) -> dict | None:
    """The next hard-looking training event today (still to come) or tomorrow."""
    tomorrow = now.date() + dt.timedelta(days=1)
    for e in events:
        if e["start"] < now or e["start"].date() > tomorrow:
            continue
        if TRAINING_WORDS.search(e["title"]) and not EASY_WORDS.search(e["title"]):
            return e
    return None


def easy_session(events: list[dict], now: dt.datetime,
                 day: dt.date | None = None) -> dict | None:
    """An easy/recovery session already planned today (still to come) or tomorrow
    (only on `day` when given)."""
    tomorrow = now.date() + dt.timedelta(days=1)
    for e in events:
        if e["start"] < now or e["start"].date() > tomorrow:
            continue
        if day is not None and e["start"].date() != day:
            continue
        if EASY_WORDS.search(e["title"]) and (TRAINING_WORDS.search(e["title"])
                                              or re.search(r"\brecovery\b", e["title"], re.I)):
            return e
    return None


def _day_at(e: dict, now: dt.datetime) -> str:
    """'tomorrow 07:00' / 'today 14:00' for a "why" line (task 73)."""
    day = "today" if e["start"].date() == now.date() else "tomorrow"
    return f"{day} {e['start']:%H:%M}"


def _from(day: dict) -> str:
    """' (Life Dashboard)' when we know where a health day came from, else ''."""
    src = day.get("sources")
    if isinstance(src, list) and src and src != ["unknown"]:
        return " (" + " + ".join(str(x) for x in src) + ")"
    return ""


WHY_SEP = " · "


def _when(e: dict, now: dt.datetime) -> str:
    day = "today" if e["start"].date() == now.date() else "tomorrow"
    return f"{day} at {e['start']:%H:%M}"


def lower_training(plan: dict | None, now: dt.datetime,
                   easy: dict | None = None) -> tuple[str, dict | None]:
    """(sentence, tool call) for the recovery card. The change still goes through approval.
    - hard session planned + an easy one already planned that same day -> offer to cancel
      the hard one (don't make a second easy run)
    - hard session planned -> swap it for an easy run
    - only an easy one planned -> nothing to change (no Do it; never add a second one)
    - nothing planned -> add an easy target tomorrow"""
    if plan and easy:                                # same day: easy_session was given plan's date
        return (f"You already have '{easy['title']}' {_when(easy, now)}. "
                f"Cancel '{plan['title']}' {_when(plan, now)}?",
                {"name": "delete_event", "arguments": {"title_or_id": _ref(plan)}})
    if easy and not plan:
        return (f"Good: '{easy['title']}' is planned {_when(easy, now)}.", None)
    if plan:
        day = "today" if plan["start"].date() == now.date() else "tomorrow"
        mins = int((plan["end"] - plan["start"]).total_seconds() // 60) or 60
        new_min = min(mins, EASY_MIN)
        new_title = f"Easy run {new_min} min (was: {plan['title']})"
        return (f"Swap {day}'s '{plan['title']}' at {plan['start']:%H:%M} for an easy {new_min}-min run?",
                {"name": "change_event",
                 "arguments": {"title_or_id": _ref(plan), "new_title": new_title,
                               "duration_minutes": new_min}})
    t = (now + dt.timedelta(days=1)).replace(hour=EASY_FALLBACK_HOUR, minute=0, second=0, microsecond=0)
    return (f"Set tomorrow's target to an easy {EASY_MIN}-min run?",
            {"name": "add_event",
             "arguments": {"title": f"Easy run {EASY_MIN} min (recovery)", "start": _iso(t),
                           "duration_minutes": EASY_MIN}})


def recovery_issue(health: dict | None, events: list[dict] | None = None,
                   now: dt.datetime | None = None,
                   short_sleep_h: float = SHORT_SLEEP_H) -> dict | None:
    """Hard workout yesterday + a sign you haven't recovered today: short sleep last night,
    a low Body Battery peak, or HRV status LOW (below your own baseline: Garmin's own, or
    worked out from your earlier days by hrv_with_status for sources without one).
    Garmin dates a night by the morning you wake up, so last night's sleep is today's row."""
    if not health:
        return None
    yday = health.get("yesterday") or {}
    vig, te = _n(yday, "vigorous_min"), _n(yday, "workout_te")
    hard = (vig is not None and vig >= HARD_VIGOROUS_MIN) or (te is not None and te >= HARD_TRAINING_EFFECT)
    if not hard:
        return None
    today = health.get("today") or {}
    sleep, bb, hrv = _n(today, "sleep_hours"), _n(today, "body_battery_high"), _n(today, "hrv")
    why = []
    if sleep is not None and sleep < short_sleep_h:
        why.append(f"you slept {sleep:.1f} h")
    if bb is not None and bb < LOW_BODY_BATTERY:
        why.append(f"your Body Battery only reached {bb:.0f}")
    if today.get("hrv_status") == "LOW" and hrv is not None:
        lo = _n(today, "hrv_base_low")
        why.append(f"your HRV is low ({hrv:.0f} ms" + (f", normal from {lo:.0f})" if lo else ")"))
    if not why:
        return None
    # task 73: the same numbers again, in plain Python, for the card's grey "why" line
    because = []
    if sleep is not None and sleep < short_sleep_h:
        because.append(f"{sleep:.1f} h sleep last night{_from(today)}")
    if bb is not None and bb < LOW_BODY_BATTERY:
        because.append(f"Body Battery {bb:.0f}")
    if today.get("hrv_status") == "LOW" and hrv is not None:
        because.append(f"HRV {hrv:.0f} ms")
    what = _workout_words(yday)
    if what:
        workout = f"{what} yesterday"
    else:
        workout = f"a hard workout yesterday ({vig:.0f} vigorous minutes)"
    facts = f"{workout} and " + " and ".join(why)
    ask = (f"I did {facts.replace('you slept', 'I slept').replace('your ', 'my ')}. Suggest an easy "
           "plan for today: light movement, rest and food. Keep to general tips, no medical advice.")
    if now is not None:
        evs = events or []
        plan = training_session(evs, now)
        easy = easy_session(evs, now, plan["start"].date() if plan else None)
        offer, tool = lower_training(plan, now, easy)
        for e in (plan, easy):
            if e:
                because.append(f"{e['title']} {_day_at(e, now)}")
        card = {"kind": "recovery", "fact": f"You did {facts}. {offer}", "ask": ask,
                "why": WHY_SEP.join(because)}
        if tool:
            card["tool"] = tool
        return card
    return {"kind": "recovery", "why": WHY_SEP.join(because),
            "fact": f"You did {facts}. Take it easy today?",
            "ask": f"I did {facts.replace('you slept', 'I slept').replace('your ', 'my ')}. Suggest an easy plan for today: light movement, rest and "
                   "food. Keep to general tips, no medical advice."}


GCAL_PREFIX = "gcal:"   # ids of Google events in the merged list ("gcal:<Google event id>")
from .phone_calendar import PREFIX as PHONE_PREFIX  # noqa: E402  "phone:<id>": read-only


def events_between(cal: CalendarTools, first: dt.date, last: dt.date) -> list[dict]:
    """[{uid, title, start, end}] starting on days first..last (inclusive), sorted by start.
    The key's calendar.ics, plus Google Calendar when it is turned on and connected
    (cal.remote, same merged list as list_events). Offline -> the key's calendar only."""
    out = []
    for e in cal._events():
        try:
            start = cal._parse(e["DTSTART"])
        except (KeyError, ValueError):
            continue
        if not first <= start.date() <= last:
            continue
        try:
            end = cal._parse(e["DTEND"])
        except (KeyError, ValueError):
            end = start + dt.timedelta(hours=1)
        out.append({"uid": e.get("UID", ""), "title": e.get("SUMMARY", "(no title)"),
                    "start": start, "end": end})
    out += _google_events(cal, first, last, {(e["start"], e["title"]) for e in out})
    seen = {(e["start"], e["title"]) for e in out}
    for p in getattr(cal, "phone", None) or []:      # the paired phone's calendar, read-only
        if p["all_day"] or not first <= p["start"].date() <= last or (p["start"], p["title"]) in seen:
            continue
        out.append({"uid": PHONE_PREFIX + p["id"], "title": p["title"],
                    "start": p["start"], "end": p["end"], "source": "phone"})
    out.sort(key=lambda e: e["start"])
    return out


def _google_events(cal: CalendarTools, first: dt.date, last: dt.date, seen: set) -> list[dict]:
    """Google events in first..last, or [] when Google is off, not connected or unreachable.
    All-day events are skipped (they are not meetings to move or work around).
    An event already in calendar.ics (same start and title) is not listed twice."""
    remote = getattr(cal, "remote", None)
    if remote is None or not hasattr(remote, "event_rows"):
        return []
    lo = dt.datetime.combine(first, dt.time())
    hi = dt.datetime.combine(last + dt.timedelta(days=1), dt.time())
    try:
        rows = remote.event_rows(lo, hi)
    except Exception:              # offline etc.: the ideas still use the key's calendar
        return []
    out = []
    for r in rows:
        if r.get("all_day") or not first <= r["start"].date() <= last:
            continue
        if (r["start"], r["title"]) in seen:
            continue
        out.append({"uid": GCAL_PREFIX + r["id"] if r.get("id") else "", "title": r["title"],
                    "start": r["start"], "end": r["end"], "source": "google"})
    return out


def todays_events(cal: CalendarTools, today: dt.date) -> list[dict]:
    return events_between(cal, today, today)


def week_events(cal: CalendarTools, today: dt.date) -> list[dict]:
    return events_between(cal, today, today + dt.timedelta(days=WEEK_DAYS - 1))


def food_notes(vault: Vault, limit: int = 2) -> list[str]:
    """Memories that mention food preferences (e.g. 'I'm vegetarian'). Plain word match."""
    out = []
    for m in vault.items(("fact", "note")):
        if FOOD_WORDS.search(m.text or ""):
            out.append(m.text.strip()[:80])
            if len(out) >= limit:
                break
    return out


def _words(text: str) -> set[str]:
    """Lower-case words of 3+ letters/digits, minus the stop words."""
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOP_WORDS}


def note_files(root: str | None) -> list[str]:
    """Text file paths (relative to root) in the files folder. Only the file names are
    listed, nothing is opened. Hidden files and folders are skipped."""
    if not root or not os.path.isdir(root):
        return []
    out = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for f in sorted(files):
            if f.startswith(".") or os.path.splitext(f)[1].lower() not in NOTE_EXTS:
                continue
            out.append(os.path.relpath(os.path.join(dirpath, f), root).replace(os.sep, "/"))
            if len(out) >= MAX_FILES:
                return out
    return out


def match_note(title: str, files: list[str]) -> str | None:
    """The file whose name shares the most words with the meeting title, or None."""
    want = _words(title)
    best, best_n = None, 0
    for path in files:
        n = len(want & _words(os.path.splitext(path)[0]))
        if n > best_n:
            best, best_n = path, n
    return best


# ---------------- rules (plain Python)
def _iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M")


def _ref(e: dict) -> str:
    return e["uid"] or e["title"]


def _free_block(events: list[dict], now: dt.datetime, minutes: int) -> dt.datetime | None:
    """Start of the first gap of at least `minutes` today (DAY_START..DAY_END), or None."""
    day_start = now.replace(hour=DAY_START, minute=0, second=0, microsecond=0)
    day_end = now.replace(hour=DAY_END, minute=0, second=0, microsecond=0)
    cursor = now.replace(second=0, microsecond=0)
    if cursor.minute % 30:                                   # round up to :00 / :30
        cursor += dt.timedelta(minutes=30 - cursor.minute % 30)
    cursor = max(cursor, day_start)
    need = dt.timedelta(minutes=minutes)
    for e in events:
        if e["end"] <= cursor:
            continue
        if e["start"] - cursor >= need:
            break
        cursor = max(cursor, e["end"])
    return cursor if day_end - cursor >= need else None


def _break_slot(events: list[dict], now: dt.datetime, minutes: int) -> dt.datetime | None:
    """Next 5-minute mark with `minutes` free, within the next hour."""
    t = now.replace(second=0, microsecond=0)
    t += dt.timedelta(minutes=(5 - t.minute % 5) % 5 or 0)
    end = now + dt.timedelta(hours=1)
    need = dt.timedelta(minutes=minutes)
    while t <= end:
        if not any(e["start"] < t + need and e["end"] > t for e in events):
            return t
        t += dt.timedelta(minutes=5)
    return None


def activity_issues(act: dict | None, events: list[dict], now: dt.datetime,
                    slept_short: bool, early_hour: int = EARLY_HOUR) -> list[dict]:
    """Ideas from laptop activity (task 36). `act` comes from App: enabled flag, the current
    streak, today's summary and the break threshold. None = feature not available."""
    if not act:
        return []
    if not act.get("enabled"):
        if act.get("supported") and not act.get("declined"):
            return [{"kind": "activity_setup",
                     "fact": "Let Enclave notice long work stretches on this laptop? It counts "
                             "app minutes only (no window titles, no screenshots), kept on your key.",
                     "tool": {"name": "set_activity", "arguments": {"on": True}}}]
        return []
    found = []
    upcoming = [e for e in events if e["start"] >= now]
    late = (act.get("today") or {}).get("night_last")
    if late and not slept_short:
        early = [e for e in upcoming if e["start"].hour < early_hour]
        if early:
            e = early[0]
            new = e["start"] + dt.timedelta(hours=1)
            found.append({
                "kind": "late_night",
                "fact": f"You were working until {late} last night and '{e['title']}' starts at "
                        f"{e['start']:%H:%M}. Move it to {new:%H:%M}?",
                "tool": {"name": "move_event",
                         "arguments": {"title_or_id": _ref(e), "new_start": _iso(new)}}})
    st = act.get("streak")
    limit = act.get("break_after") or BREAK_AFTER_MIN
    if st and st.get("minutes", 0) >= limit:
        soon = [e for e in upcoming if e["start"] - now <= dt.timedelta(minutes=20)]
        start = None if soon else _break_slot(events, now, BREAK_MIN)
        if start is not None:
            h, m = divmod(int(st["minutes"]), 60)
            took = f"{h} h {m:02d} min" if h else f"{m} min"
            what = f" (mostly {st['app']})" if st.get("app") else ""
            found.append({
                "kind": "break",
                "fact": f"You've been working {took} without a break{what}. "
                        f"Block a {BREAK_MIN}-min break at {start:%H:%M}?",
                "tool": {"name": "add_event",
                         "arguments": {"title": "Break", "start": _iso(start),
                                       "duration_minutes": BREAK_MIN}}})
    return found


MOVE_UNTIL = dt.time(12, 0)   # task 89: a moved meeting must fit before 12:00 tomorrow


def tomorrows_move(week: list[dict], now: dt.datetime) -> tuple[dict | None, dict | None,
                                                               dt.datetime | None]:
    """(tomorrow's first meeting, the event already at its time + 1 h, the new start) - any may
    be None. The new start is + 1 h when that is free, otherwise the first free start on the
    :00/:30 grid after it where the whole meeting fits before 12:00 (task 89). Training and
    Enclave's own blocks are not meetings, but they still count as busy for the new time.
    One helper for the task-58 idea and story_steps (task 67), so both always agree."""
    tomorrow = now.date() + dt.timedelta(days=1)
    days = [e for e in week if e["start"].date() == tomorrow]
    meetings = [e for e in days if not TRAINING_WORDS.search(e["title"])
                and not NOT_MEETINGS.search(e["title"])]
    if not meetings:
        return None, None, None
    e = meetings[0]
    others = [o for o in days if o is not e]
    plus1, length = e["start"] + dt.timedelta(hours=1), e["end"] - e["start"]
    taken = next((o for o in others if o["start"] < plus1 + length and plus1 < o["end"]), None)
    if taken is None:
        return e, None, plus1
    return e, taken, _slot_in(others, plus1, dt.datetime.combine(tomorrow, MOVE_UNTIL),
                              int(length.total_seconds() // 60))


def tomorrows_first_meeting(week: list[dict], now: dt.datetime) -> tuple[dict | None, dict | None]:
    """(tomorrow's first meeting, the event already at its time + 1 h) - either may be None."""
    e, taken, _ = tomorrows_move(week, now)
    return e, taken


def rough_night(sleep_h: float | None, today: dict | None,
                short_sleep_h: float = SHORT_SLEEP_H) -> tuple[bool, list[str]]:
    """Task 92: (rough?, the reasons for the "why" line). Rough = sleep under short_sleep_h,
    or sleep under short_sleep_h + 1 h when today's HRV status is LOW or the Body Battery
    peak is under ROUGH_BB. One helper for the move idea and story_steps, so both agree.
    `today` = today's health row (health_days(...)["today"]), may be None."""
    if sleep_h is None:
        return False, []
    if sleep_h < short_sleep_h:
        return True, [f"{sleep_h:.1f} h sleep last night (under {short_sleep_h:g} h)"]
    if sleep_h >= short_sleep_h + 1:
        return False, []
    today = today or {}
    signs = []
    if today.get("hrv_status") == "LOW":
        hrv = _n(today, "hrv")
        signs.append("HRV low" + (f" ({hrv:.0f} ms)" if hrv is not None else ""))
    bb = _n(today, "body_battery_high")
    if bb is not None and bb < ROUGH_BB:
        signs.append(f"Body Battery {bb:.0f}")
    if not signs:
        return False, []
    return True, [f"{sleep_h:.1f} h sleep"] + signs


def short_sleep_tomorrow_issue(week: list[dict], now: dt.datetime, sleep_h: float | None,
                               short_sleep_h: float = SHORT_SLEEP_H,
                               early_hour: int = EARLY_HOUR,
                               today: dict | None = None) -> dict | None:
    """Task 58: after a short night, offer to move tomorrow's first meeting that starts
    before early_hour one hour later. Training sessions ("Intervals 6x800m") and Enclave's own
    blocks (focus, lunch, wind down, break) are not meetings and are skipped. If the hour later
    is taken, offer the next free time before 12:00 (task 89); nothing free -> no card: a move
    must never make a clash. Task 92: a night up to 1 h longer also counts when today's HRV
    is low or the Body Battery peak is under ROUGH_BB (`today` = today's health row)."""
    rough, because = rough_night(sleep_h, today, short_sleep_h)
    if not rough:
        return None
    e, taken, new = tomorrows_move(week, now)
    if e is None or e["start"].hour >= early_hour or new is None:
        return None                         # no early meeting, or no free time: no Do it
    free = [f"{new:%H:%M} is free"]
    if taken is not None:
        free.insert(0, f"{e['start'] + dt.timedelta(hours=1):%H:%M} taken by '{taken['title']}'")
    return {"kind": "short_sleep_tomorrow",
            "fact": f"You slept {sleep_h:.1f} h and '{e['title']}' is at {e['start']:%H:%M} "
                    f"tomorrow. Move it to {new:%H:%M}?",
            "why": WHY_SEP.join(because + [f"'{e['title']}' tomorrow {e['start']:%H:%M} "
                                 f"(before {early_hour:02d}:00)"] + free),
            "change": f"move {e['title']} {e['start']:%H:%M} → {new:%H:%M}",   # task 87
            "tool": {"name": "move_event",
                     "arguments": {"title_or_id": _ref(e), "new_start": _iso(new)}}}


def wind_down_issue(week: list[dict], now: dt.datetime, sleep_h: float | None,
                    short_sleep_h: float = SHORT_SLEEP_H) -> dict | None:
    """Task 34: in the evening, before an early start (or after a short night), offer a
    30-min "Wind down — screens off" block so there is room for 8 h of sleep.
    Wind down at: first event tomorrow - 1 h prep - 8 h sleep - 30 min.
    Shown from 18:00 until the wind-down time. Once per evening: the idea id is built from
    the day and the title, and nothing is offered when a wind-down event is already planned."""
    if now.hour < WIND_FROM_HOUR:
        return None
    tomorrow = now.date() + dt.timedelta(days=1)
    first = next((e for e in week if e["start"].date() == tomorrow), None)
    if first is None:                       # nothing tomorrow: no start time to plan back from
        return None
    early = first["start"].hour < WIND_EARLY_HOUR
    short = sleep_h is not None and sleep_h < short_sleep_h
    if not (early or short):
        return None
    if any(e["title"].lower().startswith("wind down") and now.date() <= e["start"].date() <= tomorrow
           for e in week):
        return None
    start = first["start"] - dt.timedelta(hours=WIND_PREP_H + WIND_SLEEP_H, minutes=WIND_MIN)
    if short:
        start = min(start, dt.datetime.combine(now.date(), WIND_LATEST))
    if start <= now:                        # too late tonight: stay quiet
        return None
    why = (f"You start at {first['start']:%H:%M} tomorrow ('{first['title']}')" if early
           else f"You slept {sleep_h:.1f} h last night")
    return {"kind": "wind_down",
            "fact": f"{why}. Wind down from {start:%H:%M} for {WIND_SLEEP_H} h of sleep?",
            "tool": {"name": "add_event",
                     "arguments": {"title": WIND_TITLE, "start": _iso(start),
                                   "duration_minutes": WIND_MIN}}}


def _slot_in(events: list[dict], frm: dt.datetime, until: dt.datetime,
             minutes: int) -> dt.datetime | None:
    """First start on the :00/:30 grid from `frm` where `minutes` fit before `until`
    without touching any event, or None."""
    t = frm.replace(second=0, microsecond=0)
    if t.minute % 30:
        t += dt.timedelta(minutes=30 - t.minute % 30)
    need = dt.timedelta(minutes=minutes)
    while t + need <= until:
        clash = [e for e in events if e["start"] < t + need and e["end"] > t]
        if not clash:
            return t
        t = max(t + dt.timedelta(minutes=30), max(e["end"] for e in clash))
        if t.minute % 30:
            t += dt.timedelta(minutes=30 - t.minute % 30)
    return None


def work_blocks_issue(week: list[dict], now: dt.datetime) -> dict | None:
    """Task 32: a deadline later this week with fewer than WORK_BLOCKS "Focus:" blocks
    before it -> one card that adds the missing 90-min blocks in one change (add_events).
    Slots: earliest first, 08:00-21:00, at most one per day, never on a day that already
    has a focus block, never inside an event, all ending before the deadline starts."""
    today = now.date()
    deadline = next((e for e in week if e["start"].date() > today
                     and DEADLINE_WORDS.search(e["title"])), None)
    if deadline is None:
        return None
    focus = [e for e in week if e["title"].lower().startswith("focus:")
             and now <= e["end"] and e["start"] < deadline["start"]]
    need = WORK_BLOCKS - len(focus)
    if need <= 0:
        return None
    busy_days = {e["start"].date() for e in focus}
    slots, day = [], today
    while day <= deadline["start"].date() and len(slots) < need:
        if day not in busy_days:
            frm = max(dt.datetime.combine(day, dt.time(DAY_START)), now)
            until = min(dt.datetime.combine(day, dt.time(DAY_END)), deadline["start"])
            got = _slot_in([e for e in week if e["start"].date() == day], frm, until, WORK_MIN)
            if got:
                slots.append(got)
        day += dt.timedelta(days=1)
    if not slots:
        return None
    title = f"Focus: {deadline['title']}"
    when = ", ".join(f"{t:%a %H:%M}" for t in slots)
    return {"kind": "work_blocks",
            "fact": f"'{deadline['title']}' is {deadline['start']:%A %H:%M}. "
                    f"Block {len(slots)} × {WORK_MIN} min ({when})?",
            "tool": {"name": "add_events",
                     "arguments": {"events": [{"title": title, "start": _iso(t),
                                               "duration_minutes": WORK_MIN} for t in slots]}}}


def _hm(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h} h {m:02d} min" if h and m else (f"{h} h" if h else f"{m} min")


def lunch_issue(events: list[dict], now: dt.datetime) -> dict | None:
    """Task 33: protect a lunch break. `events` = today's events.
    Quiet when less than 90 min of 11:30-14:00 is booked, when a "Lunch" event already
    exists today, or when the window is over. A free 30-min gap (on the :00/:30 grid, the one
    closest to 12:30 first) -> "Block 12:30-13:00?" (add_event "Lunch break"). No gap -> offer
    to shorten one of the user's own events (made in Enclave, UID ...@keystone) in that stretch
    by 15 min (meetings of 30 min to 2 h only); other people's meetings (Google, imported) are never shortened -> no card."""
    day = now.date()
    w_from = dt.datetime.combine(day, LUNCH_FROM)
    w_until = dt.datetime.combine(day, LUNCH_UNTIL)
    if now >= w_until:
        return None
    if any("lunch" in e["title"].lower() for e in events):
        return None
    around = [e for e in events if e["start"] < w_until and e["end"] > w_from]
    booked = sum(1 for m in range(0, 150, 5)            # booked minutes in 5-min steps
                 if any(e["start"] <= w_from + dt.timedelta(minutes=m) < e["end"] for e in around))
    if booked * 5 < LUNCH_BUSY_MIN:         # lunch time is mostly free: no need to protect it
        return None
    need = dt.timedelta(minutes=LUNCH_MIN)
    aim = dt.datetime.combine(day, LUNCH_AIM)
    grid = []
    t = w_from
    while t + need <= w_until:
        grid.append(t)
        t += dt.timedelta(minutes=30)
    grid.sort(key=lambda t: (abs(t - aim), t))
    for t in grid:
        if t < now:
            continue
        if not any(e["start"] < t + need and e["end"] > t for e in events):
            end = t + need
            return {"kind": "lunch",
                    "fact": f"No lunch break today. Block {t:%H:%M}–{end:%H:%M}?",
                    "tool": {"name": "add_event",
                             "arguments": {"title": LUNCH_TITLE, "start": _iso(t),
                                           "duration_minutes": LUNCH_MIN}}}
    # No gap: find the back-to-back stretch (gaps under 30 min) that covers lunch.
    stretch = []
    for e in events:
        if stretch and e["start"] - max(x["end"] for x in stretch) >= need:
            if any(x in around for x in stretch):
                break
            stretch = []
        stretch.append(e)
    own = [e for e in stretch if e in around and e["start"] >= now
           and e.get("source") != "google" and e.get("uid", "").endswith(OWN_UID)
           and dt.timedelta(minutes=SHORTEN_MIN * 2) <= e["end"] - e["start"]
           <= dt.timedelta(minutes=SHORTEN_MAX_MIN)]
    if not own:                             # only other people's meetings: stay quiet
        return None
    e = min(own, key=lambda x: (abs(x["start"] - aim), x["start"]))
    first, last = stretch[0]["start"], max(x["end"] for x in stretch)
    length = int((e["end"] - e["start"]).total_seconds() // 60)
    return {"kind": "lunch",
            "fact": f"{_hm((last - first).total_seconds() // 60)} of back-to-back meetings from "
                    f"{first:%H:%M}. Shorten '{e['title']}' (yours) by {SHORTEN_MIN} min?",
            "tool": {"name": "change_event",
                     "arguments": {"title_or_id": _ref(e),
                                   "duration_minutes": length - SHORTEN_MIN}}}


def _file_name(title: str) -> str:
    """The meeting title as a safe file name (Windows and macOS): no /\\:*?"<>| or control
    characters, at most 60 characters, no dot or space at the end."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title)
    name = re.sub(r"\s+", " ", name).strip()[:60].rstrip(". ")
    return name or "Meeting"


def follow_up_issue(events: list[dict], now: dt.datetime, files: list[str]) -> dict | None:
    """Task 35: a meeting (not a deadline, training or Enclave's own block) ended in the last
    FOLLOW_UP_HOURS and no file in the files folder shares a word with its title ->
    "'Design review' just ended. Make a follow-up note?" Do it = new_note (approval gate,
    never overwrites). Only file names are looked at, nothing is opened."""
    since = now - dt.timedelta(hours=FOLLOW_UP_HOURS)
    ended = [e for e in events if since <= e["end"] <= now and e["start"] < e["end"]
             and not DEADLINE_WORDS.search(e["title"]) and not TRAINING_WORDS.search(e["title"])
             and not NOT_MEETINGS.search(e["title"]) and e["title"] != WIND_TITLE]
    for e in sorted(ended, key=lambda x: x["end"], reverse=True):      # latest first
        path = f"{FOLLOW_UP_DIR}/{e['start']:%Y-%m-%d} {_file_name(e['title'])}.md"
        if path in files or match_note(e["title"], files):
            continue
        content = (f"# {e['title']} — follow-up\n"
                   f"{e['start']:%Y-%m-%d}, {e['start']:%H:%M}–{e['end']:%H:%M}\n\n"
                   "## Decisions\n- \n\n"
                   "## To-dos (who · by when)\n- \n\n"
                   "## Open questions\n- \n")
        return {"kind": "follow_up",
                "fact": f"'{e['title']}' just ended. Make a follow-up note?",
                "tool": {"name": "new_note", "arguments": {"path": path, "content": content}}}
    return None


def _day_words(t: dt.datetime, now: dt.datetime) -> str:
    days = (t.date() - now.date()).days
    return {0: "today", 1: "tomorrow"}.get(days, f"on {t:%A %d %B}")


def moved_note_issue(cal: CalendarTools, now: dt.datetime) -> dict | None:
    """Task 65: the latest Google event Enclave moved (cal.moved, memory only) that is still
    ahead and has someone else on it -> "You moved 'Team sync' to 10:00. Draft a note to Anna?"
    Do it = mail_draft (approval card, never sent). The address is read from Google right
    now (gcal.contact) and not stored. Key-calendar and phone events are never in cal.moved."""
    remote = getattr(cal, "remote", None)
    if remote is None:
        return None
    for m in reversed(getattr(cal, "moved", [])):
        if m["start"] < now:
            continue
        try:
            who = remote.contact(m["id"])
        except Exception:                      # offline: no idea this round
            return None
        if not who:
            continue
        first = who["name"].split(" ")[0] if who["name"] else ""
        label = f"{who['name']} ({who['email']})" if who["name"] else who["email"]
        when = f"{_day_words(m['start'], now)} at {m['start']:%H:%M}"
        body = (f"Hi{' ' + first if first else ''},\n\n"
                f"I've moved {m['title']} to {when}. Does that still work for you?\n\n"
                "Thanks!")
        return {"kind": "moved_note",
                "fact": f"You moved '{m['title']}' to {m['start']:%H:%M}. Draft a note to {label}?",
                "tool": {"name": "mail_draft",
                         "arguments": {"to": who["email"], "subject": f"Moved: {m['title']}",
                                       "body": body}}}
    return None


def find_issues(sleep_h: float | None, events: list[dict], now: dt.datetime,
                week: list[dict] | None = None, food: list[str] | None = None,
                files: list[str] | None = None, health: dict | None = None,
                activity: dict | None = None, weather: dict | None = None,
                short_sleep_h: float = SHORT_SLEEP_H, early_hour: int = EARLY_HOUR) -> list[dict]:
    """Return findings: {kind, fact (plain sentence), and either tool {name, arguments}
    or ask (prompt text)}. `events` = today's events, `week` = the next 7 days,
    `files` = text file names in the files folder (see note_files),
    `health` = {"today": summary, "yesterday": summary} (see health_days),
    `weather` = hourly forecast {hour: {rain, feels, wind}} or None (see keystone/weather.py),
    `short_sleep_h` / `early_hour` = what counts as a rough night and an early meeting (task 86)."""
    found = []
    upcoming = [e for e in events if e["start"] >= now]

    slept_short = sleep_h is not None and sleep_h < short_sleep_h
    if slept_short:
        early = [e for e in upcoming if e["start"].hour < early_hour]
        if early:
            e = early[0]
            new = e["start"] + dt.timedelta(hours=1)
            found.append({
                "kind": "short_sleep",
                "fact": f"You slept {sleep_h:.1f} h and '{e['title']}' starts at "
                        f"{e['start']:%H:%M}. Move it to {new:%H:%M}?",
                "why": WHY_SEP.join([f"{sleep_h:.1f} h sleep last night (under {short_sleep_h:g} h)",
                                     f"'{e['title']}' today {e['start']:%H:%M} "
                                     f"(before {early_hour:02d}:00)"]),
                "tool": {"name": "move_event",
                         "arguments": {"title_or_id": _ref(e), "new_start": _iso(new)}}})

    for a, b in zip(events, events[1:]):
        if b["start"] < a["end"] and b["start"] >= now:
            found.append({
                "kind": "clash",
                "fact": f"'{a['title']}' and '{b['title']}' overlap at {b['start']:%H:%M}. "
                        f"Move '{b['title']}' to {a['end']:%H:%M}?",
                "why": WHY_SEP.join([f"'{a['title']}' {a['start']:%H:%M}–{a['end']:%H:%M}",
                                     f"'{b['title']}' {b['start']:%H:%M}–{b['end']:%H:%M}"]),
                "tool": {"name": "move_event",
                         "arguments": {"title_or_id": _ref(b), "new_start": _iso(a['end'])}}})

    for e in upcoming:
        if DEADLINE_WORDS.search(e["title"]):
            focus = e["start"] - dt.timedelta(hours=1)
            if focus < now:
                continue
            found.append({
                "kind": "deadline",
                "fact": f"'{e['title']}' is today at {e['start']:%H:%M}. "
                        f"Block a focus hour at {focus:%H:%M}?",
                "tool": {"name": "add_event",
                         "arguments": {"title": f"Focus: {e['title']}", "start": _iso(focus),
                                       "duration_minutes": 60}}})

    soon = now + dt.timedelta(hours=PREP_HOURS)
    for e in upcoming:
        if e["start"] > soon or DEADLINE_WORDS.search(e["title"]):
            continue
        path = match_note(e["title"], files or [])
        if path:
            found.append({
                "kind": "prep",
                "fact": f"'{e['title']}' starts at {e['start']:%H:%M}. "
                        f"Open your notes for it ({path})?",
                "tool": {"name": "read_file", "arguments": {"path": path}}})
            break                                           # one reminder is enough

    found += activity_issues(activity, events, now, slept_short=slept_short, early_hour=early_hour)

    rec = recovery_issue(health, (week or events), now, short_sleep_h)
    if rec:
        found.append(rec)

    later = short_sleep_tomorrow_issue(week or [], now, sleep_h, short_sleep_h, early_hour,
                                       (health or {}).get("today"))
    if later:
        found.append(later)

    wind = wind_down_issue(week or events, now, sleep_h, short_sleep_h)
    if wind:
        found.append(wind)

    wx = weather_issue(week or events, now, weather)
    if wx:
        found.append(wx)

    lunch = lunch_issue(events, now)
    if lunch:
        found.append(lunch)

    follow = follow_up_issue(events, now, files or [])
    if follow:
        found.append(follow)

    blocks = work_blocks_issue(week or [], now)
    if blocks:                              # task 32: replaces the single 2-h focus card
        found.append(blocks)

    today = now.date()
    later = [e for e in (week or []) if e["start"].date() > today and DEADLINE_WORDS.search(e["title"])]
    already = any(e["title"].lower().startswith("focus:") for e in events)
    if later and not already and not blocks:
        d = later[0]
        start = _free_block(events, now, FOCUS_MIN)
        if start is not None:
            found.append({
                "kind": "focus",
                "fact": f"'{d['title']}' is on {d['start']:%A}. You have 2 free hours at "
                        f"{start:%H:%M}. Block them for it?",
                "tool": {"name": "add_event",
                         "arguments": {"title": f"Focus: {d['title']}", "start": _iso(start),
                                       "duration_minutes": FOCUS_MIN}}})

    found.sort(key=lambda f: PRIORITY.get(f["kind"], 9))     # stable: keeps order within a level
    return found[:MAX_SUGGESTIONS]


# ---------------- wording (the only model step)
def word(llm, model: str, fact: str) -> str:
    try:
        out = llm.chat(model, [{"role": "system", "content": WORDING_SYSTEM},
                               {"role": "user", "content": fact}], max_tokens=40)
        line = (out.get("content") or "").strip().splitlines()
        line = line[0].strip().strip('"') if line else ""
    except Exception:
        line = ""
    if not 0 < len(line) <= 200:
        return fact
    nums = re.findall(r"\d+(?:[.:]\d+)?", fact)
    if nums and not any(n in line for n in nums):   # the model dropped every fact -> plain text
        return fact
    return line


def _now() -> dt.datetime:          # separate so tests can pin the clock
    return dt.datetime.now()


def idea_id(issue: dict, day: dt.date) -> str:
    """A short id that stays the same while the idea is about the same thing (task 27).
    Built from the kind, the day and the thing it is about (the event, the new event's
    title, or the file), not from the wording, so the 20-min check keeps the same id.
    A break also uses its start time: a later break that day is a new idea."""
    args = (issue.get("tool") or {}).get("arguments") or {}
    about = (args.get("title_or_id") or args.get("title") or args.get("path")
             or args.get("subject") or "")
    if not about and isinstance(args.get("events"), list) and args["events"]:   # add_events
        about = (args["events"][0] or {}).get("title", "")
    parts = [issue["kind"], day.isoformat(), str(about)]
    if issue["kind"] == "break":
        parts.append(str(args.get("start", "")))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _on_phone(tool) -> bool:
    """Does this action (or any part of a several-change action) touch a phone event?"""
    if not tool:
        return False
    return PHONE_PREFIX in json.dumps(tool, default=str)


def run_check(vault: Vault, cal: CalendarTools, llm, model: str,
              now: dt.datetime | None = None, files_root: str | None = None,
              activity: dict | None = None, weather: dict | None = None,
              mail_on: bool = False, short_sleep_h: float = SHORT_SLEEP_H,
              early_hour: int = EARLY_HOUR) -> list[dict]:
    """mail_on = the mail_draft tool is there ("email": true and connected): only then can
    the moved-meeting note (task 65) be offered. short_sleep_h / early_hour: Settings (task 86)."""
    now = now or _now()
    today = now.date()
    week = week_events(cal, today)              # one read (and one Google call) for both
    todays = [e for e in week if e["start"].date() == today]
    issues = find_issues(latest_sleep(vault, today), todays, now,
                         week, food_notes(vault), note_files(files_root),
                         health_days(vault, today), activity, weather, short_sleep_h, early_hour)
    note = moved_note_issue(cal, now) if mail_on else None
    if note:                                    # task 65: same order rules as find_issues
        issues = sorted([note] + issues, key=lambda f: PRIORITY.get(f["kind"], 9))[:MAX_SUGGESTIONS]
    out, seen = [], set()
    for i in issues:
        sid = idea_id(i, today)
        n = 2
        while sid in seen:                      # two ideas about the same thing: keep both
            sid = f"{idea_id(i, today)[:10]}-{n}"
            n += 1
        seen.add(sid)
        if _on_phone(i.get("tool")):            # Enclave can't change the phone's calendar:
            i = dict(i, fact=i["fact"] + " It's in your phone's calendar, so change it there.")
            i.pop("tool", None)                  # an idea to read, no "Do it"
        s = {"id": sid, "kind": i["kind"], "text": word(llm, model, i["fact"])}
        if i.get("why"):                        # task 73: plain Python, never the model
            s["why"] = i["why"]
        if i.get("change") and i.get("tool"):   # task 87: the brief's short words for it
            s["change"] = i["change"]
        if i.get("tool"):
            s["tool"] = i["tool"]
            if i.get("ask"):
                s["ask"] = i["ask"]
        else:
            s["ask"] = i.get("ask", i["fact"])
        out.append(s)
    return out


# ---------------- morning brief (task 87)
_LOG_MOVE = re.compile(r"^Move ‘(?P<name>.+)’ to (?P<to>\d\d:\d\d)$")
_LOG_CHANGE = re.compile(r"^Change ‘(?P<name>.+)’$")


def story_end(entries: list[dict] | None, today: dt.date, olds: dict | None = None) -> str | None:
    """Task 91: how the story ended, for the end of the morning brief, in plain Python:
    "moved Team sync 09:00 → 10:00 (you allowed it at 07:12)", "moved Team sync back to 09:00
    (you allowed it at 07:20)" or "changed Intervals (you allowed it at 07:15)".
    `entries` = action_log.entries(vault, ids=True), newest first. Only today's `allowed`
    move_event / change_event entries count, and only the newest one is told. `olds` maps an
    entry id to the time the event had before Enclave moved it ("09:00"); it comes from the
    undo list in memory, so after a lock the line just says "moved Team sync to 10:00"."""
    olds = olds or {}
    mine = []
    for e in entries or []:
        try:
            at = dt.datetime.fromisoformat(str(e.get("at")))
        except (TypeError, ValueError):
            continue
        if e.get("outcome") == "allowed" and e.get("tool") in ("move_event", "change_event") \
                and at.date() == today:
            mine.append((e, at))
    if not mine:
        return None
    e, at = mine[0]
    allowed = f" (you allowed it at {at:%H:%M})"
    summary = str(e.get("summary") or "")
    m = _LOG_MOVE.match(summary) if e["tool"] == "move_event" else None
    if m is None:
        c = _LOG_CHANGE.match(summary)
        return (f"changed {c['name']}" if c else "changed an event") + allowed \
            if e["tool"] == "change_event" else None
    name, to = m["name"], m["to"]
    if olds.get(e.get("id")):
        return f"moved {name} {olds[e['id']]} → {to}" + allowed
    for p, _ in mine[1:]:                       # an earlier move of the same event came from `to`
        pm = _LOG_MOVE.match(str(p.get("summary") or "")) if p.get("tool") == "move_event" else None
        if pm and pm["name"] == name:
            if olds.get(p.get("id")) == to:
                return f"moved {name} back to {to}" + allowed
            break
    return f"moved {name} to {to}" + allowed


def story_olds(undo_links: dict | None) -> dict:
    """For story_end: {Agent log entry id: "09:00"}, the time each moved event had before
    Enclave moved it, from agent.undo_links (memory only, gone on lock). Renames/re-times
    (kind "change") and file undo items are left out."""
    olds = {}
    for eid, item in (undo_links or {}).items():
        old = item.get("old") if isinstance(item, dict) and item.get("kind") is None else None
        if isinstance(old, dt.datetime):
            olds[eid] = f"{old:%H:%M}"
    return olds


def morning_brief(health: dict | None, ideas: list[dict] | None,
                  ended: str | None = None) -> str | None:
    """One grey line for the top of "For you", in plain Python (no model, no network):
    "You slept 5.2 h · Body Battery 38 · 1 change suggested: move Team sync 09:00 → 10:00".
    `health` = health_days(); `ideas` = the ideas the window shows (dismissed ones already
    left out). `ended` = story_end() (task 91): when set, the line ends with it instead of
    "nothing to change today". No sleep imported -> None (no line). Memory only."""
    health = health or {}
    today, yday = health.get("today") or {}, health.get("yesterday") or {}
    sleep = _n(today, "sleep_hours")             # Garmin dates a night by the morning after,
    if sleep is None:                            # so last night is today's row (else yesterday's,
        sleep = _n(yday, "sleep_hours")          # same as latest_sleep)
    if sleep is None:
        return None
    parts = [f"You slept {sleep:.1f} h"]
    bb, hrv = _n(today, "body_battery_high"), _n(today, "hrv")
    if bb is not None:
        parts.append(f"Body Battery {bb:.0f}")
    elif hrv is not None:
        parts.append(f"HRV {hrv:.0f} ms" + (" (low)" if today.get("hrv_status") == "LOW" else ""))
    open_ideas = [s for s in ideas or [] if not s.get("done")]
    changes = [s for s in open_ideas if s.get("tool")]
    if changes:
        n = len(changes)
        line = f"{n} change{'s' if n > 1 else ''} suggested"
        named = next((s["change"] for s in changes if s.get("change")), None)
        if named:
            line += f": {named}" + (f" + {n - 1} more" if n > 1 else "")
        parts.append(line)
    elif open_ideas:
        n = len(open_ideas)
        parts.append(f"{n} idea{'s' if n > 1 else ''} to read")
    elif not ended:
        parts.append("nothing to change today")
    if ended:
        parts.append(ended)
    return WHY_SEP.join(parts)


# ---------------- "Move back" (task 68)
def move_back(cal: CalendarTools, ref: str) -> dict | None:
    """The way back for a meeting Enclave moved since unlock (cal.undo, memory only):
    {"line": "Move 'Team sync' back to 09:00", "ref", "new_start"}, or {"taken": "09:00 is
    taken now"} when something else is in the old slot now, or None (nothing to undo).
    Plain Python, read only: the move itself still goes through move_event and its Allow card."""
    m = next((m for m in getattr(cal, "undo", None) or []
              if m["ref"] == ref and m.get("kind") != "change"), None)
    if m is None:
        return None
    old, end = m["old"], m["old"] + m["length"]
    for e in events_between(cal, old.date(), end.date()):
        itself = e["uid"] == ref or (e["title"] == m["title"] and e["start"] == m["new"])
        if not itself and e["start"] < end and old < e["end"]:
            return {"taken": f"{old:%H:%M} is taken now"}
    return {"line": f"Move '{m['title']}' back to {old:%H:%M}", "ref": ref, "new_start": _iso(old)}


# ---------------- "Swap back" (task 76)
def swap_back(cal: CalendarTools, ref: str) -> dict | None:
    """The way back for an event Enclave renamed or re-timed since unlock (the recovery swap):
    {"line": "Swap back to 'Intervals 6x800m' (60 min)", "arguments": {...change_event...}},
    or None when there is nothing to undo, the event is gone, or it was changed again by hand.
    Plain Python, read only: the change itself still goes through change_event and its Allow card."""
    m = next((m for m in getattr(cal, "undo", None) or []
              if m["ref"] == ref and m.get("kind") == "change"), None)
    if m is None:
        return None
    now = cal.current(ref)
    if now is None or now["title"] != m["title"] or now["minutes"] != m["new_min"]:
        return None
    args: dict = {"title_or_id": ref}
    if m["old_title"] != m["title"]:
        args["new_title"] = m["old_title"]
    length = ""
    if m["old_min"] and m["old_min"] != m["new_min"]:
        args["duration_minutes"] = m["old_min"]
        length = f" ({m['old_min']} min)"
    if len(args) == 1:
        return None
    return {"line": f"Swap back to '{m['old_title']}'{length}", "arguments": args}


# ---------------- what counts as a rough night (task 86)
def parse_short_sleep(value) -> float:
    """Settings value for "a rough night is under _ h": 4.0-8.0 in steps of 0.5, else ValueError."""
    try:
        h = float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        h = None
    lo, hi = SLEEP_RANGE
    if h is None or h != h or not lo <= h <= hi or (h * 2) != int(h * 2):
        raise ValueError(f"A rough night must be between {lo:g} and {hi:g} hours, in half hours "
                         "(e.g. 6 or 6.5).")
    return h


def parse_early_hour(value) -> int:
    """Settings value for "an early meeting starts before _:00": a whole hour 7-12, else ValueError."""
    try:
        f = float(str(value).strip())
    except (TypeError, ValueError):
        f = None
    lo, hi = EARLY_RANGE
    if f is None or f != f or f != int(f) or not lo <= f <= hi:
        raise ValueError(f"An early meeting must start before a whole hour from {lo} to {hi}.")
    return int(f)


# ---------------- "Why no idea?" (task 67)
STORY_IDEA = "short_sleep_tomorrow"


def _sources(day: dict) -> str:
    src = day.get("sources")
    if isinstance(src, list) and src and src != ["unknown"]:
        return " + ".join(str(x) for x in src)
    return "an older import"


def story_steps(vault: Vault, cal: CalendarTools, now: dt.datetime | None = None,
                suggestions: list[dict] | None = None, dismissed=(),
                short_sleep_h: float = SHORT_SLEEP_H, early_hour: int = EARLY_HOUR) -> list[dict]:
    """The rough-night story ("short night -> move tomorrow's early meeting"), step by step:
    [{step, ok, reason}], up to and including the first step that is not ok. Read only:
    the same checks as the idea itself (latest_sleep, tomorrows_move, idea_id),
    plain Python, no model, nothing written anywhere. `suggestions` = the ideas the last
    check made (with "done"), `dismissed` = ids hidden this session."""
    now = now or _now()
    today = now.date()
    steps: list[dict] = []

    def add(step: str, ok: bool, reason: str) -> bool:
        steps.append({"step": step, "ok": ok, "reason": reason})
        return ok

    # 1. last night's sleep (Garmin dates a night by the morning you wake up)
    sleep = latest_sleep(vault, today)
    days = health_days(vault, today)
    if sleep is None:
        add("Last night's sleep", False,
            "No sleep imported for last night yet. Import it (phone, Life Dashboard, Garmin) "
            "and the check runs again.")
        return steps
    day = days["today"] if _n(days["today"], "sleep_hours") is not None else days["yesterday"]
    when = "" if str(day.get("date")) == today.isoformat() else \
        " (that's the night before; nothing for last night yet)"
    add("Last night's sleep", True, f"{sleep:.1f} h from {_sources(day)}{when}")

    # 2. rough night = under short_sleep_h hours (Settings), or up to 1 h more with HRV low or
    #    a Body Battery peak under ROUGH_BB (task 92) - the same helper as the idea itself
    hrv = {"LOW": ", HRV low", "IN_RANGE": ", HRV in range"}.get(days["today"].get("hrv_status"), "")
    rough, because = rough_night(sleep, days["today"], short_sleep_h)
    if sleep < short_sleep_h:
        why = f"yes: {sleep:.1f} h is under {short_sleep_h:g} h{hrv}"
    elif rough:
        why = "yes: " + WHY_SEP.join(because)
    else:
        why = (f"no: {sleep:.1f} h{hrv}. Moving a meeting needs under {short_sleep_h:g} h of sleep, "
               f"or under {short_sleep_h + 1:g} h with HRV low or Body Battery under {ROUGH_BB} "
               "(change it in Settings → Ideas).")
    if not add("Rough night", rough, why):
        return steps

    # 3. an early meeting tomorrow
    week = week_events(cal, today)
    e, taken, new = tomorrows_move(week, now)
    where = cal.source() + ("" if getattr(cal, "remote", None) else " (Google Calendar off)")
    if e is None:
        add("Early meeting tomorrow", False, f"none: no meeting tomorrow in {where}")
        return steps
    if e["start"].hour >= early_hour:
        add("Early meeting tomorrow", False,
            f"none before {early_hour:02d}:00 in {where}; the first is '{e['title']}' "
            f"at {e['start']:%H:%M} (change “early” in Settings → Ideas)")
        return steps
    phone = " (in your phone's calendar: the idea can't move it, change it there)" \
        if e.get("source") == "phone" else ""
    add("Early meeting tomorrow", True, f"'{e['title']}' at {e['start']:%H:%M}{phone}")

    # 4. a free new time: + 1 h, or the next free time before 12:00 (task 89)
    plus1 = e["start"] + dt.timedelta(hours=1)
    if new is None:
        add("Free at the new time", False,
            f"No free time before {MOVE_UNTIL:%H:%M} tomorrow ('{taken['title']}' is at "
            f"{taken['start']:%H:%M}, so moving to {plus1:%H:%M} would make a clash)")
        return steps
    add("Free at the new time", True,
        f"{new:%H:%M} is free" if taken is None else
        f"{plus1:%H:%M} taken by '{taken['title']}'{WHY_SEP}{new:%H:%M} is free")

    # 5. the idea itself: shown, dismissed or done
    issue = short_sleep_tomorrow_issue(week, now, sleep, short_sleep_h, early_hour, days["today"])
    sid = idea_id(issue, today) if issue else ""
    mine = [s for s in (suggestions or []) if sid and str(s.get("id", "")).startswith(sid[:10])]
    if not mine:
        full = len(suggestions or []) >= MAX_SUGGESTIONS
        add("Idea", False,
            f"not shown: only {MAX_SUGGESTIONS} ideas fit and more urgent ones came first" if full
            else "not made yet: the check runs on unlock and every few minutes")
    elif mine[0].get("done"):
        add("Idea", True, "done: you already moved it")
    elif mine[0].get("id") in set(dismissed):
        add("Idea", False, "dismissed this session; it comes back after you lock and unlock")
    else:
        add("Idea", True, "shown in “For you”")
    return steps

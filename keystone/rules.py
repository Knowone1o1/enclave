"""Standing rules (task 7a: store + confirm; task 7b: run them in the proactive check).

The user says something like "if I sleep under 6h, block my first hour". We turn
that sentence into *structured data* with a few fixed templates in plain Python —
no model, no guessing. A sentence that matches no template is refused.

A rule looks like this (stored in the vault as kind "rule", encrypted like
everything else):

    {"id": "3f2a9c1b", "text": "if I sleep under 6h, block my first hour",
     "trigger": "check",                       # runs during the proactive check
     "condition": {"metric": "sleep_hours", "op": "lt", "value": 6.0},
     "action": {"name": "add_event",
                "arguments": {"title": "Slow start", "start": "{date}T08:00",
                              "duration_minutes": 60}},
     "created": "2026-11-22T14:05"}

The action is the exact tool call the rule may run, nothing else. Only two
placeholders exist and 7b fills them in: "{date}" (today, YYYY-MM-DD) and
"{event}" (the id of the event that made the condition true).

Safety:
  * only the tools in ALLOWED_TOOLS can be a rule's action;
  * payments, messages, deletes, locks and alarms are refused, whatever the
    sentence says (AGENTS.md rule 4) — also tools marked never_auto;
  * saving a rule needs an explicit confirm in the window (preview first, then
    save). With "Ask for my PIN for sensitive actions" on (the default), the save
    also needs the PIN (Sam, 2026-11-22: optional, like a banking app).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import uuid

from . import action_log
from .vault import Vault

KIND = "rule"
RUN_KIND = "rule_run"          # one vault row per rule run (task 7b)
DAY_START = "08:00"            # "my first hour" starts here unless the sentence says "at HH:MM"
ALLOWED_TOOLS = {"add_event", "move_event"}
# Words that mean an action a rule may never take (checked on the sentence and the action).
FORBIDDEN = re.compile(
    r"\b(pay|pays|paid|payment|buy|purchase|order|transfer|send|sends|message|messages|text|"
    r"email|e-mail|mail|sms|whatsapp|call|delete|deletes|remove|erase|wipe|cancel|forget|"
    r"lock|locks|unlock|alarm|alarms)\b", re.I)


class RuleRefused(ValueError):
    """The sentence can't become a rule. The message says why, in plain words."""


# ---------------- parsing (fixed templates only)
_NUM = r"(\d+(?:[.,]\d+)?)"
_TIME = r"(\d{1,2})(?:[:.h](\d{2}))?\s*(am|pm)?"

# "if I sleep (less than|under|below) 6(h|hours) , block my first (hour|N min|N hours) [at 7:30]"
SLEEP_RE = re.compile(
    r"^(?:if|when(?:ever)?)\s+i\s+(?:sleep|slept|get)\s+(?:less than|under|below|fewer than)\s+"
    + _NUM + r"\s*(?:h|hrs?|hours?)(?:\s+(?:of\s+)?sleep)?\s*,?\s*(?:then\s+)?"
    r"block\s+(?:my|the)\s+first\s+(?:(hour)|" + _NUM + r"\s*(min|mins|minutes|h|hours?))"
    r"(?:\s+(?:of\s+(?:the|my)\s+day))?(?:\s+(?:at|from)\s+" + _TIME + r")?\s*$", re.I)

# "if a meeting is (before|earlier than) 9[:00], move it [to 10[:00]]"
EARLY_RE = re.compile(
    r"^(?:if|when(?:ever)?)\s+(?:a|my|the\s+first|my\s+first)\s+(?:meeting|event)\s+"
    r"(?:is|starts?)\s+(?:before|earlier than)\s+" + _TIME + r"\s*,?\s*(?:then\s+)?"
    r"move\s+it(?:\s+to\s+" + _TIME + r")?\s*$", re.I)


def _clock(h: str, m: str | None, ampm: str | None) -> str:
    hour, minute = int(h), int(m or 0)
    if ampm:
        if not 1 <= hour <= 12:
            raise RuleRefused("That time doesn't look right.")
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise RuleRefused("That time doesn't look right.")
    return f"{hour:02d}:{minute:02d}"


def parse_rule(sentence: str, now: dt.datetime | None = None) -> dict:
    """Turn one sentence into a rule dict, or raise RuleRefused."""
    text = " ".join(str(sentence).split()).strip().rstrip(".!")
    if not text:
        raise RuleRefused("Say the rule in one sentence, e.g. "
                          "\"if I sleep under 6h, block my first hour\".")
    if FORBIDDEN.search(text):
        raise RuleRefused("Rules can never pay, send messages, delete, lock or set alarms. "
                          "I'll always ask you for those.")
    now = now or dt.datetime.now()

    m = SLEEP_RE.match(text)
    if m:
        hours = float(m.group(1).replace(",", "."))
        if not 0 < hours < 24:
            raise RuleRefused("Sleep hours must be between 0 and 24.")
        if m.group(2):                       # "first hour"
            minutes = 60
        else:
            n = float(m.group(3).replace(",", "."))
            minutes = int(round(n * 60)) if m.group(4).lower().startswith("h") else int(n)
        if not 15 <= minutes <= 240:
            raise RuleRefused("A block can be 15 minutes to 4 hours long.")
        start = _clock(m.group(5), m.group(6), m.group(7)) if m.group(5) else DAY_START
        return _make(text, now,
                     {"metric": "sleep_hours", "op": "lt", "value": hours},
                     {"name": "add_event",
                      "arguments": {"title": "Slow start", "start": "{date}T" + start,
                                    "duration_minutes": minutes}})

    m = EARLY_RE.match(text)
    if m:
        cutoff = _clock(m.group(1), m.group(2), m.group(3))
        target = _clock(m.group(4), m.group(5), m.group(6)) if m.group(4) else cutoff
        if target < cutoff:
            raise RuleRefused("The new time must be at or after " + cutoff + ".")
        return _make(text, now,
                     {"metric": "first_event_start", "op": "lt", "value": cutoff},
                     {"name": "move_event",
                      "arguments": {"title_or_id": "{event}", "new_start": "{date}T" + target}})

    raise RuleRefused("I can't turn that into a rule yet. I understand: \"if I sleep under 6h, "
                      "block my first hour\" and \"if a meeting is before 9:00, move it to 10:00\".")


def _make(text, now, condition, action) -> dict:
    rule = {"id": uuid.uuid4().hex[:8], "text": text, "trigger": "check",
            "condition": condition, "action": action, "created": f"{now:%Y-%m-%dT%H:%M}"}
    check_allowed(rule)
    return rule


def check_allowed(rule: dict, tools: list | None = None) -> None:
    """Raise RuleRefused if the rule's action is not one a rule may ever run.
    `tools` (optional) is the agent's tool list, so never_auto tools are refused too."""
    action = rule.get("action") or {}
    name = str(action.get("name", ""))
    if FORBIDDEN.search(name.replace("_", " ")) or name not in ALLOWED_TOOLS:
        raise RuleRefused(f"A rule can't run '{name}'.")
    for t in tools or []:
        if t.name == name and t.never_auto:
            raise RuleRefused(f"A rule can't run '{name}'.")
    if not isinstance(action.get("arguments"), dict):
        raise RuleRefused("A rule needs exact tool arguments.")


def describe(rule: dict) -> str:
    """One plain sentence for the confirm step: what the rule will do."""
    c, a = rule["condition"], rule["action"]
    args = a["arguments"]
    if c["metric"] == "sleep_hours":
        start = args["start"].split("T", 1)[1]
        return (f"When you slept under {c['value']:g} h, I'll add \"{args['title']}\" "
                f"at {start} for {args['duration_minutes']} min, without asking.")
    if c["metric"] == "first_event_start":
        return (f"When your first meeting starts before {c['value']}, I'll move it to "
                f"{args['new_start'].split('T', 1)[1]}, without asking.")
    return "Unknown rule."


# ---------------- storage (vault kind "rule")
def save_rule(vault: Vault, rule: dict, tools: list | None = None) -> int:
    """Store a rule the user confirmed in the window. Returns the vault item id."""
    check_allowed(rule, tools)
    return vault.add(json.dumps(rule), kind=KIND)


def list_rules(vault: Vault) -> list[dict]:
    """All saved rules, oldest first. Rows that don't parse or aren't allowed are skipped."""
    out = []
    for m in vault.items((KIND,)):
        try:
            rule = json.loads(m.text)
            check_allowed(rule)
        except (ValueError, TypeError, AttributeError):
            continue
        rule["item_id"] = m.id
        out.append(rule)
    return out


# ---------------- running (task 7b)
# The proactive check (App.check, on unlock and every 20 min) calls run_rules. A rule whose
# condition is true runs its own stored action only: the stored tool with the stored
# arguments, where only "{date}" and "{event}" are filled in. There is no approval prompt —
# the user confirmed this exact action (with the PIN) when saving the rule. The approval gate
# itself (App._approve) is not changed. Each rule runs at most once per day, and every run
# (also a failed one) is logged in the vault as kind "rule_run". Failed runs are not retried.

def _fill(value, date: str, event: str | None):
    if isinstance(value, str):
        return value.replace("{date}", date).replace("{event}", event or "")
    return value


def _matches(rule: dict, vault: Vault, cal, now: dt.datetime) -> tuple[bool, str | None, object]:
    """(condition true?, event ref for "{event}", what was seen). Plain Python, no model.
    "What was seen" is the sleep hours or the meeting's start, for the "done for you" line."""
    from .proactive import _ref, latest_sleep, todays_events   # proactive doesn't import us
    c = rule.get("condition") or {}
    if c.get("metric") == "sleep_hours" and c.get("op") == "lt":
        sleep = latest_sleep(vault, now.date())
        return sleep is not None and sleep < float(c["value"]), None, sleep
    if c.get("metric") == "first_event_start" and c.get("op") == "lt" and cal is not None:
        events = [e for e in todays_events(cal, now.date()) if e["start"] > now]
        first = events[0] if events else None   # the first meeting that hasn't started yet
        if first and f"{first['start']:%H:%M}" < str(c["value"]):
            return True, _ref(first), f"{first['start']:%H:%M}"
    return False, None, None


def runs_on(vault: Vault, day: dt.date) -> list[dict]:
    """The rule runs logged for one day, oldest first."""
    out = []
    for m in vault.items((RUN_KIND,)):
        try:
            r = json.loads(m.text)
        except (ValueError, TypeError):
            continue
        if isinstance(r, dict) and r.get("date") == day.isoformat():
            out.append(r)
    return out


def _hhmm(stamp) -> str:
    return str(stamp).split("T", 1)[1][:5] if "T" in str(stamp) else str(stamp)


def run_line(run: dict) -> str:
    """One plain sentence for the "Done for you" card (task 7d), built in Python:
    "Blocked 08:00–09:00 because you slept 5.2 h"."""
    args, seen = run.get("arguments") or {}, run.get("seen")
    if run.get("tool") == "add_event" and args.get("start"):
        start = _hhmm(args["start"])
        try:
            end = (dt.datetime.fromisoformat(args["start"])
                   + dt.timedelta(minutes=int(args.get("duration_minutes") or 60)))
            line = f"Blocked {start}–{end:%H:%M}"
        except (ValueError, TypeError):
            line = f"Blocked {start}"
        if args.get("title"):
            line += f" (\"{args['title']}\")"
        if isinstance(seen, (int, float)):
            line += f" because you slept {seen:.1f} h"
    elif run.get("tool") == "move_event" and args.get("new_start"):
        line = f"Moved your first meeting to {_hhmm(args['new_start'])}"
        if seen:
            line += f" because it started at {seen}"
    else:
        line = f"Ran {run.get('tool') or 'a rule'}"
    if not run.get("ok", True):
        line = "Didn't work: " + line
    return line + "."


def run_rules(vault: Vault, cal, tools: list, now: dt.datetime | None = None) -> list[dict]:
    """Run every saved rule whose condition is true now and that hasn't run today.
    `tools` is the calendar's tool list; a rule can only call a tool from it.
    Returns the runs made in this call (also stored in the vault)."""
    now = now or dt.datetime.now()
    today = now.date().isoformat()
    already = {r.get("rule_id") for r in runs_on(vault, now.date())}
    by_name = {t.name: t for t in tools}
    made = []
    for rule in list_rules(vault):
        if rule["id"] in already:
            continue                                   # at most once per day
        try:
            check_allowed(rule, tools)                 # checked again at run time
        except RuleRefused:
            continue
        tool = by_name.get(rule["action"]["name"])
        if tool is None or tool.never_auto:
            continue
        ok, event, seen = _matches(rule, vault, cal, now)
        if not ok:
            continue
        args = {k: _fill(v, today, event) for k, v in rule["action"]["arguments"].items()}
        start = args.get("start") or args.get("new_start")
        try:
            if start and dt.datetime.fromisoformat(start) <= now:
                continue                               # the slot has passed: nothing to do
        except ValueError:
            pass                                       # let the tool say what's wrong
        line = action_log.summary(tool.name, args, getattr(cal, "label", None))
        try:
            result, ok = str(tool.fn(**args)), True
        except Exception as e:                         # logged, not retried
            result, ok = f"Failed: {type(e).__name__}", False
        try:                                           # Agent log (task 70), best effort
            action_log.record(vault, tool.name, line, "done-by-rule" if ok else "failed", now)
        except Exception:
            pass
        run = {"rule_id": rule["id"], "rule": rule["text"], "date": today,
               "at": f"{now:%Y-%m-%dT%H:%M}", "tool": tool.name, "arguments": args,
               "result": result, "ok": ok, "seen": seen}
        vault.add(json.dumps(run), kind=RUN_KIND)
        made.append(run)
    return made

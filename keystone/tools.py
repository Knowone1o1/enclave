"""Agent tools. Read-only tools run directly; anything that changes the
world is marked needs_approval and goes through the user first."""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from typing import Callable

from .gcal import _stamp


@dataclass
class Tool:
    name: str
    description: str
    params: dict          # JSON-schema properties
    required: list[str]
    fn: Callable[..., str]
    needs_approval: bool = False
    # never_auto: even future standing rules may not skip the question for this
    # tool (AGENTS.md: deletes, payments, messages, locks, alarms).
    never_auto: bool = False
    # for_model: False keeps a tool out of the list the model reads (task 32: add_events is
    # only offered by idea cards, so the agent-mode tool list stays small, task 26). It still
    # runs through Agent._run and the approval gate like every other tool.
    for_model: bool = True
    # source: where this tool's data comes from, said in a few words (text, or a function
    # returning text). Agent._run puts it in front of the result as "[Source: ...]", so the
    # model can always tell the user where a fact came from (Sam 2026-11-24: it read his
    # run from the phone data, then denied having any). Kept short: it is read on every call.
    source: str | Callable[[], str] | None = None

    def source_label(self) -> str | None:
        src = self.source() if callable(self.source) else self.source
        return src or None

    def schema(self):
        # Kept short on purpose (task 26): the model reads this whole list before every
        # agent-mode answer. An empty "required" list is left out (it means the same).
        params = {"type": "object", "properties": self.params}
        if self.required:
            params["required"] = self.required
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": params}}


# ---------------- files (sandboxed to one folder)
FILES_SOURCE = "your Enclave files folder"
FILE_UNDO_KEEP = 5                    # task 84: old versions kept in memory, newest last
FILE_UNDO_MAX_BYTES = 200 * 1024      # bigger files get no undo (memory stays small)
FILE_TOO_BIG = "no undo for files this big"
FILE_NEW = "new file, nothing to undo"


def _file_hash(p: str) -> str | None:
    """What the file holds now (read as text, like write_file wrote it), as a short hash."""
    try:
        with open(p, encoding="utf-8") as fh:
            return hashlib.sha256(fh.read().encode("utf-8")).hexdigest()
    except (OSError, UnicodeError):
        return None


class FileTools:
    def __init__(self, root: str):
        self.root = os.path.realpath(root)
        # task 84: {"kind": "file", "path", "old" (None = it was a new file), "new_hash"}.
        # Memory only: the App drops this FileTools on lock, so the old versions go with it.
        self.undo: list[dict] = []

    def _safe(self, rel: str) -> str:
        p = os.path.realpath(os.path.join(self.root, rel))
        if p != self.root and not p.startswith(self.root + os.sep):
            raise PermissionError("Outside the allowed folder")
        return p

    def list_files(self, path: str = ".") -> str:
        p = self._safe(path)
        out = []
        for dirpath, _, files in os.walk(p):
            for f in files:
                out.append(os.path.relpath(os.path.join(dirpath, f), self.root))
            if len(out) > 200:
                break
        return "\n".join(sorted(out)[:200]) or "(empty)"

    def read_file(self, path: str) -> str:
        with open(self._safe(path), encoding="utf-8", errors="replace") as fh:
            data = fh.read(20000)
        return data + ("\n…(truncated)" if len(data) == 20000 else "")

    def search_files(self, query: str) -> str:
        hits, q = [], query.lower()
        for dirpath, _, files in os.walk(self.root):
            for f in files:
                fp = os.path.join(dirpath, f)
                try:
                    with open(fp, encoding="utf-8", errors="ignore") as fh:
                        for i, line in enumerate(fh, 1):
                            if q in line.lower():
                                hits.append(f"{os.path.relpath(fp, self.root)}:{i}: {line.strip()[:160]}")
                                break
                except OSError:
                    continue
        return "\n".join(hits[:50]) or "No matches."

    def write_file(self, path: str, content: str) -> str:
        p = self._safe(path)
        rel = os.path.relpath(p, self.root)
        item, note = self._old_version(p, rel, content)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(content)
        # Task 84: only after the write worked. One item per file: an older one can't be put
        # back anyway (the file changed since). Putting the old content back leaves nothing.
        self.undo = [m for m in self.undo if m["path"] != rel]
        if item is not None:
            item["new_hash"] = _file_hash(p)
            self.undo = (self.undo + [item])[-FILE_UNDO_KEEP:]
        return f"Wrote {path} ({len(content)} chars)." + (f" ({note})" if note else "")

    def _old_version(self, p: str, rel: str, content: str) -> tuple[dict | None, str | None]:
        """Task 84: what the file held before this write, kept in memory only (never a temp
        or backup file). Returns (undo item or None, a note for the card result or None)."""
        prior = next((m for m in self.undo if m["path"] == rel), None)
        if prior is not None and prior["old"] is not None and prior["old"] == content \
                and _file_hash(p) == prior["new_hash"]:
            return None, None                   # this write *is* the undo: nothing left to undo
        if not os.path.exists(p):
            return {"kind": "file", "path": rel, "old": None}, FILE_NEW
        try:
            if os.path.getsize(p) > FILE_UNDO_MAX_BYTES:
                return None, FILE_TOO_BIG
            with open(p, encoding="utf-8") as fh:
                return {"kind": "file", "path": rel, "old": fh.read()}, None
        except (OSError, UnicodeError):
            return None, "no undo for this file"

    def undo_back(self, item: dict) -> dict | None:
        """Task 84: the way back for one write: {"line", "arguments"} for the Undo button,
        {"taken": why} when there is nothing to put back, or None (gone, or changed since)."""
        if not any(m is item for m in self.undo):
            return None
        if item["old"] is None:
            return {"taken": FILE_NEW}          # putting it back = deleting: never automatic
        try:
            p = self._safe(item["path"])
        except PermissionError:
            return None
        if _file_hash(p) != item["new_hash"]:
            return None                          # changed again since (by hand or by Enclave)
        return {"line": f"Put back the old ‘{item['path'].replace(os.sep, '/')}’",
                "arguments": {"path": item["path"], "content": item["old"]}}

    def new_note(self, path: str, content: str) -> str:
        """Task 35: make a new note, never overwrite one. Mode "x" fails if the file
        already exists, so even a file made a second ago is safe. Returns the note so
        the window can show it right away."""
        p = self._safe(path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            with open(p, "x", encoding="utf-8") as fh:
                fh.write(content)
        except FileExistsError:
            return f"Error: {path} already exists, so nothing was changed."
        return f"Made {path}:\n\n{content}"

    def tools(self) -> list[Tool]:
        s = {"type": "string"}
        return [
            Tool("list_files", "List files.", {"path": s}, [], self.list_files, source=FILES_SOURCE),
            Tool("read_file", "Read a text file.", {"path": s}, ["path"], self.read_file,
                 source=FILES_SOURCE),
            Tool("search_files", "Find files containing some text.", {"query": s}, ["query"],
                 self.search_files, source=FILES_SOURCE),
            Tool("write_file", "Write a text file.",
                 {"path": s, "content": s}, ["path", "content"], self.write_file, needs_approval=True),
            # Only offered by the follow-up idea card (task 35), like add_events.
            Tool("new_note", "Make a new note (never overwrites).",
                 {"path": s, "content": s}, ["path", "content"], self.new_note,
                 needs_approval=True, for_model=False),
        ]


# ---------------- calendar (the key's .ics file, plus Google Calendar when turned on)
GCAL_PREFIX = "gcal:"      # "gcal:<Google event id>" = an event in Google Calendar
from .phone_calendar import PREFIX as PHONE_PREFIX, READ_ONLY  # noqa: E402  "phone:<id>"
GOOGLE_LOOKAHEAD_DAYS = 30  # a Google event named by title is looked for this far ahead


class NotFound(LookupError):
    """No event with that title or id in the key's calendar."""


def _is_change(m: dict) -> bool:
    """An undo entry for a title/length change (task 76), not a move (task 68)."""
    return m.get("kind") == "change"


class CalendarTools:
    def __init__(self, ics_path: str, remote=None):
        self.path = ics_path
        # optional second source (gcal.GoogleCalendar), only when the user turned it on in
        # config.json and connected it. list_events shows both together; add/move/change/
        # delete change a Google event when given its "gcal:<id>" (or a title only Google has).
        # The approval gate runs before any of these, exactly as for the key's calendar.
        self.remote = remote
        # third source (task 60): the paired phone's calendar, read-only. Set by the app
        # from the vault / the phone's last send (keystone/phone_calendar.py).
        self.phone: list[dict] = []
        # task 65: Google events Enclave moved since unlock ({id, title, start}), memory only,
        # so the next check can offer a draft note to the other people. Gone on lock.
        self.moved: list[dict] = []
        # task 68: every move since unlock ({ref, title, old, new, length}), key calendar and
        # Google, so an idea that moved a meeting can offer "Move back". Memory only, at most
        # MAX_UNDO, gone on lock (the app makes a new CalendarTools on every unlock).
        # Task 76: title/length changes go in the same list as {kind: "change", ref, title,
        # old_title, old_min, new_min}, for "Swap back".
        self.undo: list[dict] = []
        if not os.path.exists(ics_path):
            with open(ics_path, "w") as fh:
                fh.write("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Keystone//EN\r\nEND:VCALENDAR\r\n")

    def _events(self):
        evs, cur = [], None
        with open(self.path) as fh:
            for line in fh.read().splitlines():
                if line == "BEGIN:VEVENT":
                    cur = {}
                elif line == "END:VEVENT" and cur is not None:
                    evs.append(cur); cur = None
                elif cur is not None and ":" in line:
                    k, v = line.split(":", 1)
                    cur[k.split(";")[0]] = v
        return evs

    @staticmethod
    def _parse(s: str) -> dt.datetime:
        return dt.datetime.strptime(s[:15], "%Y%m%dT%H%M%S")

    MAX_UNDO = 5

    def _note_move(self, ref: str, title: str, old: dt.datetime | None, new: dt.datetime,
                   length: dt.timedelta) -> bool:
        """Remember a move for "Move back" (task 68). Returns True when this move put the event
        back where it was before Enclave first moved it (then there is nothing left to undo)."""
        prior = next((m for m in self.undo if m["ref"] == ref and not _is_change(m)), None)
        self.undo = [m for m in self.undo if m["ref"] != ref or _is_change(m)]
        first = prior["old"] if prior else old       # two moves in a row: back = the first time
        if first is None or first == new:
            return prior is not None
        self.undo = (self.undo + [{"ref": ref, "title": title, "old": first, "new": new,
                                   "length": length}])[-self.MAX_UNDO:]
        return False

    def _note_change(self, ref: str, old_title: str, new_title: str,
                     old_min: int | None, new_min: int | None):
        """Remember a title/length change for "Swap back" (task 76), in the same undo list
        (memory only, at most MAX_UNDO, gone on lock). Two changes in a row: back = the first
        title and length. A change that puts it back as it was leaves nothing to undo."""
        prior = next((m for m in self.undo if m["ref"] == ref and _is_change(m)), None)
        self.undo = [m for m in self.undo if m["ref"] != ref or not _is_change(m)]
        first_t = prior["old_title"] if prior else old_title
        first_m = prior["old_min"] if prior else old_min
        if (first_t, first_m) == (new_title, new_min):
            return
        self.undo = (self.undo + [{"kind": "change", "ref": ref, "title": new_title,
                                   "old_title": first_t, "old_min": first_m,
                                   "new_min": new_min}])[-self.MAX_UNDO:]

    def current(self, ref: str) -> dict | None:
        """{"title", "minutes"} of the event with this exact id ("gcal:<id>" or the key
        calendar's UID), or None when it is gone. Read only (task 76)."""
        ref = str(ref)
        try:
            if ref.startswith(GCAL_PREFIX):
                if self.remote is None:
                    return None
                g = self.remote.get(ref[len(GCAL_PREFIX):])
                mins = None if g["all_day"] else int((g["end"] - g["start"]).total_seconds() // 60)
                return {"title": g["title"], "minutes": mins}
            _, block = self._find(ref)
        except Exception:
            return None
        if self._field(block, "UID") != ref:
            return None                       # only a title matched: not the same event
        return {"title": self._field(block, "SUMMARY") or "(no title)",
                "minutes": self._minutes(block)}

    def _minutes(self, block: str) -> int | None:
        start = self._start(block)
        try:
            end = self._parse(self._field(block, "DTEND") or "")
        except ValueError:
            return None
        return int((end - start).total_seconds() // 60) if start else None

    def source(self) -> str:
        return ("the calendar on your key" + (" + your Google Calendar" if self.remote else "")
                + (" + your phone's calendar" if self.phone else ""))

    # ---- the phone's calendar (read-only)
    def _phone_event(self, ref: str) -> dict | None:
        """The phone event `ref` points at ("phone:<id>" or a title only the phone has)."""
        ref = str(ref).strip()
        if ref.startswith(PHONE_PREFIX):
            pid = ref[len(PHONE_PREFIX):]
            return next((e for e in self.phone if e["id"] == pid), {"title": ref})
        hits = [e for e in self.phone if e["title"].casefold() == ref.casefold()]
        if not hits:
            return None
        try:
            self._find(ref)
            return None                    # the key's calendar has one with that title
        except LookupError:
            return hits[0]

    def _phone_refusal(self, ref: str) -> str | None:
        e = self._phone_event(ref)
        return READ_ONLY.format(title=e["title"]) if e else None

    def list_events(self, days_ahead: int = 7) -> str:
        now = dt.datetime.now(); end = now + dt.timedelta(days=int(days_ahead))
        rows = []
        for e in self._events():
            try:
                start = self._parse(e["DTSTART"])
            except (KeyError, ValueError):
                continue
            if now - dt.timedelta(hours=1) <= start <= end:
                rows.append((start, e.get("SUMMARY", "(no title)")))
        note = ""
        for p in self.phone:
            if now - dt.timedelta(hours=1) <= p["start"] <= end or (
                    p["all_day"] and p["start"] <= now <= p["end"]):
                label = p["title"] + (" (all day, phone)" if p["all_day"] else " (phone)")
                if (p["start"], p["title"]) not in rows:
                    rows.append((p["start"], label))
        if self.remote is not None:
            try:
                rows += [r for r in self.remote.events(now - dt.timedelta(hours=1), end)
                         if r not in rows and (r[0], r[1] + " (phone)") not in rows]
            except Exception as err:   # offline etc.: still answer from the key's calendar
                note = f"\n(Google Calendar not reachable: {err}; showing the key's calendar only.)"
        rows.sort()
        return ("\n".join(f"{s:%a %d %b %H:%M} — {t}" for s, t in rows)
                or "No events in that window.") + note

    @staticmethod
    def _one_line(text: str) -> str:
        """A title on one line: a CR/LF inside it could otherwise write extra ICS lines."""
        return " ".join(str(text).replace("\r", " ").replace("\n", " ").split())

    # ---- Google Calendar (38b-2). Only reached from the tools below, i.e. after approval.
    def _google_id(self, title_or_id: str) -> str | None:
        """Google's event id when title_or_id points at a Google event, else None (= the
        key's calendar). "gcal:<id>" is always Google; a plain title is Google only when the
        key's calendar has no event with that title and exactly one coming Google event has it."""
        ref = str(title_or_id).strip()
        if ref.startswith(GCAL_PREFIX):
            if self.remote is None:
                raise LookupError("Google Calendar is off or not connected, so I can't change that event.")
            return ref[len(GCAL_PREFIX):]
        if self.remote is None:
            return None
        try:
            self._find(ref)
            return None                      # the key's calendar has it
        except NotFound:
            pass
        now = dt.datetime.now()
        try:
            rows = self.remote.event_rows(now - dt.timedelta(hours=1),
                                          now + dt.timedelta(days=GOOGLE_LOOKAHEAD_DAYS))
        except Exception:
            return None                      # offline: the normal "No event called" error
        hits = [r for r in rows if r["title"].strip().lower() == ref.lower() and r.get("id")]
        if len(hits) > 1:
            opts = "; ".join(f"{r['start']:%a %d %b %H:%M} id={GCAL_PREFIX}{r['id']}" for r in hits)
            raise LookupError(f"Several events called '{ref}': {opts}. Use the id.")
        return hits[0]["id"] if hits else None

    def _google_add(self, title: str, s: dt.datetime, e: dt.datetime) -> str | None:
        """Add to Google; None if Google can't be reached (then the key's calendar is used)."""
        try:
            for r in self.remote.event_rows(s - dt.timedelta(minutes=1), s + dt.timedelta(minutes=1)):
                if r["start"] == s and r["title"].strip().lower() == title.strip().lower():
                    return f"'{title}' is already in your Google Calendar on {s:%a %d %b %H:%M}; nothing added."
            self.remote.add(title, s, e)
        except Exception:
            return None
        return f"Added '{title}' on {s:%a %d %b %H:%M} (Google Calendar)."

    def _google_move(self, gid: str, new_start: str) -> str:
        g = self.remote.get(gid)
        if g["all_day"]:
            return f"'{g['title']}' is an all-day event; I can only move events with a time."
        new_s = dt.datetime.fromisoformat(new_start).replace(tzinfo=None)
        self.remote.update(gid, {"start": _stamp(new_s), "end": _stamp(new_s + (g["end"] - g["start"]))})
        back = self._note_move(GCAL_PREFIX + gid, g["title"], g["start"], new_s, g["end"] - g["start"])
        self.moved = [m for m in self.moved if m["id"] != gid][-4:]
        if not back:                     # moved back to where it was: no note to the others
            self.moved.append({"id": gid, "title": g["title"], "start": new_s})
        return f"Moved '{g['title']}' to {new_s:%a %d %b %H:%M} (was {g['start']:%a %d %b %H:%M}, Google Calendar)."

    def _google_change(self, gid: str, new_title: str | None, duration_minutes: int | None) -> str:
        g = self.remote.get(gid)
        fields, parts = {}, []
        if new_title:
            fields["summary"] = self._one_line(new_title)
            parts.append(f"renamed to '{fields['summary']}'")
        if duration_minutes and not g["all_day"]:
            fields["end"] = _stamp(g["start"] + dt.timedelta(minutes=int(duration_minutes)))
            parts.append(f"now {int(duration_minutes)} min")
        elif duration_minutes:
            parts.append("length not changed (all-day event)")
        if fields:
            self.remote.update(gid, fields)
            old_min = None if g["all_day"] else int((g["end"] - g["start"]).total_seconds() // 60)
            new_min = int(duration_minutes) if "end" in fields else old_min
            self._note_change(GCAL_PREFIX + gid, g["title"], fields.get("summary", g["title"]),
                              old_min, new_min)
        return f"Changed '{g['title']}' (Google Calendar): " + (", ".join(parts) or "nothing to change") + "."

    def _google_delete(self, gid: str) -> str:
        g = self.remote.get(gid)
        self.remote.delete(gid)
        return f"Deleted '{g['title']}' on {g['start']:%a %d %b %H:%M} (Google Calendar)."

    def add_event(self, title: str, start: str, duration_minutes: int = 60) -> str:
        title = self._one_line(title)
        s = dt.datetime.fromisoformat(start).replace(tzinfo=None)
        e = s + dt.timedelta(minutes=int(duration_minutes))
        note = ""
        if self.remote is not None:          # Google on: new events go to the real calendar
            done = self._google_add(title, s, e)
            if done:
                return done
            note = " (Google Calendar not reachable, so it is in the key's calendar only.)"
        for old in self._events():                 # same title at the same time = already there
            try:
                same_time = self._parse(old["DTSTART"]) == s
            except (KeyError, ValueError):
                continue
            if same_time and old.get("SUMMARY", "").strip().lower() == title.strip().lower():
                return f"'{title}' is already in your calendar on {s:%a %d %b %H:%M}; nothing added."
        ev = ("BEGIN:VEVENT\r\n"
              f"UID:{uuid.uuid4()}@keystone\r\nDTSTAMP:{dt.datetime.now():%Y%m%dT%H%M%S}\r\n"
              f"DTSTART:{s:%Y%m%dT%H%M%S}\r\nDTEND:{e:%Y%m%dT%H%M%S}\r\nSUMMARY:{title}\r\nEND:VEVENT\r\n")
        with open(self.path) as fh:
            data = fh.read()
        data = data.replace("END:VCALENDAR", ev + "END:VCALENDAR")
        with open(self.path, "w") as fh:
            fh.write(data)
        return f"Added '{title}' on {s:%a %d %b %H:%M}.{note}"

    MAX_ADD = 5    # task 32: add_events adds at most 5 events in one go

    def add_events(self, events: list) -> str:
        """Task 32: add several events as one change (e.g. 3 focus blocks before a deadline).
        Every event is checked first; if one is bad, nothing is added. At most MAX_ADD."""
        if not isinstance(events, list) or not events:
            return "Error: no events to add."
        if len(events) > self.MAX_ADD:
            return f"Error: at most {self.MAX_ADD} events at once; nothing added."
        clean = []
        for e in events:
            try:
                title = self._one_line(e["title"])
                start = dt.datetime.fromisoformat(str(e["start"])).replace(tzinfo=None)
                mins = int(e.get("duration_minutes", 60))
            except (KeyError, TypeError, ValueError, AttributeError):
                return "Error: an event is missing a title or a valid start; nothing added."
            if not title or not 0 < mins <= 24 * 60:
                return "Error: an event has no title or a bad length; nothing added."
            clean.append((title, start.strftime("%Y-%m-%dT%H:%M"), mins))
        return "\n".join(self.add_event(t, s, m) for t, s, m in clean)

    # ---- editing existing events
    _VEVENT = re.compile(r"BEGIN:VEVENT\r?\n.*?END:VEVENT\r?\n?", re.S)

    @staticmethod
    def _field(block: str, key: str) -> str | None:
        for line in block.splitlines():
            if ":" in line and line.split(":", 1)[0].split(";")[0] == key:
                return line.split(":", 1)[1]
        return None

    def _find(self, title_or_id: str):
        """Return (file text, the one matching VEVENT block). UID match wins;
        otherwise a case-insensitive title match. Raises if 0 or >1 match."""
        with open(self.path) as fh:
            data = fh.read()
        blocks = self._VEVENT.findall(data)
        want = title_or_id.strip()
        hits = [b for b in blocks if self._field(b, "UID") == want]
        if not hits:
            hits = [b for b in blocks if (self._field(b, "SUMMARY") or "").strip().lower() == want.lower()]
        if len(hits) > 1:  # same title several times: prefer the ones still to come
            now = dt.datetime.now()
            later = [b for b in hits if self._start(b) and self._start(b) >= now - dt.timedelta(hours=1)]
            hits = later or hits
        if not hits:
            raise NotFound(f"No event called '{title_or_id}'.")
        if len(hits) > 1:
            opts = "; ".join(f"{self._start(b):%a %d %b %H:%M} id={self._field(b, 'UID')}"
                             if self._start(b) else f"id={self._field(b, 'UID')}" for b in hits)
            raise LookupError(f"Several events called '{title_or_id}': {opts}. Use the id.")
        return data, hits[0]

    WHERE_KEY = "Only on your key"
    WHERE_GOOGLE = "Also in your Google Calendar (sent to Google)"
    _CHANGES = ("add_event", "add_events", "move_event", "change_event", "delete_event")

    def where(self, tool: str, args) -> str | None:
        """Where an Allow card's change lands (task 80): WHERE_KEY or WHERE_GOOGLE, or None
        for a non-calendar tool or a phone event (those are read-only, nothing changes).
        Plain Python, no network: a title the key's calendar doesn't have counts as Google
        when Google is on, because that is where the tool would send the change."""
        if tool not in self._CHANGES:
            return None
        if tool in ("add_event", "add_events"):   # Google on: new events go to Google
            return self.WHERE_GOOGLE if self.remote is not None else self.WHERE_KEY
        ref = str(args.get("title_or_id", "") if isinstance(args, dict) else "").strip()
        if not ref or ref.startswith(PHONE_PREFIX) or self._phone_event(ref):
            return None
        if self.remote is None:
            return self.WHERE_KEY
        if ref.startswith(GCAL_PREFIX):
            return self.WHERE_GOOGLE
        try:
            self._find(ref)
        except NotFound:
            return self.WHERE_GOOGLE
        except (LookupError, OSError):
            pass                                  # several on the key: still the key's calendar
        return self.WHERE_KEY

    def label(self, title_or_id: str) -> str | None:
        """Readable name for an approval card: "Intervals 6x800m (Mon 23 Nov 07:00)".
        None if the event can't be found (the card then shows what the model sent)."""
        p = self._phone_event(str(title_or_id)) if self.phone or \
            str(title_or_id).startswith(PHONE_PREFIX) else None
        if p and p.get("start"):
            return f"{p['title']} ({p['start']:%a %d %b %H:%M}, phone)"
        try:
            gid = self._google_id(str(title_or_id))
            if gid:
                g = self.remote.get(gid)
                return f"{g['title']} ({g['start']:%a %d %b %H:%M}, Google)"
        except Exception:
            return None
        try:
            _, block = self._find(str(title_or_id))
        except (LookupError, OSError):
            return None
        title = (self._field(block, "SUMMARY") or "(no title)").strip()
        start = self._start(block)
        return f"{title} ({start:%a %d %b %H:%M})" if start else title

    def _start(self, block: str) -> dt.datetime | None:
        try:
            return self._parse(self._field(block, "DTSTART") or "")
        except ValueError:
            return None

    def _save(self, data: str):
        with open(self.path, "w") as fh:
            fh.write(data)

    def move_event(self, title_or_id: str, new_start: str) -> str:
        if str(title_or_id).strip().startswith(PHONE_PREFIX):
            return self._phone_refusal(title_or_id)
        gid = self._google_id(title_or_id)
        if not gid and (refusal := self._phone_refusal(title_or_id)):
            return refusal
        if gid:
            return self._google_move(gid, new_start)
        data, block = self._find(title_or_id)
        new_s = dt.datetime.fromisoformat(new_start).replace(tzinfo=None)
        old_s = self._start(block)
        try:
            length = self._parse(self._field(block, "DTEND") or "") - old_s
        except (ValueError, TypeError):
            length = dt.timedelta(hours=1)
        new_e = new_s + length
        lines = []
        for line in block.splitlines(keepends=True):
            key = line.split(":", 1)[0].split(";")[0]
            if key == "DTSTART":
                line = f"DTSTART:{new_s:%Y%m%dT%H%M%S}\r\n"
            elif key == "DTEND":
                line = f"DTEND:{new_e:%Y%m%dT%H%M%S}\r\n"
            lines.append(line)
        self._save(data.replace(block, "".join(lines), 1))
        title = self._field(block, "SUMMARY") or "(no title)"
        self._note_move(self._field(block, "UID") or title, title, old_s, new_s, length)
        was = f" (was {old_s:%a %d %b %H:%M})" if old_s else ""
        return f"Moved '{title}' to {new_s:%a %d %b %H:%M}{was}."

    def change_event(self, title_or_id: str, new_title: str | None = None,
                     duration_minutes: int | None = None) -> str:
        """Rename an event and/or change its length (start stays the same)."""
        if str(title_or_id).strip().startswith(PHONE_PREFIX):
            return self._phone_refusal(title_or_id)
        gid = self._google_id(title_or_id)
        if not gid and (refusal := self._phone_refusal(title_or_id)):
            return refusal
        if gid:
            return self._google_change(gid, new_title, duration_minutes)
        data, block = self._find(title_or_id)
        old_t = self._field(block, "SUMMARY") or "(no title)"
        new_title = self._one_line(new_title) if new_title else None
        start = self._start(block)
        lines, length_changed = [], False
        for line in block.splitlines(keepends=True):
            key = line.split(":", 1)[0].split(";")[0]
            if key == "SUMMARY" and new_title:
                line = f"SUMMARY:{new_title}\r\n"
            elif key == "DTEND" and duration_minutes and start:
                line = f"DTEND:{start + dt.timedelta(minutes=int(duration_minutes)):%Y%m%dT%H%M%S}\r\n"
                length_changed = True
            lines.append(line)
        self._save(data.replace(block, "".join(lines), 1))
        old_min = self._minutes(block)
        self._note_change(self._field(block, "UID") or old_t, old_t, new_title or old_t, old_min,
                          int(duration_minutes) if length_changed else old_min)
        parts = []
        if new_title:
            parts.append(f"renamed to '{new_title}'")
        if length_changed:
            parts.append(f"now {int(duration_minutes)} min")
        elif duration_minutes:
            parts.append("length not changed (this event has no end time I can edit)")
        return f"Changed '{old_t}': " + (", ".join(parts) or "nothing to change") + "."

    def delete_event(self, title_or_id: str) -> str:
        if str(title_or_id).strip().startswith(PHONE_PREFIX):
            return self._phone_refusal(title_or_id)
        gid = self._google_id(title_or_id)
        if not gid and (refusal := self._phone_refusal(title_or_id)):
            return refusal
        if gid:
            return self._google_delete(gid)
        data, block = self._find(title_or_id)
        self._save(data.replace(block, "", 1))
        s = self._start(block)
        when = f" on {s:%a %d %b %H:%M}" if s else ""
        return f"Deleted '{self._field(block, 'SUMMARY') or '(no title)'}'{when}."

    def tools(self) -> list[Tool]:
        s = {"type": "string"}
        return [
            Tool("list_events", "List upcoming calendar events.",
                 {"days_ahead": {"type": "integer"}}, [], self.list_events,
                 source=self.source),
            Tool("add_event", "Add a calendar event. start: ISO e.g. 2026-11-24T15:00.",
                 {"title": {"type": "string"}, "start": {"type": "string"},
                  "duration_minutes": {"type": "integer"}},
                 ["title", "start"], self.add_event, needs_approval=True),
            Tool("add_events", "Add several calendar events at once (max 5).",
                 {"events": {"type": "array"}}, ["events"], self.add_events,
                 needs_approval=True, for_model=False),
            Tool("move_event", "Move an event (keeps its length). new_start: ISO.",
                 {"title_or_id": s, "new_start": s}, ["title_or_id", "new_start"],
                 self.move_event, needs_approval=True),
            Tool("change_event", "Rename an event and/or change its length.",
                 {"title_or_id": s, "new_title": s, "duration_minutes": {"type": "integer"}},
                 ["title_or_id"], self.change_event, needs_approval=True),
            Tool("delete_event", "Delete a calendar event.",
                 {"title_or_id": s}, ["title_or_id"], self.delete_event,
                 needs_approval=True, never_auto=True),
        ]

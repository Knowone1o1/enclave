"""The assistant loop.

Each message goes one of two ways:
  * chat mode  - a short prompt with no tools; the model just answers. Fast.
  * agent mode - the full prompt with tool descriptions; the model can read
                 files, use the calendar and save memories (with approval gate).

The model decides: in chat mode it answers normally, or replies with the
single word [AGENT] when it needs files, the calendar or to save a fact.
Obvious requests ("read my file", "add to calendar") skip straight to agent
mode. Every action is logged to the encrypted vault.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
from typing import Callable

from . import action_log
from .router import route
from .tools import Tool
from .vault import Memory, Vault

# Both prompts stay byte-identical between turns so Ollama can reuse its cached
# work on them. Memories change every turn, so they ride along with the newest
# user message instead (see _with_memories).
SOURCES_LINE = """Data you have: my notes, calendar, files, phone health (Health Connect/Garmin, screen time),
laptop activity. Tool results start [Source: ...]. Asked where info came from, say the source; never deny having it."""

CHAT_SYSTEM = """You are Keystone, a private personal assistant running fully on the user's own device.
Today is {today}. Be concise and practical.
In this mode you cannot see the user's files or calendar and cannot save memories.
You cannot change anything here: never say you added, changed, moved, saved or deleted something.
If answering needs the user's files, documents, calendar, or saving a new fact the user
just told you about themselves, or the user asks you to do, change or undo something,
reply with exactly: [AGENT]
Otherwise just answer normally.
""" + SOURCES_LINE + """
/no_think"""

AGENT_SYSTEM = """You are Keystone, a private personal assistant running fully on the user's own device.
Today is {today}. Be concise and practical.
Use tools when they help. Never invent file contents or calendar entries.
""" + SOURCES_LINE + """
/no_think"""

# Requests that clearly need tools go straight to agent mode (saves one model call).
MAIL_HINTS = re.compile(r"\b(e-?mails?|mails?|inbox|drafts?|reply to|write back)\b", re.I)
TOOL_HINTS = re.compile(
    r"\b(files?|folders?|documents?|docs?|pdf|notes?|read|open|search|calendar|meetings?|"
    r"events?|schedule|appointments?|remind(er)?|remember|save|"
    # edit verbs: "change that to 11", "push it back", "cancel it" need tools too
    r"change|move|reschedule|push|postpone|cancel|delete|remove|rename|update|earlier|later|"
    # health questions read the imported health data
    r"sleep|slept|heart ?rate|hrv|steps?|body ?battery|health|workouts?|run|ran|recovery|tired|"
    # laptop activity
    r"worked|been working|screen ?time|without a break|breaks?|wi-?fi|hotspot|network|activity|"
    # the laptop right now
    r"battery|charging|time is it|uptime|how long have i|since when|switched on|"
    r"turned on|woke up|laptop on)\b",
    re.I)

# A reply that says something was done ("I've updated…", "has been moved").
# Only true when a tool actually ran this turn; otherwise it's a made-up action.
_DONE = (r"(?:added|updated|changed|moved|deleted|removed|saved|scheduled|rescheduled|"
         r"created|booked|cancell?ed|renamed|written|wrote|set up|postponed)")
CLAIMS_ACTION = re.compile(
    rf"\b(?:I(?:['’]ve| have)(?:\s+\w+)?\s+{_DONE}|I\s+{_DONE}|"
    rf"(?:has|have|is|was) (?:now |been |now been )+{_DONE})\b", re.I)

# Questions about what's in the calendar: answer from the calendar, not from chat history.
CALENDAR_QUESTION = re.compile(
    r"\b(what|when|which|what's|whats|do i have|is there|anything)\b.*"
    r"\b(calendar|meetings?|events?|appointments?|schedule|busy|free)\b|"
    r"\b(calendar|meetings?|events?|appointments?)\b.*\?", re.I | re.S)
NOT_DONE = "I didn't change anything — want me to?"

# Source labels (Sam 2026-11-24): every tool result starts with "[Source: ...]" and a
# reply that used tools is kept in the history with a "[Sources used: ...]" line.
SOURCE_TAG = re.compile(r"\[Source: ([^\]\n]{1,200})")
SOURCES_NOTE = re.compile(r"^[ \t]*\[Sources used:[^\]\n]*\][ \t]*$\n?", re.M)

# Automatic memory (Sam 2026-11-22: "it doesn't remember anything from the chat").
# Before, saving depended on the small model choosing the `remember` tool, which it almost
# never did in chat mode. Now, after every turn where the user's message talks about
# themselves, one short model call pulls out lasting facts and they are saved.
SELF_CUE = re.compile(
    r"\b(my|i'?m|i am|i live|i work|i study|i like|i love|i hate|i prefer|i don'?t|i do not|"
    r"i usually|i always|i never|i have|i've got|i run|i train|i play|i speak|call me|"
    r"remember)\b", re.I)
LEARN_SYSTEM = """Read the user's message and list lasting facts about the user worth remembering
for weeks: name, where they live, work or study, people in their life, preferences, diet,
allergies, routines, goals, devices they use, names they give to places.
Not moods, not one-off plans for today, not questions, not facts about the world.
Write each fact as a short sentence about the user in the third person, e.g.
- Name is Sam.
- Is vegetarian.
One per line starting with "- ". If there is nothing, reply exactly: NONE
/no_think"""
MAX_LEARN = 3

AGENT_SIGNAL = "[AGENT]"
MAX_STEPS = 6
MEMORY_BUDGET = 600   # max characters of memories added to a message (~150 tokens, ~5-7 s of reading on a laptop CPU)
CHUNK = 400           # long text is saved as notes of at most this many characters
LONG_SAVE = 300       # a "remember this" message longer than this is saved as-is, without the model

# "remember / put this in your memory / save this" near the start of a long message
SAVE_CUE = re.compile(r"\b(remember|memori[sz]e|memory|save (this|that|it)|note (this|that|it)|"
                      r"keep (this|that|it) in mind)\b", re.I)


# ---- memory tidy-up: paragraphs -> one fact per sentence (Sam, 2026-11-23)
TIDY_SYSTEM = """Rewrite the note below about the user as short sentences, one fact per line, each line starting with "- ".
Every sentence must make sense on its own: write about {name} in the third person, using the name instead of you, your, he, she, they, his or her.
Keep every detail: names, places, organisations, numbers, dates, prices and tools. Do not add, guess or leave out anything.
/no_think"""
_SENT_SPLIT = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"'\u201d\u2019)]))\s+(?=[A-Z0-9\"'(\u201c])")
_HEADING = re.compile(r"^([^.:!?]{2,40}):\s+(?=\S)")   # "Education and Career: You are ..."
_TERMS = re.compile(r"\d[\d.,:/%-]*\d|\d|[A-Z][\w'\u2019&.-]*")
_PLAIN = {"he", "she", "they", "his", "her", "their", "the", "this", "that", "these", "it", "is",
          "has", "was", "and", "with", "also", "in", "on", "at", "for", "a", "an", "i", "my",
          "user", "name", "names", "he's", "she's", "it's", "you", "your", "yours", "you're",
          "we", "our", "me", "i'm", "other", "also"}


_NUM_WORDS = {"two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
              "twelve", "twenty", "thirty", "forty", "fifty", "hundred", "thousand", "million",
              "double", "twice", "half"}


class TidyPaused(Exception):
    """A chat wants the model: stop the background tidy-up now, try again later."""


def strip_heading(text: str) -> str:
    """Drop a short section label in front ("Education and Career: ...") - it's a title,
    not a fact."""
    return _HEADING.sub("", " ".join(text.split()), count=1)


def sentences(text: str) -> list[str]:
    return [x.strip() for x in _SENT_SPLIT.split(strip_heading(text)) if x.strip()]


_SECOND_PERSON = re.compile(r"^(You|Your)\b")


def needs_tidy(text: str) -> bool:
    """Worth a background rewrite: several sentences in one memory, or a sentence still
    written to the user ("You speak ...") instead of about them."""
    return len(sentences(text)) >= 2 or bool(_SECOND_PERSON.match(text.strip()))


def third_person(sentence: str, name: str) -> str:
    """Plain-Python fallback: "You are ..." -> "Sam is ...", "Your ..." -> "Sam's ..."."""
    for pat, rep in ((r"^You are\b", f"{name} is"), (r"^You have\b", f"{name} has"),
                     (r"^You were\b", f"{name} was"), (r"^Your\b", f"{name}'s")):
        new = re.sub(pat, rep, sentence)
        if new != sentence:
            return new
    return sentence


def key_terms(text: str) -> set[str]:
    """Numbers and capitalised words (names, places, tools) a rewrite must keep."""
    out = set()
    text = strip_heading(text)
    for t in _TERMS.findall(text):
        t = re.sub(r"['\u2019]s$", "", t).strip(".,-'\u2019")
        if t and t.lower() not in _PLAIN and (t[0].isdigit() or len(t) > 1):
            out.add(t)
    out.update(w for w in re.findall(r"[a-z]+", text.lower()) if w in _NUM_WORDS)
    return out


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("\u2019", "'").split())


def chunk_text(text: str, size: int = CHUNK) -> list[str]:
    """Split long text into notes of at most `size` characters, on paragraph and
    sentence boundaries. Short heading lines are joined to the paragraph after them."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    paras, heading = [], ""
    for line in lines:
        if len(line) < 60 and not line.endswith((".", "!", "?", ":")):
            heading = f"{heading} {line}".strip()
            continue
        paras.append(f"{heading}: {line}" if heading else line)
        heading = ""
    if heading:
        paras.append(heading)
    chunks = []
    for para in paras:
        if len(para) <= size:
            chunks.append(para)
            continue
        cur = ""
        for sent in _SENT_SPLIT.split(para):
            while len(sent) > size:                      # one huge sentence: hard cut
                if cur:
                    chunks.append(cur); cur = ""
                chunks.append(sent[:size]); sent = sent[size:]
            if cur and len(cur) + 1 + len(sent) > size:
                chunks.append(cur); cur = sent
            else:
                cur = f"{cur} {sent}".strip()
        if cur:
            chunks.append(cur)
    return chunks


def save_request(text: str) -> str | None:
    """If this is a long "remember this: ..." message, return the part to save."""
    if len(text) < LONG_SAVE:
        return None
    first, _, rest = text.strip().partition("\n")
    if len(first) <= 200 and SAVE_CUE.search(first) and rest.strip():
        return rest.strip()                              # instruction on its own first line
    head = text[:200]
    m = SAVE_CUE.search(head)
    if not m:
        return None
    end = re.search(r"[.:!?]\s", text[m.end():m.end() + 120])   # "remember this: <text>"
    return text[m.end() + end.end():].strip() if end else text.strip()


class _SignalGate:
    """Streams chat-mode text to the user, but holds back the first few
    characters until it's clear the model isn't saying [AGENT]."""

    def __init__(self, out):
        self.out, self.buf, self.state = out, "", "waiting"   # waiting | passing | agent
        self.emitted = False

    def feed(self, piece: str):
        if self.state == "passing":
            self._emit(piece); return
        if self.state == "agent":
            return
        self.buf += piece
        head = self.buf.lstrip()
        if not head:
            return
        if head.startswith(AGENT_SIGNAL):
            self.state = "agent"
        elif AGENT_SIGNAL.startswith(head):   # could still become [AGENT]
            return
        else:
            self.state = "passing"
            self._emit(self.buf.lstrip())

    def _emit(self, s):
        if s:
            self.out(s); self.emitted = True


DECLINED = "The user declined this action."   # what _run returns when the user says no
UNDOABLE = ("move_event", "change_event", "write_file")  # tasks 82, 84: Undo in the Agent log
MAX_LIST = 6        # changes that fit on one Allow card (task 48); more are not done
TOO_MANY = f"Not done: at most {MAX_LIST} changes fit on one Allow card."
STOPPED = "(stopped)"   # added under a reply the user cut short with Stop (task 71)


class Stopped(Exception):
    """The user pressed Stop: end this turn now, run no more tools."""


class Agent:
    def __init__(self, llm, vault: Vault, models: dict, tools: list[Tool],
                 approve: Callable[[str, dict], bool], embed_model: str | None = None,
                 auto_agent: bool = True,
                 approve_many: Callable[[list[tuple[str, dict]]], list[bool]] | None = None,
                 mcp=None):
        self.llm, self.vault, self.models = llm, vault, models
        self.embed_model = embed_model
        self.approve = approve
        # several changes in one model reply -> one Allow card with a tick box each;
        # returns one True/False per change. None = ask one by one (the terminal).
        self.approve_many = approve_many
        self.auto_agent = auto_agent
        self.history: list[dict] = []
        self._used_tools = False   # did the last turn run a tool? (follow-ups stay in agent mode)
        # task 78: True while cloud boost runs on the real vault -> health memories stay out
        # of the prompt (they would go to the cloud). The laptop engine and demo data: False.
        self.hide_health = False
        self.changed: list[dict] = []   # approved changing tools that ran in this turn (K3)
        # No `remember` tool (task 26b): `learn` saves lasting facts after every message, so
        # the model doesn't have to read one more tool description before each agent answer.
        self.tools = {t.name: t for t in tools}
        # mcp: an McpHub (task 23b). mcp.tools_for(text) = tools picked for this one message;
        # they come after the built-in ones, so the start of the prompt stays byte-identical.
        self.mcp = mcp
        self._turn_tools: dict[str, Tool] = {}
        # label(ref) -> readable event name for the Agent log (task 70); the app sets it
        self.label: Callable[[str], str | None] | None = None
        # task 71: set = the user pressed Stop. Checked between streamed pieces, after
        # every model reply and before every tool call. The app clears it for each new turn.
        self.stop = threading.Event()
        self.timed_out = False   # set by the window: the last Allow card got no answer (task 79)
        # task 82: undo_items() -> the calendar's undo list (the app sets it). undo_links maps
        # an Agent log entry's vault id to the undo item its move/change made. Memory only:
        # this Agent is dropped on lock, so the links (and the Undo buttons) go with it.
        self.undo_items: Callable[[], list] | None = None
        self.undo_links: dict[int, dict] = {}
        self._said: list[str] = []      # what this turn showed so far (kept if stopped)
        self._actions: list[dict] = []  # tools this turn ran so far (kept if stopped)

    def _check_stop(self) -> None:
        if self.stop.is_set():
            raise Stopped()

    # ---- memory
    def _embed(self, text):
        return self.llm.embed(self.embed_model, text) if self.embed_model else None

    @staticmethod
    def _norm(s: str) -> str:
        return " ".join("".join(ch for ch in s.lower() if ch.isalnum() or ch.isspace()).split())

    def _remember(self, fact: str) -> str:
        if any(self._norm(m.text) == self._norm(fact) for m in self.vault.all("fact")):
            return "Already known."
        self.vault.add(fact, "fact", self._embed(fact))
        return "Saved."

    def learn(self, text: str, actions=()) -> list[str]:
        """Save lasting facts from the user's own message. Returns the new facts saved.
        Skipped when the turn already used `remember`, or the message isn't about the user."""
        if any(a.get("tool") == "remember" for a in actions or ()):
            return []
        if not SELF_CUE.search(text) or len(text) > 1500:
            return []
        model = self.models.get("fast") or next(iter(self.models.values()))
        try:
            reply = self.llm.chat(model, [{"role": "system", "content": LEARN_SYSTEM},
                                          {"role": "user", "content": text}], None, max_tokens=120)
        except Exception:
            return []
        saved = []
        for line in (reply.get("content") or "").splitlines():
            fact = line.strip().lstrip("-•* ").strip()
            if not fact or fact.upper().startswith("NONE") or len(fact) > 160 or "?" in fact:
                continue
            if self._remember(fact) == "Saved.":
                saved.append(fact)
            if len(saved) >= MAX_LEARN:
                break
        if saved:
            self._log("learned", {"count": len(saved)})
        return saved

    def _log(self, event: str, detail: dict):
        self.vault.add(json.dumps({"event": event, **detail}), "log")

    def _log_action(self, tool: str, line: str, outcome: str) -> int | None:
        """One Agent log entry (task 70). Best effort: a failed write never stops the action.
        Returns the entry's vault id (None if the write failed)."""
        try:
            return action_log.record(self.vault, tool, line, outcome)
        except Exception:
            return None

    def _undo_list(self) -> list:
        try:
            return list(self.undo_items() or []) if self.undo_items else []
        except Exception:
            return []

    def _link_undo(self, log_id: int | None, before: list) -> None:
        """Task 82: the move/change that just ran added a new undo item -> link it to its
        log entry (by identity, so a later move of the same event makes a new item)."""
        new = [m for m in self._undo_list() if not any(m is b for b in before)]
        if log_id is not None and new:          # task 84: the list holds files' undo items too
            self.undo_links[log_id] = new[-1]

    # ---- prompt pieces
    @staticmethod
    def _system(template: str) -> dict:
        return {"role": "system", "content": template.format(today=dt.date.today().isoformat())}

    def _schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values() if t.for_model]

    @staticmethod
    def _with_memories(text: str, mems) -> str:
        if not mems:
            return text
        notes = "\n".join(f"- {m.text}" for m in mems)
        return f"(Private notes about me, from what I told you or saved; context only:\n{notes})\n\n{text}"

    def warmup(self) -> None:
        """Load the model(s) and pre-read both fixed prompts once, so the first
        real message doesn't pay for them."""
        self._embed("warmup")
        hi = {"role": "user", "content": "hi"}
        for model in dict.fromkeys(self.models.values()):
            for msgs, tools in (([self._system(AGENT_SYSTEM), hi], self._schemas()),
                                ([self._system(CHAT_SYSTEM), hi], None)):
                try:
                    self.llm.chat(model, msgs, tools, max_tokens=1)
                except Exception:
                    pass

    def needs_agent(self, text: str) -> bool:
        if TOOL_HINTS.search(text) or (self.mcp is not None and self.mcp.route(text)):
            return True
        if "mail_recent" in self.tools and MAIL_HINTS.search(text):   # tasks 11a/11b, only when on
            return True
        # "make it 11", "no, Friday" right after a tool turn are about that action.
        # Only while the conversation is still going (history cleared = fresh start).
        return bool(self.history) and self._used_tools

    def _recall(self, text: str):
        """Memories for this message, never more than MEMORY_BUDGET characters, so a
        big memory doesn't make every answer slow. Small memory: all of it. Bigger:
        the best matches first, then the newest short facts."""
        keep = (lambda m: m.kind != "health") if self.hide_health else (lambda m: True)
        items = [m for m in self.vault.items() if keep(m)]
        if sum(len(m.text) for m in items) <= MEMORY_BUDGET:
            return items
        ranked = [m for m in self.vault.search(text, self._embed(text), k=12) if keep(m)]
        seen = {m.id for m in ranked}
        rest = [m for m in reversed(items) if m.id not in seen]          # newest first
        short = [m for m in rest if len(m.text) <= 160]
        out, used = [], 0
        for m in ranked + short + [m for m in rest if len(m.text) > 160]:
            room = MEMORY_BUDGET - used
            if room < 60:
                break
            if len(m.text) > room:
                if out:                                  # skip it; a shorter one may still fit
                    continue
                m = Memory(m.id, m.kind, m.text[:room].rsplit(" ", 1)[0] + "…", m.created, None)
            out.append(m)
            used += len(m.text) + 3
        return out

    # ---- long text: saved straight away, no model call
    def save_long(self, body: str) -> list[int]:
        """Save long text as notes (instant). Embeddings are added later by embed_pending()."""
        name = self.user_name()                    # one memory per sentence, right away
        notes = [third_person(x, name) for c in chunk_text(body) for x in sentences(c)]
        return [self.vault.add(n, "note", None) for n in notes if len(n) > 3]

    def embed_pending(self) -> int:
        """Add search embeddings to notes saved without one. Runs in the background."""
        if not self.embed_model:
            return 0
        done = 0
        for m in self.vault.items():
            if m.embedding is None:
                emb = self._embed(m.text)
                if emb is None:
                    break
                self.vault.set_embedding(m.id, emb)
                done += 1
        return done

    def user_name(self) -> str:
        """The user's first name if a memory says it ("Name is Sam."), else "The user"."""
        for x in self.vault.items():
            mt = re.search(r"\b[Nn]ame is ([A-Z][\w'-]+)", x.text)
            if mt:
                return mt.group(1)
        return "The user"

    def tidy_one(self, llm, model: str, m, on_token=None) -> int | None:
        """Rewrite one multi-sentence memory as one fact per sentence with `llm` (always the
        laptop's model: memories never go to a cloud model for this). The model's version is
        used only if every name and number of the original is still in it; otherwise the
        original sentences are kept word for word, one per memory (so nothing is ever lost,
        and the result is always sentence by sentence). Returns the number saved, or None if
        the memory was forgotten meanwhile."""
        name = self.user_name()
        reply = llm.chat(model, [{"role": "system", "content": TIDY_SYSTEM.replace("{name}", name)},
                                 {"role": "user", "content": strip_heading(m.text)}], None,
                         max_tokens=min(900, len(m.text) // 2 + 120), on_token=on_token)
        facts = []
        for line in (reply.get("content") or "").splitlines():
            f = line.strip().lstrip("-\u2022* ").strip()
            if len(f) > 3 and not f.upper().startswith("NONE"):
                facts.append(f if f[-1] in ".!?" else f + ".")
        joined = _norm(" ".join(facts))
        if not facts or any(_norm(t) not in joined for t in key_terms(m.text)):
            facts = sentences(m.text)                  # nothing lost: the original sentences
            self._log("tidy_split", {"id": m.id})
        facts = [third_person(f, name) for f in facts]
        if [m.text] == facts:
            return 0                                   # nothing better to save: leave it
        if not any(x.id == m.id for x in self.vault.items((m.kind,))):
            return None                                # forgotten meanwhile: never bring it back
        for f in facts:
            self.vault.add(f, m.kind, None)
        self.vault.delete(m.id)
        self._log("tidied", {"count": len(facts)})
        return len(facts)

    def split_long_memories(self) -> int:
        """One-time tidy-up: memories longer than CHUNK become several short notes."""
        n = 0
        for m in self.vault.items():
            if len(m.text) > CHUNK:
                for c in chunk_text(m.text):
                    self.vault.add(c, "note", None)
                self.vault.delete(m.id)
                n += 1
        return n

    # ---- main turn
    def ask(self, text: str, override: str | None = None, on_token=None, on_reset=None) -> dict:
        """on_token(piece) receives the reply as it's generated (optional).
        on_reset() is called if text already streamed must be wiped (a chat reply
        that claimed an action it never did). The result's "streamed" says
        whether the reply was already shown that way."""
        self.changed = []   # only this turn's changes count (K3)
        self._turn_tools = {}
        self._said, self._actions = [], []
        if on_token:
            shown = on_token

            def on_token(piece):            # Stop cuts the stream between two pieces
                self._check_stop()
                self._said.append(piece)
                shown(piece)
        if on_reset:
            wiped = on_reset

            def on_reset():
                self._said.clear()
                wiped()
        try:
            out = self._ask(text, override, on_token, on_reset)
        except Stopped:
            out = self._stopped(text)
        finally:
            self._turn_tools = {}   # MCP tools live for one message only
        # saving a memory doesn't make the next message a tools follow-up
        self._used_tools = any(x.get("tool") != "remember" for x in out["actions"])
        return out

    def _stopped(self, text: str) -> dict:
        """Stop was pressed: keep what was shown so far, plus a "(stopped)" line."""
        said = "".join(self._said).replace(AGENT_SIGNAL, "").strip()
        reply = f"{said}\n\n{STOPPED}" if said else STOPPED
        if not self.history or self.history[-1]["role"] != "user":
            self.history.append({"role": "user", "content": text})
        self.history.append({"role": "assistant", "content": reply})
        self._log("stopped", {"tools_ran": len(self._actions)})
        return {"reply": reply, "role": None, "mode": "agent" if self._actions else "chat",
                "model": None, "actions": list(self._actions), "streamed": bool(said),
                "stopped": True}

    def _ask(self, text, override, on_token, on_reset) -> dict:
        body = save_request(text)
        if body:
            # "remember this: <long text>": save it as-is right away instead of having the
            # model retype it (minutes on a laptop CPU). Only a short stand-in joins the
            # chat history, so later messages don't re-read the whole paste.
            ids = self.save_long(body)
            self._log("saved_note", {"count": len(ids)})
            reply = f"Saved to memory ({len(ids)} notes)."
            self.history.append({"role": "user", "content": f"(I gave you a long text to remember: {body[:80]}…)"})
            self.history.append({"role": "assistant", "content": reply})
            if on_token:
                on_token(reply)
            return {"reply": reply, "role": "fast", "mode": "memory", "model": None,
                    "actions": [{"tool": "remember", "args": {"notes": len(ids)}, "result": "Saved."}],
                    "streamed": bool(on_token), "saved_notes": len(ids)}
        sticky = self.needs_agent(text)   # decide before this turn joins the history
        role = route(text, override=override)
        model = self.models[role]
        mems = self._recall(text)
        self.history.append({"role": "user", "content": text})
        # earlier turns stay unchanged (cache-friendly); only the newest carries memories
        recent = self.history[-12:]
        turn = recent[:-1] + [{"role": "user", "content": self._with_memories(text, mems)}]

        if self.auto_agent and not sticky:
            gate = _SignalGate(on_token) if on_token else None
            reply = self.llm.chat(model, [self._system(CHAT_SYSTEM)] + turn, None,
                                  on_token=gate.feed if gate else None)
            self._check_stop()
            content = self._clean(reply["content"])
            if AGENT_SIGNAL not in content and CLAIMS_ACTION.search(content):
                # chat mode has no tools, so "I've updated it" is never true: drop it
                # and do the turn properly in agent mode (with the approval card)
                self._log("fake_action", {"reply": content[:200]})
                if gate and gate.emitted and on_reset:
                    on_reset()
            elif AGENT_SIGNAL not in content:
                if gate and gate.state == "waiting":   # short reply that never left the gate
                    gate._emit(content)
                self.history.append({"role": "assistant", "content": content})
                return {"reply": content, "role": role, "mode": "chat", "model": model,
                        "actions": [], "streamed": bool(gate and gate.emitted)}
            # the model asked for tools: fall through to agent mode

        return self._agent_loop(model, role, turn, on_token, on_reset)

    def _agent_loop(self, model: str, role: str, turn: list[dict], on_token=None,
                    on_reset=None) -> dict:
        msgs = [self._system(AGENT_SYSTEM)] + turn
        schemas = self._schemas() + self._pick_extra(self.history[-1]["content"])
        actions = self._actions             # same list: a Stop keeps what already ran
        if "list_events" in self.tools and CALENDAR_QUESTION.search(self.history[-1]["content"]):
            # read the calendar first so the answer can't come from old chat turns
            call = {"name": "list_events", "arguments": {"days_ahead": 7}}
            result = self._run(call)
            actions.append({"tool": "list_events", "args": call["arguments"], "result": result[:200]})
            msgs.append({"role": "assistant", "content": "",
                         "tool_calls": [{"function": call}]})
            msgs.append({"role": "tool", "content": result})
        for _ in range(MAX_STEPS):
            shown = []
            sink = (lambda p: (shown.append(p), on_token(p))) if on_token else None
            reply = self.llm.chat(model, msgs, schemas, on_token=sink)
            self._check_stop()
            if not reply["tool_calls"]:
                content = self._clean(reply["content"].replace(AGENT_SIGNAL, ""))
                if not any(a["tool"] != "list_events" for a in actions) and CLAIMS_ACTION.search(content):
                    self._log("fake_action", {"reply": content[:200]})
                    if shown and on_reset:
                        on_reset()
                    content, shown = NOT_DONE, []
                self.history.append({"role": "assistant",
                                     "content": self._with_sources(content, actions)})
                return {"reply": content, "role": role, "mode": "agent", "model": model,
                        "actions": actions, "streamed": bool(shown)}
            msgs.append({"role": "assistant", "content": reply["content"],
                         "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}}
                                        for c in reply["tool_calls"]]})
            decided = self._decide_together(reply["tool_calls"])
            for i, call in enumerate(reply["tool_calls"]):
                result = self._run(call, decided.get(i))
                actions.append({"tool": call["name"], "args": call["arguments"], "result": result[:200]})
                msgs.append({"role": "tool", "content": result})
                self._check_stop()

        msg = "I stopped after several steps without finishing. Try a narrower request."
        self.history.append({"role": "assistant", "content": msg})
        return {"reply": msg, "role": role, "mode": "agent", "model": model, "actions": actions}

    @staticmethod
    def _clean(content: str) -> str:
        """Drop a "[Sources used: ...]" line the model copied from its own earlier turns
        (those lines are Enclave's notes, see _with_sources)."""
        return SOURCES_NOTE.sub("", content).strip()

    @staticmethod
    def _with_sources(content: str, actions: list[dict]) -> str:
        """The reply as it is kept in the history: plus which data sources this turn read,
        so a later "where did you get that?" still knows (the tool results themselves are
        not kept). Only read tools with a [Source: ...] label count."""
        seen = []
        for a in actions:
            m = SOURCE_TAG.match(str(a.get("result", "")))
            if m and m.group(1) not in seen:
                seen.append(m.group(1))
        return content + (f"\n[Sources used: {'; '.join(seen)}]" if seen else "")

    def _pick_extra(self, text: str) -> list[dict]:
        """Tools for this message only (MCP). A broken server never breaks the turn."""
        if self.mcp is None:
            return []
        try:
            extra = self.mcp.tools_for(text) or []
        except Exception as e:
            self._log("extra_tools_failed", {"error": type(e).__name__})
            return []
        self._turn_tools = {t.name: t for t in extra if t.name not in self.tools}
        return [t.schema() for t in self._turn_tools.values()]

    def _tool(self, name) -> Tool | None:
        return self.tools.get(name) or self._turn_tools.get(name)

    def _decide_together(self, calls) -> dict[int, bool | str]:
        """Two or more changes in one reply: ask once on a list card (task 48).
        Returns {index of call: True/False, or TOO_MANY past the first MAX_LIST}.
        Empty = ask one by one as usual."""
        if self.approve_many is None:
            return {}
        idx = [i for i, c in enumerate(calls)
               if (t := self._tool(c["name"])) is not None and t.needs_approval]
        if len(idx) < 2:
            return {}
        shown = idx[:MAX_LIST]
        items = [(calls[i]["name"], calls[i]["arguments"]
                  if isinstance(calls[i]["arguments"], dict) else {}) for i in shown]
        self._check_stop()
        picks = list(self.approve_many(items) or [])
        out: dict[int, bool | str] = {i: bool(picks[n]) if n < len(picks) else False
                                      for n, i in enumerate(shown)}
        out.update({i: TOO_MANY for i in idx[MAX_LIST:]})
        return out

    def _run(self, call, decided: bool | str | None = None) -> str:
        """decided: the user's answer from a list card (None = ask now if needed)."""
        tool = self._tool(call["name"])
        args = call["arguments"] if isinstance(call["arguments"], dict) else {}
        if not tool:
            return f"Unknown tool {call['name']}"
        if isinstance(decided, str):                 # past the list card's limit
            self._log("denied", {"tool": tool.name, "args": args})
            return decided
        if decided is None:
            self._check_stop()               # no new tool call (or Allow card) after Stop
        ok = decided if decided is not None else (not tool.needs_approval
                                                  or self.approve(tool.name, args))
        line = action_log.summary(tool.name, args, self.label) if tool.needs_approval else None
        # Stop pressed while the Allow card waited (or right after Allow) counts as Don't
        # allow. A tool that has already started is never cut off halfway.
        if tool.needs_approval and (not ok or self.stop.is_set()):
            self._log("denied", {"tool": tool.name, "args": args})
            self._log_action(tool.name, line, "timed-out" if self.timed_out else "refused")
            self._check_stop()
            return DECLINED
        self._check_stop()
        before = self._undo_list() if tool.name in UNDOABLE else None
        try:
            result = tool.fn(**args)
        except Exception as e:  # report errors back to the model instead of crashing
            result = f"Error: {e}"
        if line is not None:
            failed = str(result).startswith("Error")
            log_id = self._log_action(tool.name, line, "failed" if failed else "allowed")
            if before is not None and not failed:
                self._link_undo(log_id, before)
        label = None if tool.needs_approval else tool.source_label()
        if label and not str(result).startswith("[Source:"):
            result = f"[Source: {label}]\n{result}"
        if tool.needs_approval:   # something may have changed: never redo it silently
            self.changed.append({"tool": tool.name, "args": args, "result": result[:200]})
        self._log("tool", {"tool": tool.name, "args": args, "result": result[:300]})
        return result

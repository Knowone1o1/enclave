"""Demo data (backlog task 44): a separate, made-up data folder for showing Enclave.

    python -m keystone.demo reset     wipe and refill the demo folder (PIN 1234)
    python -m keystone.demo where     print where the demo folder is
    python -m keystone.demo check     is this laptop ready for a demo? (tasks 77, 81, 83)

The demo folder is never the real data folder. It holds its own vault (PIN 1234) with a
few made-up memories, a made-up health day and a calendar. Every date is relative to
today, so the recovery card and the clash card show up whenever you run it.

Safety: `reset` only wipes a folder that it made itself (it has the DEMO_MARK file) or an
empty one, and it refuses the real data folder.
"""
from __future__ import annotations

import datetime as dt
import gc
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import urllib.request

from . import action_log, health, netlog, phone, proactive
from .agent import Agent
from .cli import HOME, load_config
from .llm import MockLLM
from .tools import CalendarTools
from .vault import Vault

DEMO_PIN = "1234"
DEMO_MARK = ".enclave-demo"       # "this folder holds demo data only; safe to wipe"

FACTS = [
    "My name is Sam.",
    "I study in Leiden.",
    "I'm training for a 10K race.",
    "I'm vegetarian.",
    "I prefer to train in the morning.",
    "My running club meets on Thursday evenings.",
    "I like short, direct answers.",
    "I drink my coffee black.",
]


def demo_home(real_home: str = HOME) -> str:
    """`KEYSTONE_DEMO_HOME`, else a `demo` folder next to the data folder (on the key,
    so unplugging takes it along too)."""
    return os.path.abspath(os.environ.get("KEYSTONE_DEMO_HOME")
                           or os.path.join(os.path.dirname(os.path.abspath(real_home)), "demo"))


def health_csv(today: dt.date) -> str:
    """The `enclave_demo_today.csv` day: hard workout yesterday, 5.2 h sleep last night,
    Body Battery only reached 38 (generic date,metric,value CSV)."""
    y, t = (today - dt.timedelta(days=1)).isoformat(), today.isoformat()
    rows = [(y, "sleep_hours", 7.4), (y, "steps", 14250), (y, "vigorous_min", 52),
            (y, "moderate_min", 18), (y, "resting_hr", 52), (y, "body_battery_high", 81),
            (t, "sleep_hours", 5.2), (t, "resting_hr", 58), (t, "steps", 1200),
            (t, "body_battery_low", 12), (t, "body_battery_high", 38)]
    return "date,metric,value\n" + "".join(f"{d},{m},{v}\n" for d, m, v in rows)


def clash_times(now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """Start times of the two overlapping events: 14:00 and 14:30, or, if it's already
    past noon, the next full hour (+ 30 min), at the latest 23:00. The clash card needs them
    today and still to come, so start the demo before 22:00."""
    today = now.date()
    first = dt.datetime.combine(today, dt.time(14, 0))
    if now.hour >= 12:
        first = now.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
        last = dt.datetime.combine(today, dt.time(23, 0))
        if first.date() != today or first > last:
            first = last
    return first, first + dt.timedelta(minutes=30)


def _wipe(path: str, real_home: str) -> None:
    if os.path.abspath(path) == os.path.abspath(real_home):
        raise RuntimeError("Refusing to use the real data folder for demo data.")
    if os.path.isdir(path) and os.listdir(path) and not is_demo(path):
        raise RuntimeError(f"Refusing to wipe {path}: it is not empty and not a demo folder.")
    if os.path.isdir(path):
        shutil.rmtree(path)


def reset(path: str | None = None, now: dt.datetime | None = None,
          real_home: str = HOME) -> str:
    """Wipe and refill the demo folder. Returns its path. `real_home` is never touched."""
    path = os.path.abspath(path or demo_home())
    now = now or dt.datetime.now()
    today = now.date()
    _wipe(path, real_home)
    os.makedirs(os.path.join(path, "files"))
    with open(os.path.join(path, DEMO_MARK), "w") as fh:
        fh.write("Enclave demo data (made up). 'Reset demo' wipes this folder.\n")

    vault = Vault(os.path.join(path, "vault.db"), DEMO_PIN)
    try:
        for fact in FACTS:
            vault.add(fact, kind="fact")
        health._store(vault, health.parse_csv(health_csv(today)), sources=health.SRC_DEMO)
    finally:
        vault.close()

    cal = CalendarTools(os.path.join(path, "calendar.ics"))
    tomorrow = today + dt.timedelta(days=1)
    a, b = clash_times(now)
    cal.add_event("Intervals 6x800m", f"{tomorrow}T07:00", 60)
    cal.add_event("Project meeting", f"{tomorrow}T09:00", 60)
    cal.add_event("Study group", a.isoformat(timespec="minutes"), 60)
    cal.add_event("Call with Mum", b.isoformat(timespec="minutes"), 30)
    return path


def is_demo(path: str) -> bool:
    return os.path.exists(os.path.join(path, DEMO_MARK))


# ---------------- "Is the laptop ready?" (task 77)
OLLAMA = "http://127.0.0.1:11434"     # the only address `check` talks to: this laptop itself


def _ollama_models(host: str) -> list[str] | None:
    """Model names Ollama has pulled (/api/tags), or None if it doesn't answer. Only ever
    this laptop (127.0.0.1 / localhost): `check` makes no other network call."""
    if not netlog.is_local(netlog.host_of(host)):
        raise ValueError("The demo check only talks to Ollama on this laptop.")
    try:
        with netlog.urlopen(urllib.request.Request(host.rstrip("/") + "/api/tags"),
                            "Model list (Ollama)", timeout=3) as r:
            return [m.get("name") or m.get("model") or "" for m in json.loads(r.read())["models"]]
    except Exception:
        return None


def _pulled(name: str, have: list[str]) -> bool:
    """'nomic-embed-text' is listed by Ollama as 'nomic-embed-text:latest'."""
    return name in have or (":" not in name and f"{name}:latest" in have)


def _meeting_at(cal: CalendarTools, ref: str, day: dt.date) -> str | None:
    """"HH:MM" of the event `ref` on `day` in the key's calendar, or None if it isn't there."""
    e = next((e for e in proactive.events_between(cal, day, day) if e["uid"] == ref), None)
    return f"{e['start']:%H:%M}" if e else None


def demo_brief(vault: Vault, agent: Agent, now: dt.datetime) -> str | None:
    """Task 93: the morning brief as the window would show it right now (health days from
    the vault, the end of the story from the Agent log). No ideas are passed in, so the line
    is just the story: "You slept 5.2 h · Body Battery 38 · moved Project meeting 09:00 →
    10:00 (you allowed it at 07:00)". Memory only."""
    today = now.date()
    ended = proactive.story_end(action_log.entries(vault, ids=True), today,
                                proactive.story_olds(agent.undo_links))
    return proactive.morning_brief(proactive.health_days(vault, today), [], ended)


_BRIEF_MOVED = re.compile(r"moved .+ \u2192 .+ \(you allowed it at \d\d:\d\d\)")


def brief_step(briefs: list) -> tuple[bool, str]:
    """Task 93: the check's "Morning brief" line from the brief after Do it and after Move
    back (demo_loop fills `briefs`). After Do it it must name the sleep and the move
    "moved … → … (you allowed it at …)"; after Move back it must say "moved … back"."""
    fix = " Fix: tell the team, the brief at the top of For you is broken."
    after_do = briefs[0] if briefs else None
    after_back = briefs[1] if len(briefs) > 1 else None
    if not after_do:
        return False, "Morning brief: no line after Do it." + fix
    if "You slept" not in after_do or not _BRIEF_MOVED.search(after_do):
        return False, f"Morning brief: \u201c{after_do}\u201d doesn't name the sleep and the move." + fix
    if not after_back or " back to " not in after_back:
        return False, "Morning brief: after Move back it doesn't say \u201cmoved back\u201d." + fix
    return True, f"Morning brief: {after_do}"


def demo_loop(vault: Vault, cal: CalendarTools, move: dict | None, now: dt.datetime,
              briefs: list | None = None) -> str | None:
    """Task 83: the demo's last step, in the throw-away folder. Do it on "move tomorrow's
    09:00 meeting" -> 10:00; Move back (Allow answered in code) -> 09:00; the Agent log has
    two `allowed` entries. Both calls go through the agent's real approval gate and log
    (Agent._run), with Allow answered in code. Returns None when it all worked, else the
    name of the step that didn't. Key calendar only (no Google), MockLLM, no network.
    Task 93: when `briefs` is a list, the morning brief after Do it and after Move back
    is added to it (see brief_step)."""
    tool = (move or {}).get("tool")
    if not tool:
        return "Do it"
    agent = Agent(MockLLM([]), vault, {"fast": "mock"}, cal.tools(),
                  approve=lambda name, args: True)         # the Allow card, answered Allow
    agent.label = cal.label
    agent.undo_items = lambda: cal.undo
    tomorrow = now.date() + dt.timedelta(days=1)

    before = list(cal.undo)
    agent._run({"name": tool["name"], "arguments": dict(tool["arguments"])})
    new = [m for m in cal.undo if not any(m is b for b in before)]
    if not new or _meeting_at(cal, new[-1]["ref"], tomorrow) != "10:00":
        return "Do it"
    ref = new[-1]["ref"]
    if briefs is not None:
        briefs.append(demo_brief(vault, agent, now))

    back = proactive.move_back(cal, ref)
    if not back or "line" not in back:
        return "Move back"
    agent._run({"name": "move_event",
                "arguments": {"title_or_id": back["ref"], "new_start": back["new_start"]}})
    if _meeting_at(cal, ref, tomorrow) != "09:00":
        return "Move back"
    if briefs is not None:
        briefs.append(demo_brief(vault, agent, now))

    allowed = [e for e in action_log.entries(vault) if e["outcome"] == "allowed"
               and e["tool"] == "move_event"]
    return None if len(allowed) == 2 else "Agent log"


def story_run(where: str, now: dt.datetime,
              real_home: str = HOME) -> tuple[dict[str, dict], str | None]:
    """The ideas by kind and the demo loop's failed step (see story_check)."""
    return story_check(where, now, real_home)[:2]


def story_check(where: str, now: dt.datetime, real_home: str = HOME
                ) -> tuple[dict[str, dict], str | None, tuple[bool, str]]:
    """Make a fresh demo folder inside `where`, run the proactive check on it (scripted
    wording, no model), then the demo loop (task 83), and wipe it again. Returns the ideas
    by kind, the loop's failed step (None = it worked) and the morning brief's (ok, line)
    (task 93). Sam's own demo folder and the real vault are never opened."""
    path = tempfile.mkdtemp(prefix=".demo-check-", dir=where)
    try:
        reset(path, now, real_home=real_home)
        vault = Vault(os.path.join(path, "vault.db"), DEMO_PIN)
        try:
            cal = CalendarTools(os.path.join(path, "calendar.ics"))   # key only: Google off
            out = proactive.run_check(vault, cal, MockLLM([]), "mock", now=now,
                                      files_root=os.path.join(path, "files"))
            ideas = {s["kind"]: s for s in out}
            briefs: list = []
            try:
                failed = demo_loop(vault, cal, ideas.get("short_sleep_tomorrow"), now, briefs)
            except Exception:
                failed = "Do it"
            try:
                brief = brief_step(briefs)
            except Exception as e:                 # an odd brief never stops the check
                brief = (False, f"Morning brief couldn't be built ({type(e).__name__}). "
                                "Fix: tell the team.")
        finally:
            vault.close()
        return ideas, failed, brief
    finally:
        gc.collect()               # sqlite is only really closed by the GC (Windows can't delete open files)
        shutil.rmtree(path, ignore_errors=True)


def story_ideas(where: str, now: dt.datetime, real_home: str = HOME) -> dict[str, dict]:
    """The ideas only (see story_run)."""
    return story_run(where, now, real_home)[0]


def port_free(port: int) -> bool:
    """Can Enclave take this port? Bind it on 127.0.0.1 for a moment and let go at once: no
    listening, nothing on the LAN, no network call (task 81)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):    # Windows: don't share a port someone holds
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def check(cfg: dict, host: str = OLLAMA, where: str | None = None,
          now: dt.datetime | None = None, real_home: str = HOME,
          port: int | None = None) -> list[tuple[bool, str]]:
    """One (ok, line) per step. `where` = the folder the throw-away demo goes in (default:
    next to the demo folder, so on the key and never on the host PC). The story step uses
    today 07:00 as its clock, so it gives the same answer whatever the time."""
    steps = []
    have = _ollama_models(host)
    if have is None:
        steps.append((False, f"Ollama isn't answering on {host.split('//')[-1]}. Fix: start the "
                             "Ollama app (or run `ollama serve`), then run this check again."))
    else:
        steps.append((True, "Ollama is running on this laptop."))
    wanted = sorted({m for m in (cfg.get("models") or {}).values() if m})
    if have is None:
        steps.append((False, "Can't see which models are pulled until Ollama runs."))
    else:
        missing = [m for m in wanted if not _pulled(m, have)]
        if missing:
            steps.append((False, "Model not pulled: " + ", ".join(missing) + ". Fix: "
                          + " and ".join(f"`ollama pull {m}`" for m in missing) + "."))
        else:
            steps.append((True, "Model pulled: " + ", ".join(wanted) + "."))

    where = where or os.path.dirname(demo_home(real_home))
    now = now or dt.datetime.combine(dt.date.today(), dt.time(7, 0))
    try:
        ideas, failed, brief = story_check(where, now, real_home)
        rec, move = ideas.get("recovery"), ideas.get("short_sleep_tomorrow")
        lost = [n for n, i in (("the recovery idea", rec),
                               ("the 'move tomorrow's 09:00 meeting' idea", move))
                if not (i and i.get("tool"))]
        if lost:
            steps.append((False, "Demo story: " + " and ".join(lost) + " didn't show up with "
                          "Do it. Fix: update Enclave (git pull) and tell the team."))
        else:
            steps.append((True, "Demo story: the recovery idea and 'move tomorrow's 09:00 "
                                "meeting' both show up with Do it."))
        if failed:
            steps.append((False, f"Demo loop: {failed} didn't work. Fix: tell the team, the demo will "
                                 "fail at that step."))
        else:
            steps.append((True, "Demo loop: move \u2192 move back \u2192 log."))
        steps.append(brief)
    except Exception as e:                       # e.g. the key is read-only or full
        steps.append((False, f"Demo story couldn't run ({type(e).__name__}: {e}). "
                             "Fix: check the key has free space and isn't read-only."))

    port = int(port or cfg.get("phone_port") or phone.DEFAULT_PORT)
    if port_free(port):
        steps.append((True, f"Phone link port {port} is free."))
    else:
        steps.append((False, f"Port {port} is in use by another program. "
                             "Fix: close it or restart the laptop."))
    return steps


def _say(ok: bool, line: str) -> None:
    mark = "\u2713" if ok else "\u2717"
    try:
        print(f"{mark} {line}")
    except UnicodeEncodeError:                   # an old Windows console code page
        print(f"{'OK' if ok else 'X '} {line}")


def main(argv: list[str]) -> None:
    if argv[:1] == ["reset"]:
        print(f"Demo data ready in {reset()} (PIN {DEMO_PIN}).")
    elif argv[:1] == ["where"]:
        print(demo_home())
    elif argv[:1] == ["check"]:
        steps = check(load_config(), host=OLLAMA, real_home=HOME)
        for ok, line in steps:
            _say(ok, line)
        good = all(ok for ok, _ in steps)
        print("Ready for the demo." if good else "Not ready yet: fix the lines marked above.")
        sys.exit(0 if good else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

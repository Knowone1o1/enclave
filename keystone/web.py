"""The Enclave window.

Runs a tiny web server on 127.0.0.1 (this computer only) and opens it as an
app window (Edge app mode on Windows: no address bar, no tabs). Standard
library only, so it works with the embedded Python on the key.

    python -m keystone          the window
    python -m keystone --cli    the old terminal version

Safety:
  * listens on 127.0.0.1 only, on a random port
  * every API call needs a random per-session token (kept in the page's URL #fragment)
  * Host header must match, so other websites can't reach it (DNS rebinding)
  * the browser profile lives in a temp folder that is deleted on exit
  * closing the window locks the vault and stops Enclave
"""
from __future__ import annotations

import datetime as dt
import http.client
import hashlib
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import action_log, demo, garmin_watch, gcal, health, netlog, phone, phone_calendar, phone_link, proactive, rules
from .agent import DECLINED, Agent, TidyPaused, needs_tidy
from .cli import HOME, load_config
from .llm import CloudError, OpenAICompat, make_backend
from .mcp import servers_from_config
from .mcp_tools import McpHub
from . import hass
from .proactive import run_check
from . import activity as act
from . import mail, weather
from .tools import CalendarTools, FileTools, Tool
from .vault import BadRecoveryCode, Vault, WrongPin, WrongRecoveryCode
from . import models_catalog

HERE = os.path.dirname(os.path.abspath(__file__))
UI_FILE = os.path.join(HERE, "ui", "index.html")
SW_FILE = os.path.join(HERE, "ui", "sw.js")     # pop-up click handler (task 39)
# Only used when Enclave can't watch the window process (default browser instead of Edge).
# Browsers slow down timers in background windows (Edge: ~1 ping/min after 5 min), so this
# must be long, or Enclave would quit while the user is just in another app.
HEARTBEAT_TIMEOUT = 15 * 60   # seconds without a ping from the window -> lock (and quit if not kept running)
EJECT_EXIT = 75               # exit code that tells key/start.ps1 to eject the key after shutting down
RUNNING_FILE = "enclave-running.json"   # in TEMP (on the key when started from it): port + wake secret
HANDOFF_SECS = 10
MAX_PIN_TRIES = 5             # wrong PINs in a row before Enclave stops accepting PINs for a while
PIN_LOCKOUT = 15 * 60         # seconds (Sam, 2026-11-22: "set the limit to 5 and then it locks")             # Edge exiting this fast = it handed the window to another process
GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
# Task 46: cloud boost is meant for demo data. Shown when it is on with the real vault.
CLOUD_WARNING = ("Cloud boost sends this chat and matching memories to Google; health data is "
                 "never sent. Use demo data.")
# Task 78: what health_days returns instead of the data while cloud boost runs on the real vault
HEALTH_STAYS = "Health data stays on this laptop. Tap Back to laptop to ask about it."
CLOUD_ASK = ("Cloud boost sends your chats and matching memories from your real vault to Google. "
             "Switch anyway? (Demo data is safer: Developer tools → Start demo.)")
# K3: wait at most this long for the cloud (no data at all), then answer on the laptop
CLOUD_TIMEOUT_S = 20
CLOUD_FALLBACK_NOTE = "Cloud boost unreachable — answered on this laptop."
# network, HTTP 429/500 (HTTPError is an OSError), timeouts, unreadable replies
CLOUD_ERRORS = (OSError, http.client.HTTPException, CloudError)
APPROVE_TIMEOUT = 300        # seconds an Allow card waits; no answer = Don't allow (task 79)
EXPIRED_TEXT = "This card timed out, nothing changed."
CHECK_WAIT = 15              # seconds a chat waits for a running periodic check round



# Kinds of action the user can choose to protect with the PIN (all off by default).
PIN_KINDS = {
    "pay": "Payments and ordering",
    "send": "Sending messages or email",
    "delete": "Deleting things",
    "home": "Locks and alarms",
    "rules": "Saving standing rules",
}


def pin_kind(tool: str) -> str | None:
    """Which PIN kind a tool belongs to (by name), or None."""
    t = tool.lower()
    if any(w in t for w in ("pay", "order", "buy", "purchase", "checkout", "transfer")):
        return "pay"
    if t.startswith(("send", "reply", "forward", "post")) or "message" in t or "email" in t:
        return "send"
    if t.startswith(("delete", "remove", "forget")):
        return "delete"
    if any(w in t for w in ("lock", "alarm", "door", "garage")):
        return "home"
    return None

def words_per_sec(words: int, start: float | None, last: float | None) -> int | None:
    """Reading speed of a streamed answer: words / seconds between its first and last piece.
    None when nothing was streamed (then the window just shows the total time)."""
    if not words or start is None or last is None:
        return None
    return max(1, round(words / max(last - start, 0.05)))   # a one-piece answer isn't 0 s


class App:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.token = secrets.token_urlsafe(24)
        self.host = ""                       # "127.0.0.1:<port>", set once the server is up
        self.vault: Vault | None = None
        self.llm = None
        self.agent: Agent | None = None
        self.ready = False
        self.chat_ready = False   # chat usable before the unlock check is done (model already loaded)
        self.warming = False      # the unlock check holds `busy`: a chat waits for it
        self.warmup_secs: float | None = None
        self.calendar: CalendarTools | None = None
        self.files: FileTools | None = None       # task 84: set on unlock, dropped on lock
        self.phone_calendar_sent = None      # when the paired phone last sent its calendar
        self.suggestions: list[dict] = []     # from the proactive check; kept in memory only
        self.dismissed: set[str] = set()      # idea ids dismissed this session (task 27); cleared on lock
        self.ideas_rev = 0                    # +1 each time the check runs; /api/ping tells the window
        self.preapproved: tuple | None = None  # (tool, args) the user just pressed "Do it" on
        self.unlocked_at: dt.datetime | None = None   # when this session's PIN was accepted
        self.tracker: act.Tracker | None = None  # laptop activity (task 36), only while unlocked
        self.activity_stop: threading.Event | None = None
        self.probe = None                       # created on first use (Windows only)
        self.chat_id: int | None = None       # vault item of the open conversation (kind "chat")
        # Decrypted copies of saved chats, kept only while unlocked, so the chat list can be
        # browsed while Enclave is busy answering (the vault itself is busy then).
        self.chat_cache: dict[int, dict] = {}
        # Engine: "key" = the local model on this laptop; "cloud" = optional cloud boost
        # (any OpenAI-compatible API, e.g. Gemini). Off unless the user switches it on.
        self.engine = "key"
        self.cloud_real_ok = False            # task 46: user said yes to cloud on the real vault (this unlock)
        self.key_llm = None
        self.key_models: dict = {}
        self.downloads: dict[str, dict] = {}   # model downloads in progress / done (this session)
        self.chat_msgs: list[dict] = []       # what the window shows for it
        self.demo = False                     # True while the demo data folder is in use (task 44)
        self.use_home(HOME)
        self.busy = threading.Lock()          # one model/vault job at a time
        self.events: queue.Queue | None = None
        self.pending: dict[str, dict] = {}
        self.expired: list[str] = []         # ids of Allow cards that timed out (newest last)
        self.last_ping = 0.0
        self.server: ThreadingHTTPServer | None = None
        self.browser: subprocess.Popen | None = None
        self.browser_dir: str | None = None
        self.browser_started = 0.0
        self.stopping = False
        self.check_stop: threading.Event | None = None   # set = the periodic check thread ends
        self.checking = False                 # True while a periodic round holds `busy`
        self.tidying = False                  # True while the background memory tidy-up holds `busy`
        self.tidy_running = False             # a tidy-up thread is alive
        self.chat_waiting = threading.Event() # set = something wants `busy`: the tidy-up stops
        self.tidy_failed: set[int] = set()    # memories kept as they are this unlock
        self.forecast = weather.Forecast()    # task 31; in memory only, dropped on lock
        self.phone = phone.Pairing()          # task 49a: pairing code + phone tokens, RAM only
        self.phone_link = phone_link.PhoneLink(self.phone, HOME, app=self)   # task 50a/50b: LAN listener, off until Pair phone
        # Closing the window locks the vault but keeps Enclave (engine + model) running, so
        # opening it again is instant (Start-Enclave.bat -> /api/wake). Sam, 2026-11-23.
        self.keep_running = bool(cfg.get("keep_running", True))
        self.url: str | None = None           # the window's address (with the token), set in main()
        self.wake_secret = secrets.token_urlsafe(24)   # only lets start.ps1 reopen the window
        self.exit_code = 0                    # EJECT_EXIT: start.ps1 ejects the key after quitting

    # ---- data folder: the real one, or the demo one (task 44)
    def use_home(self, home: str, demo: bool = False) -> None:
        """Point the vault, calendar, health inbox and files folder at `home`. In the demo
        the files folder is the demo's own, never the user's real files_root."""
        self.home, self.demo = home, demo
        root = None if demo else self.cfg.get("files_root")
        self.files_root = os.path.expanduser(root or os.path.join(home, "files"))
        self.vault_path = os.path.join(home, "vault.db")

    def start_demo(self) -> None:
        """Lock, wipe + refill the demo folder, open it with the demo PIN. Also "Reset demo"."""
        self.lock()
        path = demo.demo_home(HOME)
        demo.reset(path, now=proactive._now(), real_home=HOME)   # refuses the real data folder; same clock as the check
        self.use_home(path, demo=True)
        self.unlock(demo.DEMO_PIN, None)

    def exit_demo(self) -> None:
        """Lock and go back to the real data folder (its PIN screen)."""
        self.lock()
        self.use_home(HOME)

    # ---- state
    def state(self) -> dict:
        return {
            "locked": self.vault is None,
            "first_run": not os.path.exists(self.vault_path),
            "ready": self.ready,
            "chat_ready": self.ready or self.chat_ready,
            "warmup_secs": self.warmup_secs,
            "model": self.cfg["models"].get("fast"),
            "files_root": self.files_root,
            "pin_for_sensitive": self.pin_for_sensitive(),
            "pin_for": self.pin_for(),
            "demo": self.demo,
            "on_key": bool(os.environ.get("KEYSTONE_ON_KEY")),
            "keep_running": self.keep_running,
            "has_recovery": self.has_recovery(),
        }

    # ---- recovery code reminder (task 6b-2c): vaults without a code get a "Create a recovery
    # code" card, at most once a day. "Not today" stores only today's date as a setting.
    def has_recovery(self) -> bool | None:
        if self.vault is None:
            return None
        try:
            return self.vault.has_recovery()
        except Exception:
            return None

    def recovery_nudge(self, today: dt.date | None = None) -> bool:
        if self.vault is None or self.has_recovery() is not False:
            return False
        today = (today or dt.date.today()).isoformat()
        return self.vault.get_setting("recovery_nudge_day", "") != today

    def recovery_later(self, today: dt.date | None = None) -> None:
        if self.vault is not None:
            self.vault.set_setting("recovery_nudge_day", (today or dt.date.today()).isoformat())

    # ---- PIN for chosen kinds of action (user, 2026-11-22: off by default — asking for the
    # PIN on every action is annoying and not agentic). The user picks in the memory panel
    # which kinds need the PIN (e.g. payments/ordering). The Allow card for sensitive tools
    # (never_auto) still shows; the PIN is an extra, optional step. Adding a kind never
    # needs the PIN; removing one does.
    def pin_for(self) -> list[str]:
        if self.vault is None:
            return []
        raw = self.vault.get_setting("pin_for", "") or ""
        return [k for k in raw.split(",") if k in PIN_KINDS]

    # ---- preferences from the Settings panel (stored in the vault; config.json is the fallback)
    CHECK_CHOICES = (0, 10, 20, 30, 60)
    BREAK_CHOICES = (45, 60, 90, 120)

    def _int_pref(self, key: str, cfg_key: str, default: int) -> int:
        v = self.vault.get_setting(key) if self.vault else None
        try:
            return int(v if v is not None else self.cfg.get(cfg_key, default))
        except (TypeError, ValueError):
            return default

    def check_minutes(self) -> int:
        return self._int_pref("check_minutes", "check_minutes", 20)

    def break_minutes(self) -> int:
        return self._int_pref("break_minutes", "activity_break_minutes", 90)

    # task 86: what counts as a rough night / an early meeting. Vault setting first, then
    # config.json "ideas": {"short_sleep_h", "early_hour"}, then the proactive defaults.
    # A bad stored value never breaks the check: it falls back to the default.
    def short_sleep_h(self) -> float:
        v = self.vault.get_setting("short_sleep_h") if self.vault else None
        if v is None:
            v = (self.cfg.get("ideas") or {}).get("short_sleep_h", proactive.SHORT_SLEEP_H)
        try:
            return proactive.parse_short_sleep(v)
        except ValueError:
            return proactive.SHORT_SLEEP_H

    def early_hour(self) -> int:
        v = self.vault.get_setting("early_hour") if self.vault else None
        if v is None:
            v = (self.cfg.get("ideas") or {}).get("early_hour", proactive.EARLY_HOUR)
        try:
            return proactive.parse_early_hour(v)
        except ValueError:
            return proactive.EARLY_HOUR

    def prefs(self) -> dict:
        return {"check_minutes": self.check_minutes(), "break_minutes": self.break_minutes(),
                "short_sleep_h": self.short_sleep_h(), "early_hour": self.early_hour(),
                "activity": self.activity_on(),
                "activity_supported": bool(getattr(self._probe(), "supported", False)),
                "weather": self.weather_on(), "home_location": self.home_location_text(),
                "check_choices": list(self.CHECK_CHOICES), "break_choices": list(self.BREAK_CHOICES)}

    def set_prefs(self, p: dict) -> None:
        if "check_minutes" in p:
            m = int(p["check_minutes"])
            if m not in self.CHECK_CHOICES:
                raise ValueError("check_minutes must be one of %s" % (self.CHECK_CHOICES,))
            self.vault.set_setting("check_minutes", str(m))
            self.start_periodic()                 # restart with the new interval (0 = off)
        if "break_minutes" in p:
            m = int(p["break_minutes"])
            if m not in self.BREAK_CHOICES:
                raise ValueError("break_minutes must be one of %s" % (self.BREAK_CHOICES,))
            self.vault.set_setting("break_minutes", str(m))
        # check both first, so a bad value never leaves one of the two half-saved
        sleep_h = proactive.parse_short_sleep(p["short_sleep_h"]) if "short_sleep_h" in p else None
        early = proactive.parse_early_hour(p["early_hour"]) if "early_hour" in p else None
        if sleep_h is not None:
            self.vault.set_setting("short_sleep_h", f"{sleep_h:g}")
        if early is not None:
            self.vault.set_setting("early_hour", str(early))
        if ("short_sleep_h" in p or "early_hour" in p) and self.ready:
            self.check_soon()                     # the ideas follow the new values right away
        if "activity" in p and bool(p["activity"]) != self.activity_on():
            self.set_activity(bool(p["activity"]))
        if "home_location" in p:
            self.set_home_location(p["home_location"])

    # ---- weather (task 31). The first call to the internet, so OFF unless config.json has
    # "weather": true. The home location is personal, so it's an encrypted vault item (kind
    # "home_location", never used for recall), not a plain setting.
    def weather_on(self) -> bool:
        return bool(self.cfg.get("weather", False))

    def home_location(self) -> tuple[float, float] | None:
        items = self.vault.items(("home_location",)) if self.vault else []
        return weather.parse_location(items[-1].text) if items else None

    def home_location_text(self) -> str:
        loc = self.home_location()
        return f"{loc[0]:.2f}, {loc[1]:.2f}" if loc else ""

    def set_home_location(self, text) -> None:
        loc = weather.parse_location(text) if str(text or "").strip() else None
        if str(text or "").strip() and loc is None:
            raise ValueError("Type it as latitude, longitude, e.g. 52.37, 4.90")
        for m in self.vault.items(("home_location",)):
            self.vault.delete(m.id)
        if loc:
            self.vault.add(f"{loc[0]:.2f},{loc[1]:.2f}", kind="home_location")
        self.forecast = weather.Forecast()

    def weather_hours(self) -> dict | None:
        """Hourly forecast for the home location, or None (off, no location, offline)."""
        if not self.weather_on():
            return None
        loc = self.home_location()
        return self.forecast.get(loc[0], loc[1], dt.datetime.now()) if loc else None

    # ---- model in use (Settings / model button). Download is task 26; switching works
    # between models already on the key.
    def use_model(self, model_id: str) -> str:
        if self.engine != "key":
            self._use_engine("key")
        installed = self.llm.list_models() if self.llm else []
        if model_id not in installed and model_id + ":latest" not in installed:
            raise LookupError("That model isn't on this key yet.")
        for role in list(self.cfg["models"]):
            self.cfg["models"][role] = model_id    # the agent shares this dict
        self.key_models = dict(self.cfg["models"])
        self.vault.set_setting("model", model_id)
        threading.Thread(target=self._warmup_model, daemon=True).start()
        return model_id

    # ---- engine: laptop model or optional cloud boost (demo of what a bigger model adds)
    def cloud_settings(self) -> tuple[dict, str]:
        """Cloud settings from config.json "cloud" + the API key, which never goes in the
        repo: env KEYSTONE_CLOUD_API_KEY, else the file cloud_key.txt in the data folder."""
        c = dict(self.cfg.get("cloud") or {})
        key = os.environ.get("KEYSTONE_CLOUD_API_KEY", "").strip()
        if not key:
            try:
                with open(os.path.join(HOME, "cloud_key.txt"), encoding="utf-8") as fh:
                    key = fh.read().strip()
            except OSError:
                key = ""
        return c, key

    def engine_state(self) -> dict:
        c, key = self.cloud_settings()
        return {"engine": self.engine,
                "demo": self.demo,
                # task 46: cloud on the real vault -> the window shows a yellow warning line
                "cloud_warning": CLOUD_WARNING if self.engine == "cloud" and not self.demo else "",
                "key_model": self.key_models.get("fast") or self.cfg["models"].get("fast"),
                "cloud": {"ready": bool(c.get("model") and key), "model": c.get("model") or "",
                          "label": c.get("label") or "Cloud boost"}}

    def engine_label(self) -> str:
        """Short name shown under an answer: the cloud label or "on this laptop"."""
        if getattr(self, "engine", "key") == "cloud":
            c, _ = self.cloud_settings()
            return c.get("label") or "Cloud boost"
        return "on this laptop"

    def _use_engine(self, target: str) -> None:
        """Swap the model behind the agent. Caller holds `busy` (or nothing is running)."""
        if target == "key":
            llm, model = self.key_llm, None
        else:
            c, key = self.cloud_settings()
            if not (c.get("model") and key):
                raise RuntimeError("Cloud boost isn't set up yet: add the model in config.json "
                                   "and your API key in data/cloud_key.txt.")
            # K3: a cloud that stays silent this long counts as unreachable (falls back)
            llm = OpenAICompat(c.get("base_url") or GEMINI_OPENAI_URL, key,
                               timeout=float(c.get("timeout_s") or CLOUD_TIMEOUT_S))
            try:                                    # one tiny call: wrong key/model fails here
                llm.chat(c["model"], [{"role": "user", "content": "Reply with OK."}], max_tokens=16)
            except Exception as e:
                raise RuntimeError(f"Couldn't reach the cloud model ({type(e).__name__}). "
                                   "Check the key, the model name and the internet.") from None
            model = c["model"]
        self.llm = llm
        if self.agent:
            self.agent.llm = llm
            # task 78: cloud on the real vault -> health memories stay out of the prompt
            self.agent.hide_health = target == "cloud" and not self.demo
        for role in list(self.cfg["models"]):       # the agent shares this dict
            self.cfg["models"][role] = model or self.key_models.get(role) or self.key_models.get("fast")
        self.engine = target

    def health_stays_local(self) -> bool:
        """Task 78: cloud boost on the real vault never sends health data to the cloud."""
        return getattr(self, "engine", "key") == "cloud" and not self.demo

    def health_tool(self, vault) -> Tool:
        """Same name, text and schema on every engine (the tool list stays byte-identical
        for prefix caching); only what it returns changes."""
        def run(days=7, date=None):
            if self.health_stays_local():
                return HEALTH_STAYS
            return health.describe_days(vault, days, date)
        return Tool("health_days", "Daily health data: sleep, resting HR, steps, Body Battery. "
                    "date=YYYY-MM-DD or days=N.",
                    {"days": {"type": "integer"}, "date": {"type": "string"}}, [], run)

    def cloud_needs_ok(self) -> bool:
        """Task 46: switching to cloud from the real vault (not demo data) asks once per
        unlock, unless config "cloud": {"allow_real_vault": true}."""
        allow = bool((self.cfg.get("cloud") or {}).get("allow_real_vault", False))
        return not self.demo and not allow and not self.cloud_real_ok

    def set_engine(self, target: str, confirm: bool = False) -> dict:
        if target not in ("key", "cloud"):
            raise ValueError("Unknown engine.")
        if not self.agent:
            raise RuntimeError("Locked.")
        if target == "cloud" and self.engine != "cloud" and self.cloud_needs_ok():
            if not confirm:                         # nothing sent yet: the window asks first
                return {**self.engine_state(), "needs_ok": CLOUD_ASK}
        if not self.want_busy(15):
            raise RuntimeError("Busy answering - try again in a moment.")
        try:
            if target != self.engine:
                self._use_engine(target)
                if target == "cloud" and not self.demo:
                    self.cloud_real_ok = True       # asked once; not again until the next unlock
        finally:
            self.busy.release()
        return self.engine_state()

    # ---- downloads (task 26): the local Ollama engine fetches the model from its library
    # and stores it on the key. Only when the user clicks Download; one at a time.
    def custom_models(self) -> list[str]:
        try:
            v = json.loads(self.vault.get_setting("custom_models", "[]") or "[]") if self.vault else []
        except ValueError:
            v = []
        return [m for m in v if models_catalog.valid_name(m)]

    def add_custom_model(self, name: str) -> str:
        name = name.strip()
        if not models_catalog.valid_name(name):
            raise ValueError("That doesn't look like a model name. Use the name from the Ollama "
                             "library, e.g. llama3.2:3b or hf.co/user/model:Q4_K_M.")
        cur = self.custom_models()
        if name not in cur and name not in {m["id"] for m in models_catalog.CATALOG}:
            self.vault.set_setting("custom_models", json.dumps(cur + [name]))
        return name

    def download_model(self, name: str) -> dict:
        if not hasattr(self.llm, "pull"):
            raise RuntimeError("Downloading works with the Ollama engine only.")
        known = {m["id"] for m in models_catalog.CATALOG} | set(self.custom_models())
        if name not in known:
            raise LookupError("Add it as a custom model first.")
        if any(d.get("state") == "downloading" for d in self.downloads.values()):
            raise RuntimeError("Another download is still running.")
        self.downloads[name] = {"state": "downloading", "status": "starting", "pct": 0}
        threading.Thread(target=self._pull, args=(name,), daemon=True).start()
        return self.downloads[name]

    def _pull(self, name: str) -> None:
        d = self.downloads[name]

        def progress(status, done, total):
            d["status"] = status
            if total:
                d["pct"] = round(100 * (done or 0) / total)
                d["gb"] = round(total / 1e9, 1)
        try:
            self.llm.pull(name, progress)
            d.update(state="done", status="Downloaded", pct=100)
        except Exception as e:
            d.update(state="error", status=str(e)[:200] or type(e).__name__)

    def _warmup_model(self):
        with self.busy:
            try:
                self.agent.warmup()
            except Exception:
                pass

    def pin_for_sensitive(self) -> bool:          # any kind chosen (shown in /api/state)
        return bool(self.pin_for())

    def tool_needs_pin(self, tool: str) -> bool:
        kind = pin_kind(tool)
        return kind is not None and kind in self.pin_for()

    def verify_pin(self, pin) -> tuple[bool, int, str | None]:
        """Check the PIN for a sensitive action. Wrong PINs count towards the same
        5-tries lockout as the unlock screen. Returns (ok, http_status, error)."""
        wait = self.pin_lockout_left()
        if wait:
            return False, 429, f"Too many wrong PINs. Try again in {max(1, round(wait / 60))} min."
        if self.vault is not None and self.vault.check_pin(str(pin or "")):
            self.pin_ok()
            return True, 200, None
        left = self.pin_failed()
        if left == 0:
            return False, 429, f"Too many wrong PINs. Try again in {PIN_LOCKOUT // 60} min."
        return False, 401, f"Wrong PIN. {left} {'try' if left == 1 else 'tries'} left."

    # ---- unlock + warm up
    # ---- wrong-PIN limit (kept in a small file next to the vault so restarting Enclave
    # doesn't reset it; a speed bump until the key's secure chip does the real limit)
    def _pin_state_path(self) -> str:
        return os.path.join(HOME, "pin_attempts.json")

    def _pin_state(self) -> dict:
        try:
            with open(self._pin_state_path()) as fh:
                d = json.load(fh)
            return {"fails": int(d.get("fails", 0)), "until": float(d.get("until", 0))}
        except (OSError, ValueError, TypeError):
            return {"fails": 0, "until": 0.0}

    def _save_pin_state(self, d: dict) -> None:
        try:
            os.makedirs(HOME, exist_ok=True)
            with open(self._pin_state_path(), "w") as fh:
                json.dump(d, fh)
        except OSError:
            pass

    def pin_lockout_left(self) -> int:
        return max(0, int(self._pin_state()["until"] - time.time()))

    def pin_failed(self) -> int:
        """Count a wrong PIN; returns tries left (0 = now locked out)."""
        d = self._pin_state()
        d["fails"] += 1
        if d["fails"] >= MAX_PIN_TRIES:
            d = {"fails": 0, "until": time.time() + PIN_LOCKOUT}
            self._save_pin_state(d)
            return 0
        self._save_pin_state(d)
        return MAX_PIN_TRIES - d["fails"]

    def pin_ok(self) -> None:
        if os.path.exists(self._pin_state_path()):
            self._save_pin_state({"fails": 0, "until": 0})

    def unlock(self, pin: str, repeat: str | None, opened: Vault | None = None) -> None:
        """Open the vault with the PIN and start everything. `opened` = a vault that was already
        opened another way (the recovery code, see recover())."""
        first = not os.path.exists(self.vault_path)
        if len(pin) < 4:
            raise ValueError("Use a PIN of at least 4 characters.")
        # PIN is typed once (user's choice); the window offers "Show" to check it.
        # `repeat` is still honoured if a client sends it.
        if first and repeat not in (None, "", pin):
            raise ValueError("The two PINs don't match.")
        os.makedirs(self.home, exist_ok=True)
        os.makedirs(self.files_root, exist_ok=True)
        vault = opened or Vault(self.vault_path, pin)  # raises WrongPin
        llm = make_backend(self.cfg)
        installed = llm.list_models()
        if not installed:
            vault.close()
            raise RuntimeError("Can't reach the AI engine. Is Ollama running?")
        chosen = vault.get_setting("model")           # picked in the model menu earlier
        if chosen and (chosen in installed or chosen + ":latest" in installed):
            for role in list(self.cfg["models"]):
                self.cfg["models"][role] = chosen
        missing = [m for m in set(self.cfg["models"].values())
                   if m not in installed and m + ":latest" not in installed]
        if missing:
            vault.close()
            raise RuntimeError("Model not installed: " + ", ".join(missing))
        self.calendar = CalendarTools(os.path.join(self.home, "calendar.ics"),
                                      gcal.remote_for(self.cfg, vault))
        self.calendar.phone, self.phone_calendar_sent = phone_calendar.load(vault)
        self.files = FileTools(self.files_root)       # task 84: keeps old versions (memory)
        tools = self.files.tools() + self.calendar.tools() + [
            self.health_tool(vault),
            Tool("activity_today", "Laptop now + user's work: time, on since, battery, active time, apps, "
                 "Wi-Fi + its name, time since a break. days=N back.",
                 {"days": {"type": "integer"}}, [], self.activity_today,
                 source="Enclave's activity tracker on this laptop"),
            Tool("set_activity", "Turn activity tracking and break reminders on/off; break_minutes=N.",
                 {"on": {"type": "boolean"}, "break_minutes": {"type": "integer"}}, [],
                 self.set_activity, needs_approval=True),
            Tool("name_this_place", "Name the current Wi-Fi network: only a name the user said, never 'unknown'.",
                 {"label": {"type": "string"}}, ["label"], self.name_this_place,
                 needs_approval=True)]
        tools += mail.tools_for(self.cfg, vault)      # task 11a: [] unless "email" is on
        self.vault, self.llm = vault, llm
        self.key_llm, self.key_models, self.engine = llm, dict(self.cfg["models"]), "key"
        self.unlocked_at = dt.datetime.now()
        servers = servers_from_config(self.cfg)       # {} unless MCP is switched on
        # per-message tools: MCP servers (23b) + Home Assistant (task 10); None if both are off
        self.mcp = hass.extras(McpHub(servers) if servers else None,
                               hass.hass_for(self.cfg, vault))
        self.agent = Agent(llm, vault, self.cfg["models"], tools, self._approve,
                           self.cfg.get("embed_model"), auto_agent=self.cfg.get("auto_agent", True),
                           approve_many=self._approve_many, mcp=self.mcp)
        self.agent.label = lambda ref: self.calendar.label(ref) if self.calendar else None
        self.agent.undo_items = lambda: ((self.calendar.undo if self.calendar else [])  # task 82
                                         + (self.files.undo if self.files else []))     # task 84
        try:                                   # old long memories -> short notes (instant)
            self.agent.split_long_memories()
        except Exception as e:
            print("Memory tidy-up skipped:", type(e).__name__)
        threading.Thread(target=self._warmup, daemon=True).start()
        self.embed_notes()
        self.start_periodic()
        if self.activity_on():
            self.start_activity()

    def recover(self, words, new_pin: str, repeat: str | None = None) -> None:
        """Forgot the PIN (task 6b-2a): the 24 words open the vault and set `new_pin`.
        Raises BadRecoveryCode (typo: the caller does not count it as a wrong try) or
        WrongRecoveryCode (counts like a wrong PIN). The words are never stored or logged."""
        if len(new_pin) < 4:
            raise ValueError("Use a PIN of at least 4 characters.")
        if repeat not in (None, "", new_pin):
            raise ValueError("The two PINs don't match.")
        if not os.path.exists(self.vault_path):
            raise ValueError("There is no vault on this key yet.")
        if not isinstance(words, (str, list)):
            words = ""
        vault = Vault.open_with_recovery(self.vault_path, words, new_pin)
        self.pin_ok()                          # the right words reset the wrong-PIN counter
        try:
            self.unlock(new_pin, None, opened=vault)
        except RuntimeError as e:              # e.g. Ollama not running: the new PIN is set anyway
            raise RuntimeError(f"Your new PIN is set, but Enclave couldn't start: {e}")

    def edit_memory(self, data) -> tuple[int, dict]:
        """Task 57: change the text of one fact or note. The vault re-encrypts it under the
        same id; the old search embedding is dropped and rebuilt in the background."""
        try:
            item_id = int(data.get("id"))
            text = str(data.get("text", "")).strip()
        except (TypeError, ValueError):
            return 400, {"error": "Bad request."}
        if not text:
            return 400, {"error": "Empty text. Use Forget to remove a memory."}
        if len(text) > 2000:
            return 400, {"error": "That's too long for one memory."}
        try:
            # items() only decrypts facts and notes, so other kinds (chats, logs...) count as unknown
            if not any(m.id == item_id for m in self.vault.items(("fact", "note"))):
                return 404, {"error": "That memory doesn't exist any more."}
            self.vault.update(item_id, text)
        except Exception:                          # locked in the meantime
            return 409, {"error": "Locked."}
        if self.agent and self.agent.embed_model:
            self.embed_notes()                     # make the new text searchable again
        return 200, {"ok": True, "id": item_id, "text": text}

    def embed_notes(self):
        """Add search embeddings to notes saved without one, in the background
        (a long "remember this" is saved instantly; this makes it searchable)."""
        agent = self.agent

        def work():
            try:
                agent.embed_pending()
            except Exception:
                pass                           # locked meanwhile: done on next unlock
        threading.Thread(target=work, daemon=True).start()

    def tidy_notes(self):
        """Background: rewrite memories that hold several sentences (a pasted paragraph)
        as one fact per sentence, with the laptop's own model (never the cloud). Runs only
        while Enclave is idle; a chat, "Do it", engine switch or Lock stops it at once and
        it carries on later. A rewrite that would lose a name or number is not saved."""
        if self.tidy_running or self.agent is None:
            return
        self.tidy_running = True

        def tick(_piece):
            if self.chat_waiting.is_set():
                raise TidyPaused()

        def work():
            done = 0
            try:
                while True:
                    agent, llm = self.agent, self.key_llm
                    if agent is None or llm is None or self.vault is None:
                        return
                    try:
                        todo = [m for m in agent.vault.items()
                                if m.id not in self.tidy_failed and needs_tidy(m.text)]
                    except Exception:
                        return                         # locked meanwhile
                    if not todo:
                        return
                    if not self.busy.acquire(timeout=5):
                        continue                       # a chat is running: try again shortly
                    self.chat_waiting.clear()
                    self.tidying = True
                    m, paused = todo[0], False
                    try:
                        model = self.key_models.get("fast") or self.cfg["models"].get("fast")
                        n = agent.tidy_one(llm, model, m, on_token=tick)
                        if not n:                      # unchanged or forgotten: don't retry
                            self.tidy_failed.add(m.id)
                        else:
                            done += 1
                    except TidyPaused:
                        paused = True
                    except Exception as e:
                        print("Memory tidy-up skipped one note:", type(e).__name__)
                        self.tidy_failed.add(m.id)
                    finally:
                        self.tidying = False
                        self.busy.release()
                    if paused:
                        time.sleep(3)                  # let the chat take `busy` first
            finally:
                self.tidy_running = False
                if done and self.agent is not None:
                    self.embed_notes()                 # make the new sentences searchable
        threading.Thread(target=work, daemon=True).start()

    def model_in_memory(self) -> bool:
        """Is the laptop model already loaded (Enclave kept running with the window closed)?"""
        model = (self.cfg.get("models") or {}).get("fast")
        loaded = getattr(self.key_llm or self.llm, "loaded", None)
        if not model or not callable(loaded):
            return False
        tag = lambda n: n if ":" in n else n + ":latest"
        return tag(model) in {tag(n) for n in loaded() if n}

    def _warmup(self):
        warm = self.model_in_memory()
        if warm:              # reopened while Enclave ran in the background: open the chat now,
            self.warming = True                # the check runs behind it and a message waits for it
            self.chat_ready = True
        with self.busy:
            t0 = time.perf_counter()
            try:
                try:  # health files dropped in data/inbox/ -> encrypted day summaries
                    health.import_inbox(os.path.join(self.home, "inbox"), self.vault)
                except Exception:
                    pass  # a bad file must never block unlocking; it stays in the inbox
                if not warm:
                    self.agent.warmup()
                self.check()     # after the import, so it sees last night's sleep
            finally:
                self.warming = False
                if not warm:
                    self.warmup_secs = round(time.perf_counter() - t0, 1)
                self.ready = True
        self.tidy_notes()

    def check(self, keep_on_error: bool = False):
        """Proactive check (health + today's calendar). Never stops the unlock.
        First the standing rules the user saved run (task 7b: their own stored action
        only, at most once a day); then the list of suggestions is replaced. Ideas
        themselves never run a tool."""
        self.run_rules()
        # task 78: background work never uses the cloud, so the idea wording (which can
        # hold sleep numbers) always goes to the laptop model. No laptop model -> word()
        # keeps the plain fact.
        model = self.key_models.get("fast") or (
            self.cfg["models"].get("fast") if getattr(self, "engine", "key") == "key" else None)
        try:
            new = run_check(self.vault, self.calendar, self.key_llm, model,
                            files_root=self.files_root,
                            activity=self.activity_snapshot(),
                            weather=self.weather_hours(),
                            mail_on="mail_draft" in getattr(self.agent, "tools", {}),
                            short_sleep_h=self.short_sleep_h(), early_hour=self.early_hour())
            done = {s.get("id"): s for s in self.suggestions if s.get("done")}
            for s in new:                      # same idea as last round (task 27): stays done
                if s.get("id") in done:
                    s["done"] = done[s["id"]]["done"]
                    for k in ("undo", "undo_kind"):
                        if done[s["id"]].get(k):
                            s[k] = done[s["id"]][k]
            ids = {s.get("id") for s in new}  # task 68: a done move that can still be undone
            undo = {m["ref"] for m in getattr(self.calendar, "undo", None) or []}
            new += [s for s in done.values() if s.get("id") not in ids and s.get("undo") in undo]
            self.suggestions = new
        except Exception as e:
            print("Proactive check skipped:", type(e).__name__)
            if not keep_on_error:
                self.suggestions = []
        self.ideas_rev += 1                   # the window reloads its ideas on the next ping

    def run_rules(self):
        """Run matching standing rules (task 7b). A failure never stops the check."""
        if self.vault is None or self.calendar is None:
            return
        try:
            # same clock as the check (proactive._now), so a demo or a test can pin it
            rules.run_rules(self.vault, self.calendar, self.calendar.tools(), proactive._now())
        except Exception as e:
            print("Standing rules skipped:", type(e).__name__)

    def done_for_you(self) -> list[dict]:
        """Today's rule runs for the window: what Enclave did without asking."""
        try:
            runs = rules.runs_on(self.vault, proactive._now().date())
        except Exception:
            return []
        return [{**{k: r.get(k) for k in ("rule_id", "rule", "at", "tool", "result", "ok")},
                 "line": rules.run_line(r)} for r in runs]

    def check_soon(self, wait_secs: float = 120) -> threading.Thread:
        """Run the proactive check once in the background, as soon as `busy` is free
        (e.g. after the phone sent new health data, task 52). Never runs a tool."""
        def work():
            if not self.busy.acquire(timeout=wait_secs):
                return                        # a very long answer: the periodic check catches up
            self.checking = True
            try:
                if self.vault is not None and not self.stopping:
                    self.check(keep_on_error=True)
            finally:
                self.checking = False
                self.busy.release()
        t = threading.Thread(target=work, daemon=True)
        t.start()
        return t

    # ---- periodic check (task 8): keeps suggestions fresh during the day
    def start_periodic(self, interval_secs: float | None = None) -> None:
        """Re-run the proactive check every `check_minutes` (config, default 20) while
        unlocked. 0 turns it off. Each unlock gets its own stop flag, so an old thread
        from before a lock can never run again."""
        if interval_secs is None:
            try:
                interval_secs = float(self.check_minutes()) * 60
            except (TypeError, ValueError):
                interval_secs = 20 * 60
        self.stop_periodic()
        if interval_secs <= 0:
            return
        self.check_stop = threading.Event()
        threading.Thread(target=self._periodic, args=(self.check_stop, interval_secs),
                         daemon=True).start()

    def stop_periodic(self) -> None:
        if self.check_stop is not None:
            self.check_stop.set()
            self.check_stop = None

    def _periodic(self, stop: threading.Event, interval_secs: float) -> None:
        while not stop.wait(interval_secs):            # wait() returns True once stop is set
            if not self.busy.acquire(blocking=False):
                continue                               # a chat or the warmup is running: skip this round
            self.checking = True
            try:
                if stop.is_set() or self.vault is None:
                    return
                self.check(keep_on_error=True)         # a failed round keeps the old suggestions
            finally:
                self.checking = False
                self.busy.release()

    def want_busy(self, timeout: float) -> bool:
        """Take `busy` for a user action; a background memory tidy-up gives way at once."""
        if self.tidying:
            self.chat_waiting.set()
            timeout = max(timeout, 5)
        return self.busy.acquire(timeout=timeout)

    def take_busy(self) -> bool:
        """For chat / "Do it": take `busy` without waiting, except while a periodic round
        holds it (one short model call); then wait for it instead of refusing the message."""
        if self.busy.acquire(blocking=False):
            return True
        if self.tidying:                     # background memory tidy-up: it stops right away
            self.chat_waiting.set()
            return self.busy.acquire(timeout=CHECK_WAIT)
        if self.warming:                     # the unlock check: a few short model calls
            return self.busy.acquire(timeout=120)
        if self.checking:
            return self.busy.acquire(timeout=CHECK_WAIT)
        return False

    # ---- approvals (called from the chat worker thread)
    def _approve(self, tool: str, args: dict) -> bool:
        # "Do it" on an idea card already is the user's OK for exactly that call, so it
        # isn't asked twice. Sensitive tools (never_auto: delete, pay, send, alarms, locks)
        # still get the approval card (and the PIN, if that option is on).
        self._timed_out(False)
        pre, self.preapproved = self.preapproved, None
        t = self.agent.tools.get(tool) if self.agent else None
        if pre is not None and pre == (tool, args) and t is not None and not t.never_auto:
            return True
        q = self.events
        if q is None:
            return False
        aid = uuid.uuid4().hex
        needs_pin = self.tool_needs_pin(tool)
        slot = {"event": threading.Event(), "ok": False, "pin": needs_pin}
        self.pending[aid] = slot
        ev = {"type": "approve", "id": aid, "tool": tool, "args": args, "pin": needs_pin}
        ref = args.get("title_or_id") if isinstance(args, dict) else None
        if ref and self.calendar is not None:     # show the event's name, not its id
            label = self.calendar.label(ref)
            if label:
                ev["label"] = label
        where = self.calendar.where(tool, args) if self.calendar is not None else None
        if where:                                 # task 80: "Only on your key" / Google
            ev["where"] = where
        q.put(ev)
        self._wait_card(aid, slot, q)
        return slot["ok"]

    def _approve_many(self, calls: list[tuple[str, dict]]) -> list[bool]:
        """Several changes on one Allow card (task 48): one tick box each. Returns one
        True/False per change. A ticked change whose kind the user protects with the PIN
        (e.g. a delete) makes Allow ask for the PIN, same as a single card."""
        self.preapproved = None                  # a "Do it" OK covers one call, never a list
        self._timed_out(False)
        q = self.events
        if q is None:
            return [False] * len(calls)
        aid = uuid.uuid4().hex
        pins = [self.tool_needs_pin(tool) for tool, _ in calls]
        slot = {"event": threading.Event(), "ok": False, "pin": False, "pins": pins,
                "picks": [False] * len(calls)}
        self.pending[aid] = slot
        items = []
        for (tool, args), pin in zip(calls, pins):
            item = {"tool": tool, "args": args, "pin": pin}
            ref = args.get("title_or_id")
            if ref and self.calendar is not None:
                label = self.calendar.label(ref)
                if label:
                    item["label"] = label
            where = self.calendar.where(tool, args) if self.calendar is not None else None
            if where:
                item["where"] = where
            items.append(item)
        q.put({"type": "approve", "id": aid, "items": items, "pin": any(pins)})
        self._wait_card(aid, slot, q)
        return list(slot["picks"]) if slot["ok"] else [False] * len(calls)

    def _timed_out(self, yes: bool) -> None:
        """Tell the agent whether the last Allow card timed out, so its Agent log entry
        says "timed-out" instead of "refused" (task 79)."""
        if self.agent is not None:
            self.agent.timed_out = yes

    def _wait_card(self, aid: str, slot: dict, q) -> None:
        """Wait for Allow / Don't allow. After APPROVE_TIMEOUT seconds the card counts as
        Don't allow (slot["ok"] stays False, nothing runs) and the window is told, so it can
        grey the card instead of leaving live buttons on screen (task 79)."""
        answered = slot["event"].wait(timeout=APPROVE_TIMEOUT)
        self.pending.pop(aid, None)
        if answered or slot["event"].is_set():   # an answer that came in at the last moment
            return
        slot["ok"] = False
        self.expired = (self.expired + [aid])[-50:]
        self._timed_out(True)
        q.put({"type": "approve_expired", "id": aid})

    @staticmethod
    def ticked(slot: dict, picks) -> list[bool] | None:
        """The tick boxes sent for a list card -> one bool per change (None = bad input)."""
        n = len(slot["pins"])
        if not isinstance(picks, list) or not all(isinstance(i, int) and not isinstance(i, bool)
                                                  for i in picks):
            return None
        return [i in picks for i in range(n)]

    def answer(self, aid: str, ok: bool, picks: list[bool] | None = None) -> bool:
        slot = self.pending.get(aid)
        if not slot:
            return False
        if picks is not None:
            slot["picks"] = picks
        slot["ok"] = bool(ok)
        slot["event"].set()
        return True

    def deny_all(self):
        for slot in list(self.pending.values()):
            slot["ok"] = False
            slot["event"].set()

    CALENDAR_CHANGES = ("add_event", "add_events", "move_event", "change_event", "delete_event")

    @staticmethod
    def _changed_calendar(actions) -> bool:
        return any(a.get("tool") in App.CALENDAR_CHANGES
                   and not str(a.get("result", "")).startswith((DECLINED, "Error"))
                   for a in actions or [])

    # ---- Stop (task 71): cut a running chat or agent turn short
    def stop_chat(self) -> bool:
        """The Stop button. Only a chat turn can be stopped (not "Do it" or Move back).
        The worker sees it between streamed pieces and before every tool call; a waiting
        Allow card counts as Don't allow. A tool that is already running finishes."""
        if not self.chat_running or self.agent is None:
            return False
        self.agent.stop.set()
        self.deny_all()
        return True

    # ---- chat: runs in a worker, streams events into a queue
    chat_running = False                      # True while start_chat's worker runs

    def start_chat(self, text: str, force_agent: bool) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        self.events = q
        self.agent.stop.clear()
        self.chat_running = True

        def work():
            try:
                stats = getattr(self.llm, "stats", None)
                if stats is not None:
                    stats.clear()
                t0 = time.perf_counter()
                first: list[float] = []
                where = self.engine_label()           # which engine answers this message
                run = {"start": None, "last": None, "words": 0}   # the visible answer only

                def tok(piece):
                    now = time.perf_counter() - t0
                    if not first:
                        first.append(now)
                    if run["start"] is None:
                        run["start"] = now
                    run["last"], run["words"] = now, run["words"] + len(piece.split())
                    q.put({"type": "token", "text": piece})

                def reset():                         # tool call after all: that text is gone
                    run.update(start=None, last=None, words=0)
                    q.put({"type": "reset"})

                saved = self.agent.auto_agent
                if force_agent:
                    self.agent.auto_agent = False
                fallback = None
                try:
                    turns = len(self.agent.history)
                    try:
                        out = self.agent.ask(text, None, on_token=tok, on_reset=reset)
                    except CLOUD_ERRORS as e:
                        if self.engine != "cloud":
                            raise
                        # K3: cloud failed (network, 429/500, silent too long). Back to the
                        # laptop and answer the same message there - once, never a retry loop.
                        print("Cloud boost failed:", type(e).__name__)
                        if run["start"] is not None:
                            reset()
                        self._use_engine("key")
                        where = self.engine_label()
                        done = list(self.agent.changed)
                        if done:
                            # something was already done in this turn: asking again could
                            # do it twice. Stop here and say what happened.
                            names = ", ".join(dict.fromkeys(a["tool"] for a in done))
                            fallback = (f"Cloud boost stopped after doing: {names}. Switched "
                                        "to the laptop — check before asking again.")
                            q.put({"type": "engine", "engine": "key", "note": fallback})
                            self.agent.history.append({"role": "assistant", "content": fallback})
                            out = {"reply": fallback, "mode": "agent", "actions": done,
                                   "streamed": False}
                        else:
                            del self.agent.history[turns:]    # forget the half-done turn
                            fallback = CLOUD_FALLBACK_NOTE
                            q.put({"type": "engine", "engine": "key", "note": fallback})
                            out = self.agent.ask(text, None, on_token=tok, on_reset=reset)
                finally:
                    self.agent.auto_agent = saved
                secs = round(time.perf_counter() - t0, 1)
                first_s = round(first[0], 1) if first else None
                try:
                    self._save_chat(text, out, secs, first_s)
                except Exception as e:     # saving history must never lose the answer
                    print("Couldn't save the conversation:", type(e).__name__)
                recheck = self._changed_calendar(out["actions"])
                self.checking = True                   # a new message waits for these short steps
                q.put({"type": "done", "reply": out["reply"], "streamed": bool(out.get("streamed")),
                       "mode": out.get("mode"), "actions": out["actions"],
                       "secs": secs, "first": first_s, "chat_id": self.chat_id,
                       "wps": words_per_sec(run["words"], run["start"], run["last"]),
                       "engine": where, "fallback": fallback,
                       "stopped": bool(out.get("stopped"))})
                if out.get("stopped"):                 # Stop: no extra model calls after it
                    if recheck:
                        self.check(keep_on_error=True)
                        q.put({"type": "ideas"})
                    return
                if out.get("saved_notes"):
                    self.embed_notes()
                    self.tidy_notes()
                try:                                   # save lasting facts from this message
                    learned = self.agent.learn(text, out["actions"])
                except Exception as e:
                    learned = []
                    print("Memory step skipped:", type(e).__name__)
                if learned:
                    q.put({"type": "learned", "facts": learned})
                if recheck:
                    # look at the new calendar right away (e.g. hard intervals added the day
                    # after a hard run) instead of waiting for the next periodic round
                    self.check(keep_on_error=True)
                    q.put({"type": "ideas"})
            except Exception as e:  # report instead of crashing the window
                q.put({"type": "error", "message": str(e)})
            finally:
                self.chat_running = False
                self.agent.stop.clear()
                self.checking = False
                self.events = None
                self.busy.release()
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        return q

    # ---- lock (window and engine stay open; PIN screen again)
    # ---- laptop activity (task 36): app minutes, breaks, Wi-Fi place; only while unlocked
    def activity_on(self) -> bool:
        return self.vault is not None and self.vault.get_setting("activity") == "1"

    def _probe(self):
        if self.probe is None:
            self.probe = act.default_probe()
        return self.probe

    BREAK_RANGE = (20, 240)   # minutes of work before a break idea, when set from chat

    def set_activity(self, on=None, break_minutes=None) -> str:
        """Part of the proactive agent, not a setting: the "This laptop" idea card turns it
        on, and chat changes it ("remind me every hour", "stop noticing my breaks")."""
        said = ""
        if break_minutes is not None:
            lo, hi = self.BREAK_RANGE
            m = max(lo, min(hi, int(break_minutes)))
            self.vault.set_setting("break_minutes", str(m))
            said = f"I'll suggest a break after {m} minutes of work. "
            if on is None:
                on = True if not self.activity_on() else None
        if on is None:
            return said.strip() or "Nothing changed."
        on = on if isinstance(on, bool) else str(on).lower() in ("1", "true", "yes", "on")
        if on and self.activity_on():
            return (said or "Laptop activity is already on. ").strip()
        self.vault.set_setting("activity", "1" if on else "0")
        if on:
            self.start_activity()
            return (said + "Laptop activity is on. Enclave counts app minutes and breaks while "
                    "it's unlocked, kept encrypted on your key.")
        self.stop_activity()
        self.save_activity()
        self.tracker = None
        return said + "Laptop activity is off. I won't suggest breaks."

    def activity_today(self, days=1) -> str:
        """Read-only tool: laptop activity plus the Wi-Fi line (where_am_i folded in, task 26b)."""
        text = act.describe(self.vault, self.tracker, dt.datetime.now(), days,
                            probe=self._probe(), unlocked_at=self.unlocked_at)
        try:
            wifi = self.where_am_i()
        except Exception as e:                 # a Wi-Fi hiccup must not hide the activity part
            wifi = f"Wi-Fi: couldn't read it ({type(e).__name__})."
        return text + "\n" + wifi

    def where_am_i(self) -> str:
        _, cfg = act.load_cfg(self.vault)
        return act.where_am_i(self._probe(), cfg.get("places"))

    def name_this_place(self, label: str) -> str:
        label = act.clean_label(label)
        if label is None:
            return "Error: no name given. Ask the user what to call this Wi-Fi network."
        probe = self._probe()
        wifi = probe.wifi_name()
        if not wifi:
            if probe.wifi_blocked():
                return "Error: couldn't save it. " + act.WIFI_BLOCKED_HELP
            return "Error: this laptop isn't on Wi-Fi right now (or Enclave can't read it here)."
        _, cfg = act.load_cfg(self.vault)
        cfg.setdefault("places", {})[wifi] = label
        act.save_cfg(self.vault, cfg)
        if self.tracker is not None:
            self.tracker.places = dict(cfg["places"])
        return f"This Wi-Fi network is now '{label}'."

    def start_activity(self, interval_secs: float = 60.0) -> None:
        self.stop_activity()
        _, cfg = act.load_cfg(self.vault)
        self.tracker = act.Tracker(self._probe(), cfg.get("places"), interval_secs / 60.0)
        days = act.load_days(self.vault)
        today = days.get(dt.date.today().isoformat())
        self.tracker.load(today[1] if today else None)
        self.activity_stop = threading.Event()
        threading.Thread(target=self._activity_loop, args=(self.activity_stop, interval_secs),
                         daemon=True).start()

    def stop_activity(self) -> None:
        if self.activity_stop is not None:
            self.activity_stop.set()
            self.activity_stop = None

    def save_activity(self) -> None:
        if self.tracker is not None and self.vault is not None and self.tracker.day is not None:
            try:
                act.save_day(self.vault, self.tracker.summary())
            except Exception as e:
                print("Activity not saved:", type(e).__name__)

    def _activity_loop(self, stop: threading.Event, interval_secs: float) -> None:
        n = 0
        while not stop.wait(interval_secs):
            tr = self.tracker
            if tr is None or self.vault is None:
                return
            finished = tr.sample(dt.datetime.now())
            n += 1
            if finished or n % 10 == 0:                # save every ~10 min and at midnight
                if self.busy.acquire(timeout=5):
                    try:
                        if not stop.is_set() and self.vault is not None:
                            if finished:
                                act.save_day(self.vault, finished)
                            self.save_activity()
                    finally:
                        self.busy.release()

    def activity_snapshot(self) -> dict | None:
        """What the proactive check sees. None when the vault is locked."""
        if self.vault is None:
            return None
        setting = self.vault.get_setting("activity")
        snap = {"enabled": setting == "1", "declined": setting == "0",
                "supported": bool(getattr(self._probe(), "supported", False)),
                "break_after": self.break_minutes()}
        if snap["enabled"] and self.tracker is not None:
            now = dt.datetime.now()
            snap["streak"] = self.tracker.streak(now)
            snap["today"] = self.tracker.summary() if self.tracker.day == now.date() else None
        return snap

    def end_phone(self) -> None:
        """Task 53: close the phone's LAN socket and forget every phone token. Lock, a closed
        window, Quit, Eject and unplugging the key all call this. Safe to call twice."""
        self.phone_link.stop()
        self.phone.end()

    def lock(self):
        self.phone_link.stop()                # task 50a: lock closes the LAN socket
        self.stop_periodic()
        self.stop_activity()
        self.deny_all()                       # a chat waiting on approval ends and frees `busy`
        self.chat_waiting.set()               # a running memory tidy-up stops and frees `busy`
        with self.busy:
            self.tidy_failed = set()
            if self.vault:
                self.save_activity()          # today's minutes, encrypted, before closing
                self.vault.close()
            self.tracker = None
            self.unlocked_at = None
            self.vault = None
            self.agent = None                 # drops the conversation history from memory
            if getattr(self, "mcp", None):    # task 23b: MCP servers stop with the lock
                self.mcp.close()
                self.mcp = None
            self.llm = None
            self.key_llm, self.engine = None, "key"
            self.cloud_real_ok = False        # ask again after the next unlock (task 46)
            if self.key_models:                # leave the config on the laptop model
                self.cfg["models"].update(self.key_models)
            self.calendar = None
            self.files = None                 # task 84: old file versions go with the lock
            self.suggestions = []
            self.dismissed = set()
            self.forecast = weather.Forecast()
            self.phone.end()                  # task 49a: lock ends every phone session
            self.chat_id, self.chat_msgs = None, []
            self.chat_cache = {}
            self.ready = False
            self.chat_ready = False
            self.warmup_secs = None

    # ---- saved conversations (encrypted in the vault as kind "chat"; never used for recall)
    def _save_chat(self, user: str, out: dict, secs: float, first):
        self.chat_msgs.append({"role": "user", "content": user})
        self.chat_msgs.append({"role": "assistant", "content": out["reply"], "mode": out.get("mode"),
                               "actions": out["actions"], "secs": secs, "first": first})
        title = next((m["content"] for m in self.chat_msgs if m["role"] == "user"), "New chat")
        title = " ".join(title.split())
        doc = json.dumps({"title": title[:60] + ("…" if len(title) > 60 else ""),
                          "updated": time.time(), "messages": self.chat_msgs})
        if self.chat_id is None or not self.vault.update(self.chat_id, doc):
            self.chat_id = self.vault.add(doc, kind="chat")
        self.chat_cache[self.chat_id] = json.loads(doc)

    def list_chats(self) -> list[dict]:
        cache = {}
        for m in self.vault.all("chat"):
            try:
                d = json.loads(m.text)
            except json.JSONDecodeError:
                continue
            d.setdefault("updated", m.created)
            cache[m.id] = d
        self.chat_cache = cache
        return self.cached_chats()

    def cached_chats(self) -> list[dict]:
        """The chat list without touching the vault (works while busy answering)."""
        out = [{"id": i, "title": d.get("title") or "Chat", "updated": d.get("updated", 0)}
               for i, d in list(self.chat_cache.items())]
        out.sort(key=lambda c: c["updated"], reverse=True)
        return out

    def view_chat(self, chat_id: int) -> list[dict] | None:
        """Read-only look at a saved chat; doesn't switch the conversation Enclave is in."""
        d = self.chat_cache.get(chat_id)
        return None if d is None else list(d.get("messages", []))

    def _chat_doc(self, chat_id: int) -> dict | None:
        for m in self.vault.all("chat"):
            if m.id == chat_id:
                return json.loads(m.text)
        return None

    def open_chat(self, chat_id: int) -> list[dict] | None:
        d = self._chat_doc(chat_id)
        if d is None:
            return None
        self.chat_id, self.chat_msgs = chat_id, list(d.get("messages", []))
        self.agent.history = [{"role": m["role"], "content": m["content"]} for m in self.chat_msgs]
        return self.chat_msgs

    def delete_chat(self, chat_id: int) -> bool:
        if self._chat_doc(chat_id) is None:       # only conversations, never memories
            return False
        self.chat_cache.pop(chat_id, None)
        if chat_id == self.chat_id:
            self.chat_id, self.chat_msgs = None, []
            self.agent.history.clear()
        return self.vault.delete(chat_id)

    # ---- "Do it" on a suggestion (task 4e)
    def find_suggestion(self, data: dict) -> dict | None:
        """Pick a suggestion the proactive check made, by "id" or "index".
        Only the tool call stored in self.suggestions can ever run."""
        shown = self.shown_ideas()
        if "id" in data:
            return next((s for s in shown if s.get("id") == str(data["id"])), None)
        try:
            i = int(data.get("index", -1))
        except (TypeError, ValueError):
            return None
        return shown[i] if 0 <= i < len(shown) else None

    def shown_ideas(self) -> list[dict]:
        """The ideas minus the ones dismissed this session (task 27)."""
        return [s for s in self.suggestions if s.get("id") not in self.dismissed]

    def api_dismiss(self, data: dict):
        """Dismiss on an idea: it stays hidden until lock, also after a window refresh.
        Nothing is deleted and nothing runs."""
        if not self.vault:
            return 409, {"error": "Locked."}
        sid = str(data.get("id", "")).strip()
        if not sid or len(sid) > 40:
            return 400, {"error": "Missing idea id."}
        self.dismissed.add(sid)
        return 200, {"ok": True}

    def start_suggestion(self, s: dict) -> queue.Queue:
        """Run a suggestion's ready tool call in a worker, like a chat turn.
        It goes through Agent._run, so changing tools still ask App._approve first."""
        q: queue.Queue = queue.Queue()
        self.events = q

        def work():
            try:
                call = s["tool"]
                args = dict(call.get("arguments") or {})
                self.preapproved = (call["name"], dict(args))
                before = list(getattr(self.calendar, "undo", None) or [])
                try:
                    result = self.agent._run({"name": call["name"], "arguments": args})
                finally:
                    self.preapproved = None
                ok = not result.startswith((DECLINED, "Error", "Unknown tool"))
                tool = self.agent.tools.get(call["name"])
                changes = bool(tool and tool.needs_approval)
                if ok and changes:
                    s["done"] = result[:200]  # don't offer "Do it" twice; short summary is enough
                if ok:
                    self._note_undo(s, call["name"], before)  # tasks 68/76: Move/Swap back
                # read-only tools (e.g. read_file for the notes reminder) can be run again,
                # and the window shows their full result
                # task 35: a new follow-up note opens in the window right after it is made
                ev = {"type": "done", "id": s.get("id"), "ok": ok, "result": result,
                      "read_only": not changes}
                if ok and call["name"] == "new_note":
                    ev["show"] = True
                q.put(ev)
            except Exception as e:
                q.put({"type": "error", "message": str(e)})
            finally:
                self.events = None
                self.busy.release()
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        return q

    # ---- "Move back" on an idea that moved a meeting (task 68), "Swap back" (task 76)
    def _note_undo(self, s: dict, name: str, before: list):
        """After an idea's tool call worked: remember which change it made, so the idea can
        offer the way back. Only the event id is kept, on the server, memory only."""
        undo = getattr(self.calendar, "undo", None) or []
        if name in ("move_event", "change_event") and undo and undo[-1] not in before:
            s["undo"] = undo[-1]["ref"]
            if undo[-1].get("kind") == "change":
                s["undo_kind"] = "change"
            else:
                s.pop("undo_kind", None)

    def ideas_for_window(self) -> list[dict]:
        """shown_ideas() plus, on a done move, "move_back" (the button's line) or
        "move_back_taken" (why there is no button). Copies: self.suggestions is not changed."""
        out = []
        pair = self.do_both_pair()               # task 74: the top one of the two gets Do both
        for s in self.shown_ideas():
            if pair and s is pair[0]:
                s = dict(s, do_both=self.do_both_line(pair))
            ref = s.get("undo") if self.calendar is not None else None
            swap = s.get("undo_kind") == "change"
            back = proactive.move_back(self.calendar, ref) if ref and not swap else None
            undo = proactive.swap_back(self.calendar, ref) if ref and swap else None
            s = {k: v for k, v in s.items() if k not in ("undo", "undo_kind")}  # ids stay here
            if undo:
                s["swap_back"] = undo["line"]
            if back:
                if "line" in back:
                    s["move_back"] = back["line"]
                else:
                    s["move_back_taken"] = back["taken"]
            out.append(s)
        return out

    def api_move_back(self, data: dict):
        """Move a meeting back to where it was before an idea moved it. An undo is a new change,
        so it always gets the Allow card (no "Do it is the OK" shortcut); delete never offered."""
        if not self.agent or not self.vault or not self.ready or self.calendar is None:
            return 409, {"error": "Locked."}
        s = self.find_suggestion(data)
        if s is None:
            return 404, {"error": "That suggestion is gone."}
        back = proactive.move_back(self.calendar, s["undo"]) \
            if s.get("undo") and s.get("undo_kind") != "change" else None
        if back is None:
            return 409, {"error": "Nothing to move back."}
        if "taken" in back:
            return 409, {"error": back["taken"]}
        return self._run_undo(s, "move_event", {"title_or_id": back["ref"],
                                                "new_start": back["new_start"]})

    def api_swap_back(self, data: dict):
        """Task 76: put back the title and length an idea changed (the recovery swap). Same
        rules as Move back: always the Allow card, a new Agent log entry, never a delete."""
        if not self.agent or not self.vault or not self.ready or self.calendar is None:
            return 409, {"error": "Locked."}
        s = self.find_suggestion(data)
        if s is None:
            return 404, {"error": "That suggestion is gone."}
        back = proactive.swap_back(self.calendar, s["undo"]) \
            if s.get("undo") and s.get("undo_kind") == "change" else None
        if back is None:
            return 409, {"error": "Nothing to swap back."}
        return self._run_undo(s, "change_event", back["arguments"])

    # ---- "Undo" in Settings -> Agent log (task 82), for moves/changes made from chat too
    def _log_undo(self, entry: dict) -> dict | None:
        """The way back for one Agent log entry: {"line", "name", "arguments"}, {"taken"}, or
        None (no undo item linked, event gone, changed again, or locked). Read only."""
        cal, agent = self.calendar, self.agent
        if agent is None or entry.get("outcome") != "allowed":
            return None
        item = agent.undo_links.get(entry.get("id"))
        if item is None:
            return None
        if item.get("kind") == "file":            # task 84: put back an approved file write
            if entry.get("tool") != "write_file" or self.files is None:
                return None
            back = self.files.undo_back(item)
            return back and ({"line": back["line"], "name": "write_file",
                              "arguments": back["arguments"]} if "line" in back else back)
        if cal is None or not any(m is item for m in cal.undo):
            return None
        kind = "change_event" if item.get("kind") == "change" else "move_event"
        if entry.get("tool") != kind:
            return None
        if kind == "change_event":
            back = proactive.swap_back(cal, item["ref"])
            return back and {"line": back["line"], "name": kind, "arguments": back["arguments"]}
        new = item["new"]                         # still where Enclave put it?
        if not any(e["uid"] == item["ref"] and e["start"] == new
                   for e in proactive.events_between(cal, new.date(), new.date())):
            return None
        back = proactive.move_back(cal, item["ref"])
        if back is None or "taken" in back:
            return back
        return {"line": back["line"], "name": kind,
                "arguments": {"title_or_id": back["ref"], "new_start": back["new_start"]}}

    def agentlog_entries(self) -> list[dict]:
        """The Agent log for the window: each entry plus "undo" (the button's line) or
        "undo_taken" (why there is no button) when its change can still be put back."""
        out = []
        for e in action_log.entries(self.vault, ids=True):
            try:
                back = self._log_undo(e)
            except Exception:
                back = None
            if back and "line" in back:
                e["undo"] = back["line"]
            elif back:
                e["undo_taken"] = back["taken"]
            out.append(e)
        return out

    def api_log_undo(self, data: dict):
        """Put back one change from the Agent log. An undo is a new change: always the Allow
        card (never pre-approved), and it adds its own Agent log entry."""
        if not self.agent or not self.vault or not self.ready:
            return 409, {"error": "Locked."}
        eid = data.get("id")
        if not isinstance(eid, int) or isinstance(eid, bool):
            return 400, {"error": "Bad entry."}
        entry = next((e for e in action_log.entries(self.vault, ids=True) if e["id"] == eid), None)
        back = self._log_undo(entry) if entry else None
        if back is None:
            return 409, {"error": "Nothing to undo."}
        if "taken" in back:
            return 409, {"error": back["taken"]}
        return self._run_undo({"id": eid}, back["name"], back["arguments"])

    def _run_undo(self, s: dict, name: str, args: dict):
        """Run one undo call in a worker, like a chat turn, through Agent._run (Allow card)."""
        if not self.take_busy():
            return 409, {"error": "Still answering the last message."}
        q: queue.Queue = queue.Queue()
        self.events = q

        def work():
            try:
                self.preapproved = None          # never pre-approved: the Allow card must show
                result = self.agent._run({"name": name, "arguments": dict(args)})
                ok = not result.startswith((DECLINED, "Error", "Unknown tool"))
                if ok:
                    s.pop("undo", None)
                    s.pop("undo_kind", None)
                    s["done"] = result[:200]
                q.put({"type": "done", "id": s.get("id"), "ok": ok, "result": result,
                       "read_only": False})
            except Exception as e:
                q.put({"type": "error", "message": str(e)})
            finally:
                self.events = None
                self.busy.release()
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        return 200, q

    # ---- chat / "Do it" / approve, shared by the window and the phone (task 50b).
    # Each returns (status, answer); the answer is a queue of events to stream, or a dict.
    def api_chat(self, data: dict):
        text = str(data.get("text", "")).strip()
        if not self.agent or not (self.ready or self.chat_ready):
            return 409, {"error": "Still loading the model."}
        if not text:
            return 400, {"error": "Empty message."}
        if not self.take_busy():
            return 409, {"error": "Still answering the last message."}
        return 200, self.start_chat(text, bool(data.get("agent")))

    def api_do(self, data: dict):
        if not self.agent or not self.vault or not self.ready:
            return 409, {"error": "Locked."}
        if any(k in data for k in ("tool", "name", "arguments")):
            return 400, {"error": "Only suggestions Enclave made can run."}
        s = self.find_suggestion(data)
        if s is None:
            return 404, {"error": "That suggestion is gone."}
        if not s.get("tool"):
            return 400, {"error": "This suggestion has nothing to run."}
        if s.get("done"):
            return 409, {"error": "Already done."}
        if not self.take_busy():
            return 409, {"error": "Still answering the last message."}
        return 200, self.start_suggestion(s)

    # ---- "Do both" after a rough night (task 74): two ideas, one Allow card
    DO_BOTH = ("recovery", "short_sleep_tomorrow")

    def do_both_pair(self) -> list[dict] | None:
        """The recovery and early-meeting ideas, in the order they are shown, when both are
        shown, not done and have a tool call; otherwise None (no Do both button)."""
        pair = [s for s in self.shown_ideas()
                if s.get("kind") in self.DO_BOTH and s.get("tool") and not s.get("done")]
        return pair if sorted(s["kind"] for s in pair) == sorted(self.DO_BOTH) else None

    def do_both_line(self, pair: list[dict]) -> str:
        """The button's tooltip: the two changes in plain words, built in Python."""
        label = self.calendar.label if self.calendar is not None else None
        return " · ".join(action_log.summary(s["tool"]["name"], s["tool"].get("arguments") or {},
                                             label) for s in pair)

    def api_do_both(self, data: dict):
        """Laptop only. Runs the two ideas' own tool calls (never a tool sent by the window)
        through one Allow card. Two changes at once always ask: no "Do it is the OK" shortcut."""
        if not self.agent or not self.vault or not self.ready:
            return 409, {"error": "Locked."}
        if any(k in data for k in ("tool", "name", "arguments")):
            return 400, {"error": "Only suggestions Enclave made can run."}
        pair = self.do_both_pair()
        if pair is None:
            return 409, {"error": "Do both isn't offered now."}
        if str(data.get("id", "")) != pair[0]["id"]:
            return 404, {"error": "That suggestion is gone."}
        if not self.take_busy():
            return 409, {"error": "Still answering the last message."}
        q: queue.Queue = queue.Queue()
        self.events = q

        def work():
            try:
                self.preapproved = None          # never pre-approved: the Allow card must show
                self.agent.stop.clear()          # an old Stop must not cancel this
                calls = [(s["tool"]["name"], dict(s["tool"].get("arguments") or {})) for s in pair]
                picks = self._approve_many(calls)
                results = []
                for s, (name, args), pick in zip(pair, calls, picks):
                    before = list(getattr(self.calendar, "undo", None) or [])
                    # decided=pick: the answer from the card; _run still logs allowed/refused
                    result = self.agent._run({"name": name, "arguments": args}, decided=bool(pick))
                    ok = not result.startswith((DECLINED, "Error", "Unknown tool"))
                    if ok:
                        s["done"] = result[:200]
                    if ok:
                        self._note_undo(s, name, before)  # tasks 68/76: Move/Swap back still work
                    results.append({"id": s["id"], "ok": ok, "result": result[:200]})
                done = [r["result"] for r in results if r["ok"]]
                q.put({"type": "done", "id": pair[0]["id"], "ok": bool(done),
                       "result": " · ".join(done) if done else DECLINED,
                       "read_only": False, "both": results})
            except Exception as e:
                q.put({"type": "error", "message": str(e)})
            finally:
                self.events = None
                self.busy.release()
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        return 200, q

    def api_approve(self, data: dict):
        """Allow / Don't allow on an approval card. Sensitive actions need the PIN."""
        aid, allow = str(data.get("id", "")), bool(data.get("ok"))
        slot = self.pending.get(aid)
        if slot is None:
            if aid in self.expired:            # task 79: a late tap on a timed-out card
                return 410, {"error": EXPIRED_TEXT}
            return 404, {"ok": False}
        picks = None
        if "pins" in slot:                     # list card: which changes are ticked
            picks = self.ticked(slot, data.get("picks", [])) if allow else None
            if allow and picks is None:
                return 400, {"error": "picks must be a list of numbers."}
            allow = allow and any(picks)
            need_pin = allow and any(p and t for p, t in zip(slot["pins"], picks))
        else:
            need_pin = allow and slot.get("pin")
        if need_pin:                           # sensitive action: Allow needs the PIN
            good, status, err = self.verify_pin(data.get("pin"))
            if not good:
                if status == 429:              # locked out: the action is refused
                    self.answer(aid, False)
                return status, {"error": err}
        ok = self.answer(aid, allow, picks)
        return (200 if ok else 404), {"ok": ok}

    def api_phone_health(self, data: dict):
        """Task 52: "Send today's health" in the phone app. The body is the app's export
        ({"days": [...]}, the shape `health.parse_enclave_json` reads). The days go straight
        into the open vault (encrypted, nothing written to a file), then the check runs again
        so a new idea can show up in the window. Nothing is run: ideas still need "Do it"."""
        if not self.vault:
            return 409, {"error": "Enclave is locked - plug in your key."}
        if garmin_watch.is_payload(data):      # task 25c: the watch widget's days, via the phone
            try:
                days = garmin_watch.parse_payload(data)
            except garmin_watch.FormatError as e:          # e.g. a newer format: say why
                return 400, {"error": str(e)}
            health.store_days(self.vault, days, source=health.SRC_WATCH)
            self.check_soon()
            return 200, {"days": sorted(days)}
        try:
            days = health.parse_enclave_json(data)
        except ValueError:
            return 400, {"error": "Nothing to import: no dated day."}
        health.store_days(self.vault, days)
        self.check_soon()
        return 200, {"days": sorted(days)}

    def api_phone_calendar(self, data: dict):
        """Task 60: the paired phone sends its calendar (titles + times, yesterday .. 2 weeks).
        Stored encrypted in the vault, replacing the last copy; read-only for Enclave. The
        check runs again so ideas can plan around it. Nothing is changed anywhere."""
        if not self.vault or not self.calendar:
            return 409, {"error": "Enclave is locked - plug in your key."}
        try:
            events = phone_calendar.parse(data)
        except ValueError:
            return 400, {"error": "No events list."}
        phone_calendar.store(self.vault, events)
        self.calendar.phone = events
        self.phone_calendar_sent = dt.datetime.now()
        self.check_soon()
        return 200, {"events": len(events)}

    def api_story(self):
        """Task 67, "Why no idea?": the rough-night story step by step. Read only, built in
        plain Python (no model), nothing written to disk or logs."""
        if not self.vault or self.calendar is None:
            return 409, {"error": "Locked."}
        try:
            steps = proactive.story_steps(self.vault, self.calendar, proactive._now(),
                                          list(self.suggestions), set(self.dismissed),
                                          short_sleep_h=self.short_sleep_h(),
                                          early_hour=self.early_hour())
        except Exception:                      # locked in the meantime
            return 409, {"error": "Locked."}
        return 200, {"steps": steps}

    def api_ideas(self):
        if not self.vault:
            return 409, {"error": "Locked."}
        ideas = self.ideas_for_window()
        return 200, {"ready": self.ready, "suggestions": ideas,
                     "brief": self.morning_brief(ideas),
                     "done_for_you": self.done_for_you(),
                     "recovery_nudge": self.recovery_nudge()}

    def morning_brief(self, ideas: list[dict]) -> str | None:
        """Task 87: the grey line above the ideas, built fresh from the vault's health days
        and the ideas shown right now (so Do it / Dismiss change it at once). Memory only."""
        try:
            today = proactive._now().date()
            health = proactive.health_days(self.vault, today)
            return proactive.morning_brief(health, ideas, self._story_end(today))
        except Exception:                      # locked in the meantime, or odd health rows
            return None

    def _story_end(self, today) -> str | None:
        """Task 91: the newest move/change you allowed today, read from the Agent log in the
        vault (nothing new stored). The time before the move comes from the undo list in
        memory (agent.undo_links), so it is known only until lock."""
        try:
            entries = action_log.entries(self.vault, ids=True)
            olds = proactive.story_olds(getattr(self.agent, "undo_links", None))
            return proactive.story_end(entries, today, olds)
        except Exception:                      # an odd log row never breaks the brief
            return None

    # ---- shutdown
    def stop(self):
        if self.stopping:
            return
        self.stopping = True
        self.end_phone()                      # task 53: Quit / Eject / unplug end the phone link
        self.stop_periodic()
        self.deny_all()

        def later():
            time.sleep(0.3)
            if self.vault:
                with self.busy:
                    self.vault.close()
                    self.vault = None
            if self.server:
                self.server.shutdown()
        threading.Thread(target=later, daemon=True).start()

    def window_gone(self, why: str) -> bool:
        """The window was closed. Lock the vault; keep the engine and model loaded so the
        next open is instant (unless keep_running is off). True = Enclave is stopping."""
        if not self.keep_running:
            print(why + " - locking the vault.")
            self.stop()
            return True
        print(why + " - vault locked. Enclave keeps running; open it again with Start-Enclave.")
        if self.vault:
            try:
                self.lock()
            except Exception as e:
                print("Lock problem:", type(e).__name__)
        self.end_phone()                      # task 53: also when lock() failed or was locked
        close_window(self)                    # deletes the window's temporary profile
        self.browser, self.last_ping = None, None
        return False

    def show_window(self) -> str:
        """Open the window again (Start-Enclave.bat while Enclave is already running)."""
        if self.browser is not None and self.browser.poll() is None:
            return "already open"
        if not self.url:
            return "not ready"
        open_window(self, self.url)
        return "opened"

    def quit(self, eject: bool = False) -> None:
        """Quit Enclave for real (Settings). eject: start.ps1 then ejects the key safely."""
        self.exit_code = EJECT_EXIT if eject else 0
        self.stop()

    def watchdog(self):
        """Lock + quit only when the window is really closed or the key is unplugged.
        Being in another app for a long time is not a reason to lock."""
        home_seen = os.path.isdir(HOME)
        while not self.stopping:
            time.sleep(3)
            if os.path.isdir(HOME):
                home_seen = True
            elif home_seen:                   # data folder vanished: the key was unplugged
                print("Key removed - locking the vault.")
                self.stop()
                return
            if self.browser is not None:
                if self.browser.poll() is None:
                    continue
                if time.time() - self.browser_started < HANDOFF_SECS:
                    self.browser = None       # Edge handed off: fall back to the heartbeat
                    continue
                if self.window_gone("Window closed"):
                    return
                continue
            if self.last_ping and time.time() - self.last_ping > HEARTBEAT_TIMEOUT:
                if self.window_gone("Window gone"):
                    return


class Handler(BaseHTTPRequestHandler):
    app: App = None  # set in main()
    server_version = "Enclave"

    def log_message(self, *args):  # keep the console quiet
        pass

    # ---- helpers
    def _allowed_host(self) -> bool:
        return self.headers.get("Host") == self.app.host

    def _authed(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Enclave-Token", ""), self.app.token)

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _reply(self, code: int, out):
        """What App.api_* returned: a queue of events to stream, or a JSON answer."""
        return self._stream(out) if isinstance(out, queue.Queue) else self._json(code, out)

    def _stream(self, q: queue.Queue):
        """Send the worker's events as NDJSON lines (one JSON object per line)."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            while True:
                ev = q.get()
                if ev is None:
                    break
                self.wfile.write((json.dumps(ev) + "\n").encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.app.deny_all()      # window went away mid-answer: refuse pending actions

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            return {}

    @staticmethod
    def _recovery(app: "App", path: str, data: dict) -> tuple[int, dict]:
        """Recovery key routes (task 6b-2a, design in docs/RECOVERY_KEY.md). The 24 words are
        only ever in this request and its answer: never logged, never written to a file."""
        if path == "/api/recover":                     # PIN screen: "Forgot your PIN?"
            if app.vault:
                return 409, {"error": "Enclave is already unlocked."}
            wait = app.pin_lockout_left()
            if wait:
                return 429, {"error": f"Too many wrong tries. Try again in {max(1, round(wait / 60))} min."}
            try:
                app.recover(data.get("words", ""), str(data.get("pin", "")), data.get("repeat"))
            except BadRecoveryCode as e:               # typo: caught by the checksum, not counted
                return 400, {"error": str(e)}
            except WrongPin:                           # well-formed words for another vault
                left = app.pin_failed()
                if left == 0:
                    return 429, {"error": f"Too many wrong tries. Try again in {PIN_LOCKOUT // 60} min."}
                return 401, {"error": "That recovery code doesn't open this vault. "
                                      f"{left} {'try' if left == 1 else 'tries'} left."}
            except (ValueError, RuntimeError) as e:
                return 400, {"error": str(e)}
            return 200, dict(app.state(), rotate_offer=True)

        if not app.vault:
            return 409, {"error": "Locked."}
        pin = str(data.get("pin", ""))
        if path == "/api/pin/change":
            new = str(data.get("new_pin", ""))
            if len(new) < 4:
                return 400, {"error": "Use a PIN of at least 4 characters."}
            if data.get("repeat") not in (None, "", new):
                return 400, {"error": "The two PINs don't match."}
        good, status, err = app.verify_pin(pin)        # same 5-tries counter as the PIN screen
        if not good:
            return status, {"error": err}
        try:
            if path == "/api/pin/change":
                app.vault.change_pin(pin, new)
                return 200, {"ok": True}
            if path == "/api/recovery/new":            # show these once; they are not kept
                return 200, {"words": app.vault.new_recovery_code()}
            code = data.get("words") or None            # /api/vault/rotate
            if code is not None and not isinstance(code, (str, list)):
                code = ""
            return 200, {"ok": True, "words": app.vault.rotate_key(pin, code)}
        except BadRecoveryCode as e:
            return 400, {"error": str(e)}
        except WrongRecoveryCode as e:
            return 401, {"error": str(e)}
        except RuntimeError as e:                      # old vault format: unlock again first
            return 409, {"error": str(e)}

    def _phone_offer(self, app: "App"):
        """Pair phone (task 49a) + start the LAN listener the phone connects to (task 50a)."""
        host = app.cfg.get("phone_host") or phone.lan_address()
        app.phone.ensure_cert()
        app.phone_link.workdir = app.home          # the certificate is loaded from the key, not the PC
        try:
            port = app.phone_link.start(host, int(app.cfg.get("phone_port", phone.DEFAULT_PORT)))
        except OSError:
            return self._json(409, {"error": "Can't listen for the phone: port "
                                             f"{app.cfg.get('phone_port', phone.DEFAULT_PORT)} is busy."})
        app.phone_link.check_later()               # nobody paired in time -> stop listening
        return self._json(200, app.phone.offer(host=host, port=port))

    # ---- routes
    def do_GET(self):
        if not self._allowed_host():
            return self._json(403, {"error": "forbidden"})
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(UI_FILE, "rb") as fh:
                html = fh.read()
            csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                   "connect-src 'self'; img-src 'self' data:; worker-src 'self'; "
                   "base-uri 'none'; form-action 'none'")
            return self._send(200, html, "text/html; charset=utf-8",
                              {"Content-Security-Policy": csp, "Referrer-Policy": "no-referrer"})
        if path == "/sw.js":       # static code only, no data -> no token needed (like the page)
            with open(SW_FILE, "rb") as fh:
                js = fh.read()
            return self._send(200, js, "text/javascript; charset=utf-8",
                              {"Content-Security-Policy": "default-src 'none'",
                               "Service-Worker-Allowed": "/"})
        if not self._authed():
            return self._json(403, {"error": "forbidden"})
        if path == "/api/state":
            return self._json(200, self.app.state())
        if path == "/api/settings":
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            return self._json(200, {"pin_for": self.app.pin_for(), "kinds": PIN_KINDS,
                                    "prefs": self.app.prefs()})
        if path == "/api/models":
            try:                       # which models are on this key (Ollama's list)
                have = self.app.llm.list_models() if self.app.llm else []
            except Exception:
                have = []
            have = [m[:-7] if m.endswith(":latest") else m for m in have]
            out = models_catalog.catalog(self.app.cfg["models"].get("fast"), have,
                                         self.app.custom_models())
            out["downloads"] = self.app.downloads
            return self._json(200, out)
        if path == "/api/memories":
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            # no `busy` needed: the vault has its own lock, so this works while answering
            try:
                facts = [{"id": m.id, "text": m.text} for m in self.app.vault.items()]
            except Exception:                         # locked in the meantime
                return self._json(409, {"error": "Locked."})
            return self._json(200, {"memories": facts})
        if path == "/api/engine":
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            return self._json(200, self.app.engine_state())
        if path == "/api/chats":
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            if not self.app.busy.acquire(timeout=0.3):   # busy answering: list from the copy
                return self._json(200, {"chats": self.app.cached_chats(),
                                        "current": self.app.chat_id, "busy": True})
            try:
                chats = self.app.list_chats()
            finally:
                self.app.busy.release()
            return self._json(200, {"chats": chats, "current": self.app.chat_id})
        if path == "/api/suggestions":
            return self._json(*self.app.api_ideas())
        if path == "/api/story":       # task 67: "Why no idea?" (read only)
            return self._json(*self.app.api_story())
        if path == "/api/netlog":      # task 42: "What went out" (hosts + purpose, no data)
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            return self._json(200, {"sent": netlog.entries()})
        if path == "/api/agentlog":    # task 70: what the agent did and what you allowed
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            try:                       # vault has its own lock: fine while answering
                ok, line = action_log.check(self.app.vault)    # task 95: tamper-evident
                return self._json(200, {"entries": self.app.agentlog_entries(),
                                        "check": line, "check_ok": ok})
            except Exception:
                return self._json(409, {"error": "Locked."})
        if path == "/api/rules":       # standing rules (task 7a), read from the vault
            if not self.app.vault:
                return self._json(409, {"error": "Locked."})
            try:                       # vault has its own lock: fine while answering
                found = [{**r, "summary": rules.describe(r)} for r in rules.list_rules(self.app.vault)]
            except Exception:
                return self._json(409, {"error": "Locked."})
            return self._json(200, {"rules": found})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/api/wake":     # start.ps1 / tray icon: show the window, or quit / eject
            if not self._allowed_host() or not secrets.compare_digest(
                    self.headers.get("X-Enclave-Wake", ""), self.app.wake_secret):
                return self._json(403, {"error": "forbidden"})
            body = self._body()
            do = str((body.get("do") if isinstance(body, dict) else None) or "open")
            if do in ("quit", "eject"):  # tray menu: locks first, like Settings -> Quit / Eject key
                self._json(200, {"ok": True})
                threading.Thread(target=self.app.quit, args=(do == "eject",), daemon=True).start()
                return
            return self._json(200, {"window": self.app.show_window()})
        if not self._allowed_host() or not self._authed():
            return self._json(403, {"error": "forbidden"})
        app, path, data = self.app, self.path.split("?")[0], self._body()

        if path == "/api/ping":
            app.last_ping = time.time()
            return self._json(200, {"ok": True, "ideas": app.ideas_rev})

        if path == "/api/unlock":
            if app.vault:
                return self._json(200, app.state())
            wait = app.pin_lockout_left()
            if wait:
                mins = max(1, round(wait / 60))
                return self._json(429, {"error": f"Too many wrong PINs. Try again in {mins} min."})
            try:
                app.unlock(str(data.get("pin", "")), data.get("repeat"))
            except WrongPin:
                left = app.pin_failed()
                if left == 0:
                    return self._json(429, {"error": f"Too many wrong PINs. Try again in {PIN_LOCKOUT // 60} min."})
                return self._json(401, {"error": f"Wrong PIN. {left} {'try' if left == 1 else 'tries'} left."})
            except (ValueError, RuntimeError) as e:
                return self._json(400, {"error": str(e)})
            app.pin_ok()
            return self._json(200, app.state())

        if path == "/api/recovery/later":          # task 6b-2c: hide the reminder card for today
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            app.recovery_later()
            return self._json(200, {"ok": True})
        if path in ("/api/recover", "/api/recovery/new", "/api/pin/change", "/api/vault/rotate"):
            return self._json(*self._recovery(app, path, data))

        if path == "/api/chat":
            return self._reply(*app.api_chat(data))

        if path == "/api/suggestion/do":     # task 4e: "Do it" on a suggestion
            return self._reply(*app.api_do(data))

        if path == "/api/suggestion/do_both":  # task 74: two ideas, one Allow card (laptop only)
            return self._reply(*app.api_do_both(data))

        if path == "/api/suggestion/move_back":  # task 68: undo a move, with the Allow card
            return self._reply(*app.api_move_back(data))
        if path == "/api/suggestion/swap_back":  # task 76: undo a swap, with the Allow card
            return self._reply(*app.api_swap_back(data))
        if path == "/api/agentlog/undo":  # task 82: Undo from the Agent log, with the Allow card
            return self._reply(*app.api_log_undo(data))

        if path == "/api/suggestion/dismiss":  # task 27: hidden until lock
            return self._json(*app.api_dismiss(data))

        if path == "/api/approve":
            return self._reply(*app.api_approve(data))

        if path == "/api/chat/stop":          # task 71: the Stop button
            return self._json(200, {"ok": app.stop_chat()})

        if path == "/api/settings":
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            if "prefs" in data:                              # plain preferences: no PIN
                try:
                    app.set_prefs(dict(data["prefs"]))
                except (TypeError, ValueError) as e:
                    return self._json(400, {"error": str(e)})
                if "pin_for" not in data:
                    return self._json(200, {"pin_for": app.pin_for(), "kinds": PIN_KINDS,
                                            "prefs": app.prefs()})
            want = data.get("pin_for", [])
            if not isinstance(want, list):
                return self._json(400, {"error": "pin_for must be a list."})
            want = [k for k in PIN_KINDS if k in want]        # known kinds only, fixed order
            if set(app.pin_for()) - set(want):                # removing a kind needs the PIN
                good, status, err = app.verify_pin(data.get("pin"))
                if not good:
                    return self._json(status, {"error": err})
            app.vault.set_setting("pin_for", ",".join(want))
            return self._json(200, {"pin_for": app.pin_for(), "kinds": PIN_KINDS,
                                    "prefs": app.prefs()})

        if path in ("/api/forget", "/api/remember"):
            app.chat_waiting.set()          # a running memory tidy-up stops; it re-reads the list after
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            try:                       # works while answering (the vault has its own lock)
                if path == "/api/forget":
                    done = app.vault.delete(int(data.get("id", -1)))
                else:
                    text = str(data.get("text", "")).strip()
                    done = bool(text) and app.agent._remember(text) == "Saved."
            except (TypeError, ValueError):
                return self._json(400, {"error": "Bad request."})
            except Exception:
                return self._json(409, {"error": "Locked."})
            return self._json(200, {"ok": done})

        if path == "/api/agentlog/clear":  # task 70: "Clear log" always asks for the PIN
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            good, status, err = app.verify_pin(data.get("pin"))
            if not good:
                return self._json(status, {"error": err})
            try:
                if app.agent is not None:  # task 82: no Undo for entries that are gone
                    app.agent.undo_links = {}
                return self._json(200, {"ok": True, "cleared": action_log.clear(app.vault)})
            except Exception:
                return self._json(409, {"error": "Locked."})

        if path == "/api/memory/edit":     # task 57: fix a memory in place (Edit button)
            app.chat_waiting.set()          # a running memory tidy-up stops; it re-reads the list after
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            return self._json(*app.edit_memory(data))

        if path == "/api/models/use":        # switch to a model that's already on the key
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            if app.checking or not app.want_busy(0.5):
                return self._json(409, {"error": "Busy answering - try again in a moment."})
            app.busy.release()
            try:
                return self._json(200, {"model": app.use_model(str(data.get("id", "")))})
            except LookupError as e:
                return self._json(404, {"error": str(e)})

        if path == "/api/models/custom":     # add any Ollama model name, then download it
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            try:
                name = app.add_custom_model(str(data.get("id", "")))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            return self._json(200, {"id": name})

        if path == "/api/models/download":   # user clicked Download (task 26)
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            try:
                return self._json(200, app.download_model(str(data.get("id", ""))))
            except LookupError as e:
                return self._json(404, {"error": str(e)})
            except RuntimeError as e:
                return self._json(409, {"error": str(e)})

        if path in ("/api/rules/preview", "/api/rules"):
            # preview = parse only, so the window can show what the rule does;
            # /api/rules = save it (the window's confirm button). The rule is always rebuilt
            # here from the sentence: a rule sent by the browser is never trusted.
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            try:
                rule = rules.parse_rule(str(data.get("text", "")))
            except rules.RuleRefused as e:
                return self._json(400, {"error": str(e)})
            if path == "/api/rules/preview":
                return self._json(200, {"rule": rule, "summary": rules.describe(rule),
                                        "pin": "rules" in app.pin_for()})
            if "rules" in app.pin_for():           # user chose: saving a rule needs the PIN
                good, status, err = app.verify_pin(data.get("pin"))
                if not good:
                    return self._json(status, {"error": err})
            if not app.want_busy(2):
                return self._json(409, {"error": "Busy answering - try again in a moment."})
            try:
                tools = list(app.agent.tools.values()) if app.agent else None
                rules.save_rule(app.vault, rule, tools)
            except rules.RuleRefused as e:
                return self._json(400, {"error": str(e)})
            finally:
                app.busy.release()
            return self._json(200, {"rule": rule, "summary": rules.describe(rule)})

        if path == "/api/new":       # start a fresh conversation (memories and saved chats stay)
            if app.agent and app.want_busy(2):
                try:
                    app.agent.history.clear()
                    app.chat_id, app.chat_msgs = None, []
                finally:
                    app.busy.release()
            return self._json(200, {"ok": True})

        if path == "/api/engine":
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            try:
                return self._json(200, app.set_engine(str(data.get("engine", "")),
                                                      confirm=data.get("confirm") is True))
            except (ValueError, RuntimeError) as e:
                return self._json(400, {"error": str(e)})

        if path == "/api/chats/view":    # read-only, works while an answer is being written
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            try:
                cid = int(data.get("id", -1))
            except (TypeError, ValueError):
                return self._json(400, {"error": "Bad id."})
            msgs = app.view_chat(cid)
            return self._json(200 if msgs is not None else 404, {"messages": msgs or [], "id": cid})

        if path in ("/api/chats/open", "/api/chats/delete"):
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            if not app.want_busy(2):
                return self._json(409, {"error": "Busy answering - try again in a moment."})
            try:
                cid = int(data.get("id", -1))
                if path == "/api/chats/open":
                    msgs = app.open_chat(cid)
                    return self._json(200 if msgs is not None else 404,
                                      {"messages": msgs or [], "id": cid})
                return self._json(200, {"ok": app.delete_chat(cid)})
            finally:
                app.busy.release()

        if path == "/api/demo":      # task 44: "start" (also = reset) or "exit" the demo data
            try:
                if data.get("action") == "exit":
                    app.exit_demo()
                else:
                    app.start_demo()
            except (RuntimeError, ValueError, OSError) as e:
                return self._json(400, {"error": str(e)})
            return self._json(200, app.state())

        if path == "/api/phone/offer":   # task 49a: Settings -> Pair phone (window only)
            if not app.vault:
                return self._json(409, {"error": "Locked."})
            return self._phone_offer(app)

        if path == "/api/autostart":  # Settings: open Enclave when this key is plugged in
            if "on" in data:
                ok, msg = set_autostart(bool(data.get("on")))
                return self._json(200, dict(autostart_status(), message=msg, ok=ok))
            return self._json(200, autostart_status())

        if path == "/api/quit":      # Settings: Quit Enclave / Eject key (locks first)
            app.quit(eject=bool(data.get("eject")))
            return self._json(200, {"ok": True})

        if path == "/api/lock":      # back to the PIN screen; window and engine stay open
            app.lock()
            return self._json(200, {"ok": True})

        return self._json(404, {"error": "not found"})


# ---------------------------------------------------------------- window
# On a Mac (task 12): Edge or Chrome as an app window with its own throw-away profile, so the
# Mac's own browser keeps no history. Without either, the default browser opens instead.
MAC_APP_BROWSERS = ("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _find_edge() -> str | None:
    if sys.platform == "darwin":
        return next((p for p in MAC_APP_BROWSERS if os.path.exists(p)), None)
    if os.name != "nt":
        return None
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.environ.get("LOCALAPPDATA")):
        if base:
            p = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.exists(p):
                return p
    return shutil.which("msedge")


def allow_popups(profile_dir: str, url: str) -> None:
    """Let the Enclave window show pop-ups without asking: pre-set the notification permission
    for this one local address in the window's own throw-away profile (deleted on exit)."""
    origin = url.split("/#")[0].rstrip("/")
    prefs = {"profile": {"content_settings": {"exceptions": {"notifications": {
        f"{origin},*": {"setting": 1}}}}}}
    try:
        os.makedirs(os.path.join(profile_dir, "Default"), exist_ok=True)
        with open(os.path.join(profile_dir, "Default", "Preferences"), "w", encoding="utf-8") as fh:
            json.dump(prefs, fh)
    except OSError:
        pass        # the window then asks once ("Allow pop-ups")


def open_window(app: App, url: str):
    edge = _find_edge()
    if edge:
        # own profile in a temp folder (on the key when started from the key), deleted on exit
        app.browser_dir = tempfile.mkdtemp(prefix="enclave-window-")
        allow_popups(app.browser_dir, url)
        app.browser_started = time.time()
        app.browser = subprocess.Popen([
            edge, f"--app={url}", f"--user-data-dir={app.browser_dir}",
            "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1100,820",
        ])
    else:
        webbrowser.open(url)
        print("Opened in your browser. For no history at all, use a private window.")


def close_window(app: App):
    if app.browser and app.browser.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(app.browser.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            app.browser.terminate()
        try:
            app.browser.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    if app.browser_dir:
        time.sleep(0.5)
        shutil.rmtree(app.browser_dir, ignore_errors=True)


def main():
    cfg = load_config()
    app = App(cfg)
    Handler.app = app
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    app.server = server
    port = server.server_address[1]
    app.host = f"127.0.0.1:{port}"
    url = f"http://{app.host}/#t={app.token}"

    app.url = url
    running = write_running_file(port, app.wake_secret)
    threading.Thread(target=preload_model, args=(cfg,), daemon=True).start()

    print("Enclave is running. The window should open now.")
    if app.keep_running:
        print("Closing the window locks your vault; Enclave keeps running so it opens again "
              "instantly. Quit or eject the key from Settings.")
    else:
        print("Click Lock in the window to lock your vault. Closing the window locks it and stops Enclave.")
    threading.Thread(target=app.watchdog, daemon=True).start()
    open_window(app, url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.end_phone()
        if app.vault:
            app.vault.close()
        close_window(app)
        if running:
            try:
                os.remove(running)
            except OSError:
                pass
        print("Vault locked.")
    sys.exit(app.exit_code)


# ---------------------------------------------------------------- autostart (key/autostart.ps1)
def _key_dir() -> str | None:
    """The key's Enclave folder when running from the key (start.ps1 sets KEYSTONE_HOME to
    <key>\\Enclave\\data), else None."""
    if not os.environ.get("KEYSTONE_ON_KEY"):
        return None
    home = os.environ.get("KEYSTONE_HOME")
    d = os.path.dirname(os.path.abspath(home)) if home else None
    return d if d and os.path.isfile(os.path.join(d, "autostart.ps1")) else None


def _launcher_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "EnclaveLauncher")


def autostart_status() -> dict:
    """Is this key paired with this laptop's plug-in helper? (same check autostart.ps1 does:
    the SHA-256 of Enclave\\key-id.txt is listed in EnclaveLauncher\\paired.txt)"""
    kd = _key_dir()
    if os.name != "nt" or not kd:
        return {"available": False, "on": False}
    on = False
    try:
        with open(os.path.join(kd, "key-id.txt"), "rb") as fh:
            fp = hashlib.sha256(fh.read()).hexdigest()
        with open(os.path.join(_launcher_dir(), "paired.txt"), encoding="utf-8") as fh:
            on = fp in {line.strip().lower() for line in fh}
    except OSError:
        pass
    return {"available": True, "on": on}


def set_autostart(on: bool) -> tuple[bool, str]:
    """Run the key's autostart.ps1 -Install / -Uninstall (what Turn-on/off-autostart.bat do),
    with no window."""
    kd = _key_dir()
    if os.name != "nt" or not kd:
        return False, "Only when Enclave runs from the key on Windows."
    script = os.path.join(kd, "autostart.ps1")
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
             "-Install" if on else "-Uninstall"],
            capture_output=True, text=True, timeout=60, cwd=os.environ.get("SystemRoot") or None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"Couldn't change it ({type(e).__name__})."
    if r.returncode != 0:
        return False, "Couldn't change it. Try Turn-on-autostart.bat in the key's Enclave folder."
    return True, ("Enclave now opens when you plug in this key." if on
                  else "Enclave no longer opens by itself on this laptop.")


def write_running_file(port: int, wake: str) -> str | None:
    """Tell a second Start-Enclave where the running one is, so it only reopens the window.
    Holds the port and a secret that can only reopen the window or quit / eject (tray icon);
    it gives no access to the vault."""
    path = os.path.join(tempfile.gettempdir(), RUNNING_FILE)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"port": port, "wake": wake, "pid": os.getpid()}, fh)
        return path
    except OSError:
        return None


def preload_model(cfg: dict) -> None:
    """Load the laptop model into memory while the PIN screen is up, so the first answer
    after unlocking doesn't wait for it (loading from the key takes a while)."""
    model = (cfg.get("models") or {}).get("fast")
    if not model or cfg.get("backend", "ollama") != "ollama":
        return
    try:
        make_backend(cfg).chat(model, [{"role": "user", "content": "hi"}], None, max_tokens=1)
    except Exception:
        pass


if __name__ == "__main__":
    main()

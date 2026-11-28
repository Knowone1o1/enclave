"""Laptop activity (task 36): what this computer tells Enclave about your day.

Runs from the key, only while the vault is unlocked, and only after the user turned it on
(an idea card asks once). Once a minute it notes:
  * which app is in front (the program name only, e.g. "VS Code" - never window titles,
    file names, page contents or screenshots),
  * whether you're active (no keyboard/mouse input for 5 min = away),
  * which Wi-Fi network you're on, so a network can be named "home" / "campus".
Minutes are counted in memory and saved as one encrypted summary per day in the vault
(kind "activity"), on the key. Nothing is written to the laptop and nothing leaves it.

What it enables (see proactive.py): "2 h without a break -> block 15 min", "you worked until
01:10 -> move the 09:00 meeting", and chat answers like "how long did I work today?".
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from collections import Counter

IDLE_AWAY = 5 * 60        # no input for 5 min = away; a streak ends
NIGHT_FROM = dt.time(0, 30)   # active between 00:30 and 05:00 counts as "worked late"
NIGHT_UNTIL = dt.time(5, 0)
KEEP_DAYS = 60            # older day summaries are deleted
WIFI_CACHE_SECS = 300
WIFI_RETRY_SECS = 20          # after "can't read it", look again soon (the user may fix it)

# Since Windows 11 24H2, Windows hides the Wi-Fi name from apps unless location access is on.
WIFI_BLOCKED_HELP = ("Windows is hiding the Wi-Fi name from apps. Turn it on in Settings > "
                     "Privacy & security > Location: switch on 'Location services' and "
                     "'Let desktop apps access your location'. Enclave never reads your "
                     "location itself, only the network name.")

FRIENDLY = {   # process name (lower case, no .exe) -> what the user calls it
    "code": "VS Code", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
    "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint", "outlook": "Outlook",
    "olk": "Outlook", "ms-teams": "Teams", "teams": "Teams", "pbidesktop": "Power BI",
    "rstudio": "RStudio", "idea64": "IntelliJ", "pycharm64": "PyCharm", "unity": "Unity",
    "spotify": "Spotify", "discord": "Discord", "slack": "Slack", "zoom": "Zoom",
    "notion": "Notion", "obsidian": "Obsidian", "windowsterminal": "Terminal",
    "powershell": "PowerShell", "explorer": "File Explorer", "leagueclient": "League of Legends",
    "league of legends": "League of Legends", "steam": "Steam", "figma": "Figma",
    "claude": "Claude", "whatsapp": "WhatsApp",
}
SKIP = {"lockapp", "searchhost", "shellexperiencehost", "startmenuexperiencehost", "idle"}


def friendly(process: str | None) -> str | None:
    if not process:
        return None
    base = process.replace("\\", "/").rsplit("/", 1)[-1]
    stem = base[:-4] if base.lower().endswith(".exe") else base
    if stem.lower() in SKIP:
        return None
    return FRIENDLY.get(stem.lower(), stem)


# ---------------- reading the computer
class NullProbe:
    """Used where we can't read the OS (tests, macOS/Linux for now)."""
    supported = False

    def foreground_app(self) -> str | None:
        return None

    def idle_seconds(self) -> float:
        return 0.0

    def wifi_name(self) -> str | None:
        return None

    def last_wake(self) -> dt.datetime | None:
        """When this computer was last switched on or woke up (local time), or None."""
        return None

    def battery(self) -> dict | None:
        """{"percent": 0-100 or None, "charging": bool} or None if there's no battery info."""
        return None

    def wifi_blocked(self) -> bool:
        """True when the OS refuses to tell us the Wi-Fi name (not the same as 'no Wi-Fi')."""
        return False


class WindowsProbe(NullProbe):
    supported = True

    def __init__(self):
        import ctypes
        from ctypes import wintypes as wt
        self.ct, self.wt = ctypes, wt
        self.user32, self.kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]
        self.LII = LASTINPUTINFO
        self._wifi, self._wifi_at, self._blocked = None, 0.0, False

    def foreground_app(self) -> str | None:
        ct, wt = self.ct, self.wt
        hwnd = self.user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wt.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        h = self.kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf, size = ct.create_unicode_buffer(260), wt.DWORD(260)
            if not self.kernel32.QueryFullProcessImageNameW(h, 0, buf, ct.byref(size)):
                return None
            return buf.value
        finally:
            self.kernel32.CloseHandle(h)

    def idle_seconds(self) -> float:
        lii = self.LII()
        lii.cbSize = self.ct.sizeof(lii)
        if not self.user32.GetLastInputInfo(self.ct.byref(lii)):
            return 0.0
        return ((self.kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000.0

    def wifi_name(self) -> str | None:
        wait = WIFI_CACHE_SECS if self._wifi else WIFI_RETRY_SECS
        if time.time() - self._wifi_at < wait:
            return self._wifi
        self._wifi_at = time.time()
        try:
            out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                                 text=True, timeout=5, creationflags=0x08000000).stdout
        except Exception:
            out = ""
        self._wifi = parse_netsh(out)
        self._blocked = self._wifi is None and netsh_blocked(out)
        return self._wifi

    def battery(self) -> dict | None:
        ct = self.ct

        class SPS(ct.Structure):
            _fields_ = [("ACLineStatus", ct.c_ubyte), ("BatteryFlag", ct.c_ubyte),
                        ("BatteryLifePercent", ct.c_ubyte), ("SystemStatusFlag", ct.c_ubyte),
                        ("BatteryLifeTime", ct.c_ulong), ("BatteryFullLifeTime", ct.c_ulong)]
        st = SPS()
        if not self.kernel32.GetSystemPowerStatus(ct.byref(st)) or st.BatteryFlag == 128:
            return None                       # 128 = no system battery (desktop PC)
        pct = None if st.BatteryLifePercent == 255 else int(st.BatteryLifePercent)
        return {"percent": pct, "charging": st.ACLineStatus == 1}

    def last_wake(self) -> dt.datetime | None:
        """Newest of: boot, wake from sleep, leaving Modern Standby (Snapdragon laptops use
        Modern Standby). Read from the Windows System event log with wevtutil; no admin
        rights needed, nothing written."""
        found = []
        for query in WAKE_QUERIES:
            try:
                out = subprocess.run(["wevtutil", "qe", "System", "/q:" + query, "/rd:true",
                                      "/c:1", "/f:xml"], capture_output=True, text=True,
                                     timeout=5, creationflags=0x08000000).stdout
            except Exception:
                out = ""
            t = parse_event_time(out)
            if t is not None:
                found.append(t)
        return max(found) if found else None

    def wifi_blocked(self) -> bool:
        self.wifi_name()
        return self._blocked


def parse_netsh(text: str) -> str | None:
    """The SSID line of `netsh wlan show interfaces` (not BSSID). None when not on Wi-Fi."""
    for line in text.splitlines():
        key, _, val = line.partition(":")
        if key.strip().upper() == "SSID" and val.strip():
            return val.strip()
    return None


# Windows System-log events that mean "the computer just started being used again".
WAKE_QUERIES = (
    "*[System[Provider[@Name='Microsoft-Windows-Kernel-General'] and (EventID=12)]]",       # boot
    "*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and (EventID=1)]]",  # wake
    "*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and (EventID=507)]]",        # Modern Standby exit
)


def parse_event_time(xml: str) -> dt.datetime | None:
    """SystemTime='2026-11-22T17:12:03.1234567Z' in wevtutil's XML -> local naive datetime."""
    import re
    m = re.search(r"SystemTime=['\"](\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", xml or "")
    if not m:
        return None
    utc = dt.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return utc.astimezone().replace(tzinfo=None)

def netsh_blocked(text: str) -> bool:
    """netsh's answer when Windows' location setting hides Wi-Fi details (24H2 and later)."""
    t = text.lower()
    return "location permission" in t or "location services" in t or "error 5" in t


# Words a model may pass as a "name" when it doesn't know one. Never save these.
PLACEHOLDER_LABELS = {"", "unknown", "none", "null", "n/a", "na", "?", "wifi", "wi-fi",
                      "network", "this network", "this place", "place", "unnamed"}


def clean_label(label) -> str | None:
    """A short place name, or None when it's empty or a placeholder like 'unknown'."""
    label = " ".join(str(label or "").split()).strip(" '\"“”.")[:30]
    return None if label.lower() in PLACEHOLDER_LABELS else label


def where_am_i(probe, places: dict | None) -> str:
    """Read-only chat tool: which Wi-Fi network the laptop is on and its saved name."""
    places = places or {}
    wifi = probe.wifi_name()
    if wifi:
        name = places.get(wifi)
        if name:
            return f"The laptop is on the Wi-Fi network '{wifi}', which the user named '{name}'."
        return (f"The laptop is on the Wi-Fi network '{wifi}'. It has no name yet; "
                "ask the user what to call it (e.g. home, campus, hotspot).")
    if probe.wifi_blocked():
        return "Can't see the Wi-Fi name. " + WIFI_BLOCKED_HELP
    if not getattr(probe, "supported", False):
        return "Enclave can't read the Wi-Fi network on this computer yet."
    return "The laptop isn't connected to Wi-Fi right now (maybe a cable or no network)."


def default_probe():
    if sys.platform == "win32":
        try:
            return WindowsProbe()
        except Exception:
            pass
    return NullProbe()


# ---------------- counting
class Tracker:
    """Counts one sample per call (call it once a minute). Everything stays in memory
    until `summary()` is saved by the caller."""

    def __init__(self, probe=None, places: dict | None = None, minutes_per_sample: float = 1.0):
        self.probe = probe or NullProbe()
        self.places = dict(places or {})          # wifi name -> label ("home")
        self.step = minutes_per_sample
        self.day: dt.date | None = None
        self._reset(None)
        self.streak_start: dt.datetime | None = None
        self.streak_apps: Counter = Counter()
        self.last_seen: dt.datetime | None = None
        self.wifi: str | None = None

    def _reset(self, day):
        self.day = day
        self.apps: Counter = Counter()
        self.place_min: Counter = Counter()
        self.active_min = 0.0
        self.first: str | None = None
        self.last: str | None = None
        self.night_last: str | None = None

    def load(self, summary: dict | None):
        """Continue today's counts after a restart / re-unlock."""
        if not summary:
            return
        self._reset(dt.date.fromisoformat(summary["date"]))
        self.apps.update(summary.get("apps", {}))
        self.place_min.update(summary.get("places", {}))
        self.active_min = float(summary.get("active_min", 0))
        self.first, self.last = summary.get("first"), summary.get("last")
        self.night_last = summary.get("night_last")

    def sample(self, now: dt.datetime) -> dict | None:
        """Take one reading. Returns the finished summary of the previous day when the
        date changed (the caller saves it), else None."""
        finished = None
        if self.day != now.date():
            if self.day is not None and self.active_min:
                finished = self.summary()
            self._reset(now.date())
        try:
            idle = self.probe.idle_seconds()
        except Exception:
            idle = 0.0
        if idle >= IDLE_AWAY:
            self.streak_start, self.streak_apps = None, Counter()
            return finished
        try:
            app = friendly(self.probe.foreground_app())
        except Exception:
            app = None
        try:
            self.wifi = self.probe.wifi_name()
        except Exception:
            self.wifi = None
        hm = now.strftime("%H:%M")
        self.active_min += self.step
        self.first = self.first or hm
        self.last = hm
        if NIGHT_FROM <= now.time() < NIGHT_UNTIL:
            self.night_last = hm
        if app:
            self.apps[app] += self.step
            self.streak_apps[app] += self.step
        if self.wifi:
            self.place_min[self.places.get(self.wifi, self.wifi)] += self.step
        gap = (now - self.last_seen) if self.last_seen else None
        if self.streak_start is None or (gap is not None and gap.total_seconds() > IDLE_AWAY + 90):
            self.streak_start, self.streak_apps = now, Counter({app: self.step} if app else {})
        self.last_seen = now
        return finished

    def streak(self, now: dt.datetime) -> dict | None:
        """The current stretch of work without a 5-min break."""
        if self.streak_start is None or self.last_seen is None:
            return None
        if (now - self.last_seen).total_seconds() > IDLE_AWAY + 90:
            return None
        mins = int((self.last_seen - self.streak_start).total_seconds() // 60) + 1
        top = self.streak_apps.most_common(1)
        return {"minutes": mins, "app": top[0][0] if top else None}

    def place(self) -> str | None:
        return self.places.get(self.wifi, self.wifi) if self.wifi else None

    def summary(self) -> dict:
        return {"date": self.day.isoformat() if self.day else None,
                "active_min": round(self.active_min),
                "apps": {k: round(v) for k, v in self.apps.most_common(12)},
                "places": {k: round(v) for k, v in self.place_min.most_common(6)},
                "first": self.first, "last": self.last, "night_last": self.night_last}


# ---------------- storage (encrypted, in the vault on the key)
KIND, CFG_KIND = "activity", "activity_cfg"


def load_days(vault) -> dict[str, tuple[int, dict]]:
    out = {}
    for m in vault.items((KIND,)):
        try:
            d = json.loads(m.text)
            out[d["date"]] = (m.id, d)
        except (ValueError, KeyError, TypeError):
            continue
    return out


def save_day(vault, summary: dict, today: dt.date | None = None) -> None:
    if not summary or not summary.get("date"):
        return
    days = load_days(vault)
    text = json.dumps(summary)
    if summary["date"] in days:
        vault.update(days[summary["date"]][0], text)
    else:
        vault.add(text, kind=KIND)
    cutoff = ((today or dt.date.today()) - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for date, (item_id, _) in days.items():
        if date < cutoff:
            vault.delete(item_id)


def load_cfg(vault) -> tuple[int | None, dict]:
    for m in vault.items((CFG_KIND,)):
        try:
            return m.id, json.loads(m.text)
        except ValueError:
            return m.id, {}
    return None, {}


def save_cfg(vault, cfg: dict) -> None:
    item_id, _ = load_cfg(vault)
    if item_id is None or not vault.update(item_id, json.dumps(cfg)):
        vault.add(json.dumps(cfg), kind=CFG_KIND)


def _hm(minutes) -> str:
    minutes = int(round(minutes or 0))
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def _ago(then: dt.datetime, now: dt.datetime) -> str:
    return _hm(max(0, (now - then).total_seconds() / 60))


def describe_now(probe, now: dt.datetime, unlocked_at: dt.datetime | None = None) -> list[str]:
    """What the computer can tell right now, without any tracking turned on."""
    lines = [f"Now: {now:%A %d %B, %H:%M}."]
    wake = None
    try:
        wake = probe.last_wake() if probe is not None else None
    except Exception:
        wake = None
    if wake is not None and wake <= now:
        when = f"{wake:%H:%M}" if wake.date() == now.date() else f"{wake:%a %d %b %H:%M}"
        lines.append(f"Laptop switched on / woke up at {when} ({_ago(wake, now)} ago). "
                     "This is the best guess for when the user started working today.")
    if probe is not None and getattr(probe, "supported", False):
        idle = probe.idle_seconds()
        lines.append("Keyboard/mouse: in use right now." if idle < 120 else
                     f"Keyboard/mouse: last used {_hm(idle / 60)} ago.")
    if unlocked_at is not None:
        lines.append(f"Enclave unlocked at {unlocked_at:%H:%M} ({_ago(unlocked_at, now)} ago).")
    try:
        bat = probe.battery() if probe is not None else None
    except Exception:
        bat = None
    if bat and bat.get("percent") is not None:
        lines.append(f"Battery {bat['percent']}%, " + ("charging." if bat["charging"] else "not charging."))
    return lines


def describe(vault, tracker: Tracker | None, now: dt.datetime, days: int = 1,
             probe=None, unlocked_at: dt.datetime | None = None) -> str:
    """Read-only chat tool: what's happening right now + one line per tracked day."""
    stored = {d: s for d, (_, s) in load_days(vault).items()}
    if tracker is not None and tracker.day is not None:
        stored[tracker.day.isoformat()] = tracker.summary()
    lines = []
    for i in range(max(1, min(int(days or 1), 14))):
        d = (now.date() - dt.timedelta(days=i)).isoformat()
        s = stored.get(d)
        if not s or not s.get("active_min"):
            continue
        apps = ", ".join(f"{a} {_hm(m)}" for a, m in list(s.get("apps", {}).items())[:4])
        places = ", ".join(f"{p} {_hm(m)}" for p, m in list(s.get("places", {}).items())[:3])
        line = f"{d}: active {_hm(s['active_min'])} (first {s.get('first')}, last {s.get('last')})"
        if s.get("night_last"):
            line += f"; worked late until {s['night_last']}"
        if apps:
            line += f"; apps: {apps}"
        if places:
            line += f"; places: {places}"
        lines.append(line)
    if tracker is not None:
        st = tracker.streak(now)
        if st and st["minutes"] >= 10:
            lines.append(f"Right now: {_hm(st['minutes'])} without a break"
                         + (f" (mostly {st['app']})" if st["app"] else "")
                         + (f", on '{tracker.place()}'" if tracker.place() else "") + ".")
    now_lines = describe_now(probe, now, unlocked_at) if (probe is not None or unlocked_at) else []
    if lines:
        head = ["Tracked active time (keyboard/mouse in use, breaks left out):"] if now_lines else []
        return "\n".join(now_lines + head + lines)
    note = ("No tracked active time yet today (tracking started recently)." if tracker is not None
            else "App and break tracking is off (the user can turn it on in the ideas panel); "
                 "answer from the times above.")
    return "\n".join(now_lines + [note]) if now_lines else (
        "No laptop activity recorded yet." if tracker is not None else
        "Laptop activity is off. The user can turn it on from the ideas panel.")

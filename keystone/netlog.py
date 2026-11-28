""""What went out" (task 42): one small helper every outgoing network request goes through.

It records only the host, a short purpose ("Weather forecast") and the time. Never the URL
path or query, never a body, never anything personal. The list lives in memory for this
session only (nothing is written to disk) and is shown in Settings -> "What went out".

Requests to this laptop itself (Ollama on localhost, a local model server) are not listed:
they don't leave the laptop.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import threading
import urllib.parse
import urllib.request

MAX_ROWS = 100          # distinct (host, purpose) pairs kept; the oldest go first

_lock = threading.Lock()
_rows: dict[tuple[str, str], dict] = {}


def is_local(host: str) -> bool:
    """True for this laptop itself (localhost, 127.x, ::1)."""
    host = (host or "").strip("[]").lower()
    if host in ("", "localhost") or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def host_of(url: str) -> str:
    """'https://api.open-meteo.com/v1/forecast?latitude=..' -> 'api.open-meteo.com'.
    Only the host name: the path and query can hold personal data, so they are dropped."""
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def note(host: str, purpose: str, now: dt.datetime | None = None) -> None:
    """Record one request to `host`. Same host + purpose again = count goes up."""
    host = (host or "").lower()
    if is_local(host):
        return
    at = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")
    key = (host, purpose)
    with _lock:
        row = _rows.pop(key, None) or {"host": host, "purpose": purpose, "first": at, "count": 0}
        row["last"] = at
        row["count"] += 1
        _rows[key] = row                       # re-inserted = newest last
        while len(_rows) > MAX_ROWS:
            _rows.pop(next(iter(_rows)))


def urlopen(req, purpose: str, timeout: float = 30):
    """urllib.request.urlopen, plus a note of where it went. Use this for every request
    Enclave makes; it is noted before sending, so a failed request is listed too."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    note(host_of(url), purpose)
    return urllib.request.urlopen(req, timeout=timeout)


def entries() -> list[dict]:
    """Newest first. Each: {host, purpose, first, last, count}."""
    with _lock:
        return [dict(r) for r in reversed(_rows.values())]


def clear() -> None:
    with _lock:
        _rows.clear()

"""Home Assistant connector (backlog task 10).

Lets agent mode read your smart-home devices and, after you say yes, switch them.

Off by default. Turn it on with "home_assistant": true in config.json, then connect once:

    python -m keystone.hass connect http://homeassistant.local:8123

It asks for a "long-lived access token" (Home Assistant -> your profile -> Security ->
Long-lived access tokens -> Create token). The address and token are stored ENCRYPTED in
the vault (kind "hass"), never in a file.

    python -m keystone.hass test      list a few devices
    python -m keystone.hass forget    remove the stored address + token from the vault

Privacy rules (AGENTS.md):
  * Only a Home Assistant on your own network is allowed (localhost, a private IP like
    192.168.x.x, or a name like homeassistant.local). A cloud address (e.g. Nabu Casa) is
    refused before any request: that would be a third-party call.
  * Requests never go through a proxy and are listed in Settings -> "What went out"
    (host only).
  * Two tools, offered to the model only when a message is about the home (lights,
    heating...), so the normal tool list stays byte-identical:
      ha_states  read-only: device names + their state
      ha_call    switches something: ALWAYS asks first (approval card), and is never_auto,
                 so no rule or idea can ever run it without asking.
"""
from __future__ import annotations

import getpass
import ipaddress
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import netlog
from .tools import Tool

KIND = "hass"
TIMEOUT = 5              # seconds; a sleeping Home Assistant must not hang the chat
PURPOSE = "Home Assistant"
SOURCE = "your Home Assistant"
MAX_ROWS = 25            # devices per ha_states answer (the model reads every line)
MAX_NAME = 60

# A message about the home -> the two tools are offered for that message.
KEYWORDS = re.compile(
    r"\b(home ?assistant|lights?|lamps?|heating|heater|thermostat|radiators?|switch(es)?|"
    r"plugs?|blinds?|curtains?|shutters?|fans?|vacuum|air ?con|aircon|devices?|smart home|"
    r"living ?room|kitchen|bedroom|hallway|garage|doors?|locks?|alarm)\b", re.I)
ENTITY = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
SERVICE = re.compile(r"^[a-z_]{1,40}$")
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")


class HassError(Exception):
    pass


# ---------------- only a Home Assistant on your own network
def is_local_url(url: str) -> bool:
    """True for http(s) on this laptop or the home network; False for anything on the internet."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return False
    if netlog.is_local(host):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_link_local
    except ValueError:
        pass
    return "." not in host or host.endswith(LOCAL_SUFFIXES)


def clean_url(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    if not is_local_url(url):
        raise HassError("Only a Home Assistant on your own network is allowed (for example "
                        "http://homeassistant.local:8123 or http://192.168.1.20:8123).")
    return url


# ---------------- stored address + token (encrypted vault item, never a file)
def load_creds(vault) -> dict | None:
    items = vault.items((KIND,))
    return json.loads(items[-1].text) if items else None


def save_creds(vault, url: str, token: str) -> None:
    url, token = clean_url(url), str(token or "").strip()
    if not token:
        raise HassError("The token is empty.")
    forget(vault)
    vault.add(json.dumps({"url": url, "token": token}), kind=KIND)


def forget(vault) -> int:
    old = vault.items((KIND,))
    for m in old:
        vault.delete(m.id)
    return len(old)


# ---------------- HTTP (no proxy: a home-network address must never go through one)
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib would send the token along to the new address, which
    could be on the internet (e.g. a reverse proxy -> https://ha.mydomain.com)."""

    def redirect_request(self, *a, **k):
        return None                                 # -> HTTPError 30x, never followed


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def http_json(method: str, url: str, token: str, body: dict | None = None):
    if not is_local_url(url):                       # checked again right before sending
        raise HassError("refused: not a home-network address")
    raw = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=raw, method=method, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    netlog.note(netlog.host_of(url), PURPOSE)
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise HassError("Home Assistant redirected to another address; connect with that "
                            "address instead if it's on your home network") from None
        hint = " (the token is wrong or was removed)" if e.code == 401 else ""
        raise HassError(f"Home Assistant said {e.code}{hint}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise HassError("can't reach Home Assistant (is it on, and is this laptop on the "
                        "home Wi-Fi?)") from None


def _short(text) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= MAX_NAME else text[:MAX_NAME - 1] + "…"


def _line(s: dict) -> str:
    attrs = s.get("attributes") or {}
    name = _short(attrs.get("friendly_name") or s.get("entity_id"))
    state = _short(s.get("state"))
    unit = _short(attrs.get("unit_of_measurement") or "")
    return f"{name} ({s.get('entity_id')}): {state}{' ' + unit if unit else ''}"


class HomeAssistant:
    """The connector. Same interface as McpHub (route / tools_for / close), so the Agent
    offers its tools only for messages about the home."""

    def __init__(self, url: str, token: str, http=http_json):
        self.url, self.token, self.http = clean_url(url), token, http
        self._tools = [
            Tool("ha_states", "Smart-home devices (Home Assistant) and their state. "
                 "search=words in the name.",
                 {"search": {"type": "string"}}, [], self.states, source=SOURCE),
            Tool("ha_call", "Switch a Home Assistant device: entity_id, service "
                 "(turn_on/turn_off/toggle/set_temperature...), optional data.",
                 {"entity_id": {"type": "string"}, "service": {"type": "string"},
                  "data": {"type": "object"}}, ["entity_id", "service"], self.call,
                 needs_approval=True, never_auto=True, source=SOURCE)]

    # ---- router (plain Python, no model call)
    def route(self, text: str) -> list[str]:
        return ["home_assistant"] if KEYWORDS.search(text or "") else []

    def tools_for(self, text: str) -> list[Tool]:
        return list(self._tools) if self.route(text) else []

    def close(self) -> None:
        pass                                    # nothing to stop: one request per call

    # ---- the tools
    def states(self, search: str | None = None) -> str:
        try:
            rows = self.http("GET", self.url + "/api/states", self.token)
        except HassError as e:
            return f"Error: {e}"
        if not isinstance(rows, list):
            return "Error: Home Assistant sent something unexpected."
        words = [w for w in str(search or "").lower().split() if w]
        hits = []
        for s in rows:
            if not isinstance(s, dict) or not ENTITY.match(str(s.get("entity_id", ""))):
                continue
            hay = (s["entity_id"] + " " + str((s.get("attributes") or {})
                                              .get("friendly_name", ""))).lower()
            if all(w in hay for w in words):
                hits.append(_line(s))
        if not hits:
            return "No matching devices." if words else "Home Assistant has no devices."
        more = len(hits) - MAX_ROWS
        return "\n".join(hits[:MAX_ROWS]) + (f"\n…and {more} more (search to narrow)."
                                             if more > 0 else "")

    def call(self, entity_id: str, service: str, data: dict | None = None) -> str:
        entity_id, service = str(entity_id or "").strip(), str(service or "").strip()
        if not ENTITY.match(entity_id) or not SERVICE.match(service):
            return "Not done: use an entity_id like light.kitchen and a service like turn_on."
        body = {"entity_id": entity_id}
        for k, v in (data or {}).items() if isinstance(data, dict) else ():
            if SERVICE.match(str(k)) and k != "entity_id" and isinstance(v, (str, int, float, bool)):
                body[k] = v
        domain = entity_id.split(".", 1)[0]
        try:
            changed = self.http("POST", f"{self.url}/api/services/{domain}/{service}",
                                self.token, body)
        except HassError as e:
            return f"Not done: {e}"
        for s in changed if isinstance(changed, list) else []:
            if isinstance(s, dict) and s.get("entity_id") == entity_id:
                return "Done. Now " + _line(s)
        return f"Done: {domain}.{service} sent to {entity_id}."


def hass_for(cfg: dict, vault) -> HomeAssistant | None:
    """The connector, or None (flag off, or never connected). Flag off = no request at all."""
    if not cfg.get("home_assistant") or vault is None:
        return None
    creds = load_creds(vault)
    if not creds:
        return None
    try:
        return HomeAssistant(creds["url"], creds["token"])
    except (HassError, KeyError):
        return None


class Extras:
    """Several per-message tool sources (MCP servers, Home Assistant) as one, for the Agent."""

    def __init__(self, *sources):
        self.sources = [s for s in sources if s is not None]

    def route(self, text: str) -> list[str]:
        return [n for s in self.sources for n in s.route(text)]

    def tools_for(self, text: str) -> list[Tool]:
        return [t for s in self.sources for t in (s.tools_for(text) or [])]

    def close(self) -> None:
        for s in self.sources:
            s.close()


def extras(*sources) -> Extras | None:
    """None when there is nothing to add (keeps agent mode exactly as before)."""
    e = Extras(*sources)
    return e if e.sources else None


def main(argv: list[str]) -> None:
    import os
    from .cli import HOME
    from .vault import Vault, WrongPin
    if not argv or argv[0] not in ("connect", "test", "forget") or (
            argv[0] == "connect" and len(argv) < 2):
        sys.exit(__doc__)
    try:
        vault = Vault(os.path.join(HOME, "vault.db"), getpass.getpass("PIN: "))
    except WrongPin as e:
        sys.exit(str(e))
    try:
        if argv[0] == "connect":
            url = clean_url(argv[1])
            token = getpass.getpass("Long-lived access token (input hidden): ")
            HomeAssistant(url, token.strip()).http("GET", url + "/api/", token.strip())
            save_creds(vault, url, token)
            print("Connected. The address and token are stored encrypted in the vault.")
        elif argv[0] == "forget":
            print("Removed." if forget(vault) else "Nothing was stored.")
        else:
            creds = load_creds(vault)
            if not creds:
                sys.exit("Not connected yet: python -m keystone.hass connect <address>")
            print(HomeAssistant(creds["url"], creds["token"]).states())
    except HassError as e:
        sys.exit("Home Assistant: " + str(e))
    finally:
        vault.close()


if __name__ == "__main__":
    main(sys.argv[1:])

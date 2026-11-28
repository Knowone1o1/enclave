"""Google Calendar: read (task 38a, 38b-1) and write (38b-2: add / move / change / delete,
always through the approval gate in tools.CalendarTools; delete is never automatic).

Off by default. Turn it on with "google_calendar": true in config.json, then connect once:

    python -m keystone.gcal connect path\\to\\client_secret.json

That opens Google's sign-in page in the browser. After you say yes, Google sends the
browser back to a tiny one-shot server on 127.0.0.1 (this computer only), and the
refresh token is stored ENCRYPTED in the vault (kind "gcal"), never in a file.

Only two Google hosts are ever contacted: oauth2.googleapis.com (tokens) and
www.googleapis.com (the calendar). Scope: calendar events only.

    python -m keystone.gcal test      list the next 7 days from Google
    python -m keystone.gcal forget    remove the stored token from the vault
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from . import netlog

KIND = "gcal"
# events only (read + write): no access to calendar settings or sharing
SCOPE = "https://www.googleapis.com/auth/calendar.events"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
TIMEOUT = 10  # seconds; the laptop must never hang on a slow network


class GoogleError(Exception):
    pass


# ---- stored credentials (encrypted vault item, never a file)
def load_creds(vault) -> dict | None:
    items = vault.items((KIND,))
    return json.loads(items[-1].text) if items else None


def save_creds(vault, creds: dict) -> None:
    forget(vault)
    vault.add(json.dumps(creds), kind=KIND)


def forget(vault) -> int:
    old = vault.items((KIND,))
    for m in old:
        vault.delete(m.id)
    return len(old)


def read_client_file(path: str) -> dict:
    """The JSON Google gives you for a 'Desktop app' OAuth client."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    c = data.get("installed") or data.get("web") or data
    if not c.get("client_id") or not c.get("client_secret"):
        raise GoogleError("That file has no client_id / client_secret. Download the JSON of a "
                          "'Desktop app' OAuth client from Google Cloud Console.")
    return {"client_id": c["client_id"], "client_secret": c["client_secret"]}


# ---- HTTP (one small function, replaced by a fake in tests)
def http_json(method: str, url: str, data: dict | None = None, headers: dict | None = None,
              body: dict | None = None) -> dict:
    """data = form fields (the token calls), body = a JSON body (writing events)."""
    headers = dict(headers or {})
    raw = urllib.parse.urlencode(data).encode() if data is not None else None
    if body is not None:
        raw = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=raw, method=method, headers=headers)
    try:
        with netlog.urlopen(req, "Google Calendar", timeout=TIMEOUT) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise GoogleError(f"Google said {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise GoogleError("can't reach Google (offline?)") from None


# ---- OAuth "installed app" flow with PKCE
def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return verifier, challenge.decode()


def auth_url(client_id: str, redirect_uri: str, challenge: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPE, "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state, "access_type": "offline", "prompt": "consent"})


def wait_for_code(open_url, state: str, timeout: int = 300) -> tuple[str, str]:
    """Serve exactly one redirect on 127.0.0.1:<random port>. Returns (code, redirect_uri).
    open_url(redirect_uri) is called with the redirect address and must open the browser."""
    got: dict = {}

    class One(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ok = q.get("state", [""])[0] == state and "code" in q
            if ok:
                got["code"] = q["code"][0]
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Enclave is connected. You can close this tab." if ok else
                              "Something went wrong - go back to Enclave.").encode())

        def log_message(self, *a):  # nothing in the console
            pass

    srv = HTTPServer(("127.0.0.1", 0), One)
    srv.timeout = 5
    redirect = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        open_url(redirect)
        end = time.time() + timeout
        while "code" not in got and time.time() < end:
            srv.handle_request()
    finally:
        srv.server_close()
    if "code" not in got:
        raise GoogleError("no answer from Google sign-in (timed out)")
    return got["code"], redirect


def connect(vault, client: dict, open_browser, http=http_json, waiter=wait_for_code) -> None:
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    code, redirect = waiter(lambda r: open_browser(auth_url(client["client_id"], r, challenge, state)),
                            state)
    tok = http("POST", TOKEN_URL, {
        "code": code, "client_id": client["client_id"], "client_secret": client["client_secret"],
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
    if not tok.get("refresh_token"):
        raise GoogleError("Google gave no refresh token; run connect again")
    save_creds(vault, {**client, "refresh_token": tok["refresh_token"]})


# ---- reading and writing events
class GoogleCalendar:
    """The primary Google Calendar. The access token lives in memory only.
    The write methods are only called by CalendarTools tools, after the user said yes."""

    def __init__(self, vault, http=http_json):
        self.vault, self.http = vault, http
        self._token, self._expires = None, 0.0

    def _access_token(self) -> str:
        if self._token and time.time() < self._expires - 60:
            return self._token
        c = load_creds(self.vault)
        if not c:
            raise GoogleError("not connected (run: python -m keystone.gcal connect)")
        tok = self.http("POST", TOKEN_URL, {
            "client_id": c["client_id"], "client_secret": c["client_secret"],
            "refresh_token": c["refresh_token"], "grant_type": "refresh_token"})
        if not tok.get("access_token"):
            raise GoogleError("Google refused the stored token; connect again")
        self._token, self._expires = tok["access_token"], time.time() + int(tok.get("expires_in", 3600))
        return self._token

    def event_rows(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        """[{id, title, start, end, all_day}] for events starting between start and end.
        Times are local and naive, like calendar.ics. `id` is Google's event id."""
        q = urllib.parse.urlencode({
            "timeMin": start.astimezone().isoformat(), "timeMax": end.astimezone().isoformat(),
            "singleEvents": "true", "orderBy": "startTime", "maxResults": 100})
        data = self.http("GET", EVENTS_URL + "?" + q,
                         headers={"Authorization": "Bearer " + self._access_token()})
        out = []
        for e in data.get("items", []):
            if e.get("status") == "cancelled":
                continue
            try:
                when, all_day = _when(e.get("start", {}))
            except (KeyError, ValueError):
                continue
            try:
                until, _ = _when(e.get("end", {}))
            except (KeyError, ValueError):
                until = when + (dt.timedelta(days=1) if all_day else dt.timedelta(hours=1))
            title = " ".join(str(e.get("summary") or "(no title)").split())
            out.append({"id": str(e.get("id") or ""), "title": title, "start": when,
                        "end": until, "all_day": all_day})
        return out

    def events(self, start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, str]]:
        """[(local start time, title)] for events starting between start and end (local, naive)."""
        return [(r["start"], r["title"]) for r in self.event_rows(start, end)]

    # ---- writing (38b-2)
    def _call(self, method: str, url: str, body: dict | None = None) -> dict:
        auth = {"Authorization": "Bearer " + self._access_token()}
        if body is None:
            return self.http(method, url, headers=auth)
        return self.http(method, url, headers=auth, body=body)

    @staticmethod
    def _url(event_id: str) -> str:
        return EVENTS_URL + "/" + urllib.parse.quote(str(event_id), safe="")

    def get(self, event_id: str) -> dict:
        """{id, title, start, end, all_day} of one event. Raises GoogleError."""
        e = self._call("GET", self._url(event_id))
        if e.get("status") == "cancelled":
            raise GoogleError("that event was deleted")
        try:
            start, all_day = _when(e.get("start", {}))
            end, _ = _when(e.get("end", {}))
        except (KeyError, ValueError):
            raise GoogleError("that event has no time I can read") from None
        return {"id": str(e.get("id") or event_id), "title": " ".join(str(e.get("summary") or "(no title)").split()),
                "start": start, "end": end, "all_day": all_day}

    def contact(self, event_id: str) -> dict | None:
        """Task 65: who to tell about a moved event: {"email", "name"} or None.
        The organiser, or (when you are the organiser) the first other person invited.
        Read only while building the "tell them" idea; nothing is stored."""
        e = self._call("GET", self._url(event_id))
        org = e.get("organizer") or {}
        people = [a for a in (e.get("attendees") or []) if isinstance(a, dict)]
        if not org.get("self") and _person(org):
            return _person(org)
        for a in people:
            if not a.get("self") and not a.get("resource") and not a.get("organizer") and _person(a):
                return _person(a)
        return None

    def add(self, title: str, start: dt.datetime, end: dt.datetime) -> str:
        """Create an event; returns Google's id."""
        e = self._call("POST", EVENTS_URL, {"summary": title, "start": _stamp(start), "end": _stamp(end)})
        return str(e.get("id") or "")

    def update(self, event_id: str, fields: dict) -> None:
        """Change only the given fields (PATCH): summary, start, end."""
        self._call("PATCH", self._url(event_id), fields)

    def delete(self, event_id: str) -> None:
        self._call("DELETE", self._url(event_id))


def _when(s: dict) -> tuple[dt.datetime, bool]:
    """(local naive time, all_day) from a Google start/end object. Raises KeyError/ValueError."""
    if "dateTime" in s:   # timed event -> local clock time, like calendar.ics
        t = dt.datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00"))
        return t.astimezone().replace(tzinfo=None), False
    return dt.datetime.fromisoformat(s["date"]), True   # all-day event


def _person(p: dict) -> dict | None:
    """{"email", "name"} for a real person, None for a shared calendar or a bad address."""
    email = " ".join(str(p.get("email") or "").split())
    if (email.count("@") != 1 or " " in email or "," in email
            or email.endswith(".calendar.google.com")):      # a group/room calendar, not a person
        return None
    name = " ".join(str(p.get("displayName") or "").split())[:60]
    return {"email": email, "name": name}


def _stamp(t: dt.datetime) -> dict:
    """A local naive time as Google wants it: with this computer's UTC offset."""
    return {"dateTime": t.astimezone().isoformat(timespec="seconds")}


def remote_for(cfg: dict, vault) -> GoogleCalendar | None:
    """The Google source for CalendarTools, or None (flag off, or never connected)."""
    if not cfg.get("google_calendar") or not load_creds(vault):
        return None
    return GoogleCalendar(vault)


def main(argv: list[str]) -> None:
    import getpass
    import os
    import webbrowser
    from .cli import HOME
    from .vault import Vault, WrongPin
    if not argv or argv[0] not in ("connect", "test", "forget") or (argv[0] == "connect" and len(argv) < 2):
        sys.exit(__doc__)
    try:
        vault = Vault(os.path.join(HOME, "vault.db"), getpass.getpass("PIN: "))
    except WrongPin as e:
        sys.exit(str(e))
    try:
        if argv[0] == "connect":
            client = read_client_file(argv[1])
            print("Opening Google sign-in in your browser...")
            connect(vault, client, webbrowser.open)
            print("Connected. You can delete the client_secret file now; Enclave keeps an "
                  "encrypted copy in the vault.")
        elif argv[0] == "forget":
            print("Removed." if forget(vault) else "Nothing was stored.")
        else:
            now = dt.datetime.now()
            rows = GoogleCalendar(vault).events(now, now + dt.timedelta(days=7))
            print("\n".join(f"{s:%a %d %b %H:%M} - {t}" for s, t in rows) or "No events.")
    except GoogleError as e:
        sys.exit("Google Calendar: " + str(e))
    finally:
        vault.close()


if __name__ == "__main__":
    main(sys.argv[1:])

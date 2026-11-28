"""Google Calendar read (task 38a). No network: a fake http function stands in for Google."""
import datetime as dt
import json
import os
import urllib.parse

from keystone import gcal
from keystone.tools import CalendarTools
from keystone.vault import Vault

CLIENT = {"client_id": "cid.apps.googleusercontent.com", "client_secret": "csecret"}


class FakeGoogle:
    def __init__(self, items=None, fail=False):
        self.items, self.fail, self.calls = items or [], fail, []

    def __call__(self, method, url, data=None, headers=None):
        self.calls.append((method, url, data, headers))
        if self.fail:
            raise gcal.GoogleError("can't reach Google (offline?)")
        if url == gcal.TOKEN_URL and data["grant_type"] == "authorization_code":
            return {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600}
        if url == gcal.TOKEN_URL:
            return {"access_token": "a2", "expires_in": 3600}
        assert url.startswith(gcal.EVENTS_URL + "?")
        assert headers == {"Authorization": "Bearer a2"}
        return {"items": self.items}


def tomorrow(h):
    return (dt.datetime.now() + dt.timedelta(days=1)).replace(hour=h, minute=0, second=0, microsecond=0)


def connected_vault(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    gcal.save_creds(v, {**CLIENT, "refresh_token": "r1"})
    return v


def test_connect_uses_pkce_and_stores_token_encrypted(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    opened = []

    def waiter(open_url, state):
        open_url("http://127.0.0.1:5555")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(opened[0]).query)
        assert q["state"] == [state] and q["code_challenge_method"] == ["S256"]
        assert q["scope"] == [gcal.SCOPE] and q["redirect_uri"] == ["http://127.0.0.1:5555"]
        return "the-code", "http://127.0.0.1:5555"

    fake = FakeGoogle()
    gcal.connect(v, CLIENT, opened.append, http=fake, waiter=waiter)
    sent = fake.calls[0][2]
    assert sent["code"] == "the-code" and sent["code_verifier"]
    assert gcal.load_creds(v)["refresh_token"] == "r1"
    v.close()
    raw = open(os.path.join(tmp, "v.db"), "rb").read()
    assert b"csecret" not in raw and b"refresh_token" not in raw   # only ciphertext on disk


def test_forget_and_not_connected(tmp):
    v = connected_vault(tmp)
    assert gcal.forget(v) == 1 and gcal.load_creds(v) is None
    assert gcal.remote_for({"google_calendar": True}, v) is None
    v.close()


def test_flag_off_by_default(tmp):
    v = connected_vault(tmp)
    assert gcal.remote_for({}, v) is None
    assert isinstance(gcal.remote_for({"google_calendar": True}, v), gcal.GoogleCalendar)
    v.close()


def test_events_parsed_and_merged_with_key_calendar(tmp):
    v = connected_vault(tmp)
    utc = tomorrow(10).astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    fake = FakeGoogle([
        {"summary": "Lecture\nmaths", "start": {"dateTime": utc}},
        {"summary": "Birthday", "start": {"date": tomorrow(0).date().isoformat()}},
        {"summary": "Gone", "status": "cancelled", "start": {"dateTime": utc}},
        {"summary": "Broken", "start": {}},
    ])
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Dentist", tomorrow(14).isoformat())     # in the key's calendar.ics
    cal.remote = gcal.GoogleCalendar(v, http=fake)
    out = cal.list_events(3)
    lines = out.splitlines()
    assert len(lines) == 3
    assert lines[0].endswith("Birthday") and "10:00 — Lecture maths" in lines[1]
    assert lines[2].endswith("Dentist")
    cal.list_events(3)                                     # access token is reused
    assert sum(1 for c in fake.calls if c[1] == gcal.TOKEN_URL) == 1
    v.close()


def test_offline_still_answers_from_key(tmp):
    v = connected_vault(tmp)
    cal = CalendarTools(os.path.join(tmp, "c.ics"), gcal.GoogleCalendar(v, http=FakeGoogle(fail=True)))
    cal.add_event("Dentist", tomorrow(14).isoformat())
    out = cal.list_events(3)
    assert "Dentist" in out and "not reachable" in out
    v.close()


def test_tool_list_unchanged_by_google(tmp):
    """Prefix caching: the tool schemas must be byte-identical with or without Google."""
    v = connected_vault(tmp)
    a = CalendarTools(os.path.join(tmp, "a.ics")).tools()
    b = CalendarTools(os.path.join(tmp, "b.ics"), gcal.GoogleCalendar(v, http=FakeGoogle())).tools()
    assert json.dumps([t.schema() for t in a]) == json.dumps([t.schema() for t in b])
    v.close()


def test_client_file_and_loopback_server(tmp):
    p = os.path.join(tmp, "client.json")
    with open(p, "w") as fh:
        json.dump({"installed": CLIENT}, fh)
    assert gcal.read_client_file(p) == CLIENT

    import threading
    import urllib.request

    def open_url(redirect):   # plays the browser coming back from Google
        def hit():
            try:
                urllib.request.urlopen(redirect + "/?state=bad&code=x", timeout=5)
            except Exception:      # wrong state -> 400, and the server keeps waiting
                pass
            urllib.request.urlopen(redirect + "/?state=s1&code=good", timeout=5).read()
        threading.Thread(target=hit, daemon=True).start()

    code, redirect = gcal.wait_for_code(open_url, "s1", timeout=20)
    assert code == "good" and redirect.startswith("http://127.0.0.1:")

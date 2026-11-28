"""Task 38b-2: add / move / change / delete work on Google Calendar events, through the
same approval gate. No network: a fake Google (a dict of events) answers the real
gcal.GoogleCalendar's HTTP calls."""
import datetime as dt
import json
import os
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import keystone.web as web
from keystone import gcal
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

MODELS = {"fast": "mock", "smart": "mock"}
CLIENT = {"client_id": "cid", "client_secret": "cs", "refresh_token": "r1"}


def tomorrow(h, m=0):
    return (dt.datetime.now() + dt.timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)


def stamp(t):
    return {"dateTime": t.astimezone().isoformat()}


class FakeGoogle:
    """Google's events API for one primary calendar, in memory."""

    def __init__(self, fail=False):
        self.events, self.fail, self.writes, self.n = {}, fail, [], 0

    def put(self, id_, title, start, mins=60):
        self.events[id_] = {"id": id_, "summary": title, "start": stamp(start),
                            "end": stamp(start + dt.timedelta(minutes=mins))}

    def __call__(self, method, url, data=None, headers=None, body=None):
        if self.fail:
            raise gcal.GoogleError("can't reach Google (offline?)")
        if url == gcal.TOKEN_URL:
            return {"access_token": "a1", "expires_in": 3600}
        assert headers == {"Authorization": "Bearer a1"}
        assert url.startswith(gcal.EVENTS_URL)
        rest = url[len(gcal.EVENTS_URL):]
        if method == "GET" and rest.startswith("?"):
            return {"items": list(self.events.values())}
        if method != "GET":
            self.writes.append((method, rest, body))
        if method == "POST" and rest == "":
            self.n += 1
            ev = {"id": f"new{self.n}", **body}
            self.events[ev["id"]] = ev
            return ev
        eid = urllib.parse.unquote(rest.lstrip("/"))
        if eid not in self.events:
            raise gcal.GoogleError("Google said 404")
        if method == "GET":
            return self.events[eid]
        if method == "PATCH":
            self.events[eid].update(body)
            return self.events[eid]
        if method == "DELETE":
            del self.events[eid]
            return {}
        raise AssertionError((method, url))


def start_of(ev):
    return dt.datetime.fromisoformat(ev["dateTime"]).astimezone().replace(tzinfo=None)


@pytest.fixture
def g(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    gcal.save_creds(v, CLIENT)
    fake = FakeGoogle()
    fake.put("abc123", "Team sync", tomorrow(9), 30)
    cal = CalendarTools(os.path.join(tmp, "c.ics"), gcal.GoogleCalendar(v, http=fake))
    yield cal, fake
    v.close()


def test_move_google_event_keeps_its_length(g):
    cal, fake = g
    out = cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    assert out.startswith("Moved 'Team sync' to") and "Google Calendar" in out
    ev = fake.events["abc123"]
    assert start_of(ev["start"]) == tomorrow(10) and start_of(ev["end"]) == tomorrow(10, 30)
    assert [w[0] for w in fake.writes] == ["PATCH"]
    assert "Team sync" not in open(cal.path).read()        # nothing copied into calendar.ics


def test_change_google_event_title_and_length(g):
    cal, fake = g
    out = cal.change_event("gcal:abc123", new_title="Sync\nwith Ana", duration_minutes=45)
    assert "renamed to 'Sync with Ana'" in out and "now 45 min" in out
    ev = fake.events["abc123"]
    assert ev["summary"] == "Sync with Ana" and start_of(ev["end"]) == tomorrow(9, 45)
    assert set(fake.writes[0][2]) == {"summary", "end"}      # only what changed is sent


def test_delete_google_event_and_delete_is_never_automatic(g):
    cal, fake = g
    assert {t.name: t for t in cal.tools()}["delete_event"].never_auto
    out = cal.delete_event("gcal:abc123")
    assert out.startswith("Deleted 'Team sync'") and "abc123" not in fake.events
    assert [w[0] for w in fake.writes] == ["DELETE"]


def test_add_event_goes_to_google_when_on(g):
    cal, fake = g
    out = cal.add_event("Dentist", tomorrow(14).isoformat(), 30)
    assert out.startswith("Added 'Dentist'") and "Google Calendar" in out
    method, _, body = fake.writes[0]
    assert method == "POST" and body["summary"] == "Dentist"
    assert start_of(body["end"]) == tomorrow(14, 30)
    assert "Dentist" not in open(cal.path).read()
    again = cal.add_event("dentist", tomorrow(14).isoformat(), 30)   # no double
    assert "already in your Google Calendar" in again and len(fake.writes) == 1


def test_add_event_offline_goes_to_key_calendar(g):
    cal, fake = g
    fake.fail = True
    out = cal.add_event("Dentist", tomorrow(14).isoformat())
    assert "not reachable" in out and "SUMMARY:Dentist" in open(cal.path).read()


def test_title_only_in_google_is_found_there(g):
    cal, fake = g
    cal.move_event("team sync", tomorrow(11).isoformat())
    assert start_of(fake.events["abc123"]["start"]) == tomorrow(11)


def test_key_calendar_wins_for_a_plain_title(tmp, g):
    cal, fake = g
    remote, cal.remote = cal.remote, None
    cal.add_event("Team sync", tomorrow(16).isoformat())    # a copy in calendar.ics
    cal.remote = remote
    cal.move_event("Team sync", tomorrow(17).isoformat())
    assert fake.writes == [] and "DTSTART:" + tomorrow(17).strftime("%Y%m%dT%H%M%S") in open(cal.path).read()


def test_two_google_events_with_one_title_ask_for_the_id(g):
    cal, fake = g
    fake.put("xyz", "Team sync", tomorrow(15))
    with pytest.raises(LookupError, match="gcal:abc123.*gcal:xyz|gcal:xyz.*gcal:abc123"):
        cal.move_event("Team sync", tomorrow(11).isoformat())
    assert fake.writes == []


def test_google_id_with_google_off_changes_nothing(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    before = open(cal.path).read()
    with pytest.raises(LookupError, match="Google Calendar is off"):
        cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    assert open(cal.path).read() == before


def test_approval_card_shows_the_google_event_name(g):
    cal, _ = g
    assert cal.label("gcal:abc123") == f"Team sync ({tomorrow(9):%a %d %b %H:%M}, Google)"
    assert cal.label("gcal:nope") is None


@pytest.mark.parametrize("name,args", [
    ("add_event", {"title": "Dentist", "start": "2030-01-02T14:00"}),
    ("move_event", {"title_or_id": "gcal:abc123", "new_start": "2030-01-02T10:00"}),
    ("change_event", {"title_or_id": "gcal:abc123", "new_title": "Renamed"}),
    ("delete_event", {"title_or_id": "gcal:abc123"}),
])
def test_denied_means_google_is_never_written(tmp, g, name, args):
    cal, fake = g
    asked = []
    llm = MockLLM([{"content": "", "tool_calls": [{"name": name, "arguments": args}]},
                   {"content": "Okay, left it.", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "a.db"), "1"), MODELS, cal.tools(),
              approve=lambda t, _a: asked.append(t) or False)
    out = a.ask("change my calendar")
    assert asked == [name] and out["actions"][0]["result"] == "The user declined this action."
    assert fake.writes == [] and fake.events["abc123"]["summary"] == "Team sync"


def test_do_it_on_a_google_move_idea_moves_it_in_google(tmp, g):
    cal, fake = g
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        app.vault, app.calendar, app.llm = cal.remote.vault, cal, MockLLM([])
        app.agent = Agent(app.llm, app.vault, {"fast": "mock"}, cal.tools(), app._approve)
        app.ready = True
        new = tomorrow(10).strftime("%Y-%m-%dT%H:%M")
        app.suggestions = [{"id": "s1", "kind": "short_sleep", "text": "Move Team sync to 10:00?",
                            "tool": {"name": "move_event",
                                     "arguments": {"title_or_id": "gcal:abc123", "new_start": new}}}]
        req = urllib.request.Request(f"http://{app.host}/api/suggestion/do",
                                     data=json.dumps({"id": "s1"}).encode(), method="POST",
                                     headers={"X-Enclave-Token": app.token,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            events = [json.loads(line) for line in r]
        assert [e["type"] for e in events] == ["done"] and events[0]["ok"] is True
        assert start_of(fake.events["abc123"]["start"]) == tomorrow(10)
    finally:
        app.vault = None            # the fixture closes it
        srv.shutdown()

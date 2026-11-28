"""Task 80: the Allow card says where a calendar change lands — "Only on your key", or
"Also in your Google Calendar (sent to Google)". Plain Python, no model, no network."""
import os
import queue
import threading

import pytest

import keystone.web as web
from keystone import gcal
from keystone.tools import CalendarTools
from keystone.vault import Vault

from test_gcal_write import CLIENT, FakeGoogle, tomorrow

KEY, GOOGLE = CalendarTools.WHERE_KEY, CalendarTools.WHERE_GOOGLE


class Counting:
    """Wraps the fake Google and counts every call, to prove where() makes none."""

    def __init__(self, fake):
        self.fake, self.calls = fake, 0

    def __call__(self, *a, **kw):
        self.calls += 1
        return self.fake(*a, **kw)


@pytest.fixture
def google_on(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    gcal.save_creds(v, CLIENT)
    fake = FakeGoogle()
    fake.put("abc123", "Team sync", tomorrow(9), 30)
    http = Counting(fake)
    cal = CalendarTools(os.path.join(tmp, "c.ics"), gcal.GoogleCalendar(v, http=http))
    yield cal, http
    v.close()


def _key_event(cal, title, when):
    """Put an event in the key's own calendar file (add_event would go to Google)."""
    remote, cal.remote = cal.remote, None
    cal.add_event(title, when.isoformat(), 60)
    cal.remote = remote
    return cal._events()[-1]["UID"]


def test_google_on_add_and_move_say_google(google_on):
    cal, http = google_on
    assert cal.where("add_event", {"title": "Run", "start": "2026-11-27T07:00"}) == GOOGLE
    assert cal.where("add_events", {"events": []}) == GOOGLE
    assert cal.where("move_event", {"title_or_id": "gcal:abc123", "new_start": "x"}) == GOOGLE
    assert cal.where("delete_event", {"title_or_id": "Team sync"}) == GOOGLE  # not on the key
    assert http.calls == 0                                # no call to Google to decide


def test_google_on_but_event_on_the_key_says_key(google_on):
    cal, http = google_on
    uid = _key_event(cal, "Intervals 6x800m", tomorrow(7))
    assert cal.where("move_event", {"title_or_id": uid, "new_start": "x"}) == KEY
    assert cal.where("change_event", {"title_or_id": "intervals 6x800m"}) == KEY
    assert http.calls == 0


def test_google_off_says_only_on_your_key(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    assert cal.where("add_event", {"title": "Run", "start": "2026-11-27T07:00"}) == KEY
    assert cal.where("move_event", {"title_or_id": "anything", "new_start": "x"}) == KEY


def test_non_calendar_and_phone_events_get_no_line(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    assert cal.where("write_file", {"path": "a.txt"}) is None
    assert cal.where("list_events", {}) is None           # read-only
    assert cal.where("move_event", {"title_or_id": "phone:7", "new_start": "x"}) is None


def _app(cal):
    app = web.App.__new__(web.App)
    app.pending, app.preapproved, app.agent, app.vault, app.expired = {}, None, None, None, []
    app.calendar, app.events = cal, queue.Queue()
    app.tool_needs_pin = lambda tool: False
    return app


def test_single_card_carries_where_and_args_are_unchanged(google_on):
    cal, _ = google_on
    app = _app(cal)
    args = {"title_or_id": "gcal:abc123", "new_start": tomorrow(10).isoformat()}
    t = threading.Thread(target=lambda: app._approve("move_event", dict(args)), daemon=True)
    t.start()
    ev = app.events.get(timeout=5)
    assert ev["where"] == GOOGLE and ev["args"] == args
    app.answer(ev["id"], False); t.join(5)


def test_non_calendar_card_has_no_where(tmp):
    app = _app(CalendarTools(os.path.join(tmp, "c.ics")))
    t = threading.Thread(target=lambda: app._approve("write_file", {"path": "a.txt"}), daemon=True)
    t.start()
    ev = app.events.get(timeout=5)
    assert "where" not in ev
    app.answer(ev["id"], False); t.join(5)


def test_list_card_has_one_where_per_item(google_on):
    cal, _ = google_on
    uid = _key_event(cal, "Intervals 6x800m", tomorrow(7))
    app = _app(cal)
    calls = [("move_event", {"title_or_id": uid, "new_start": tomorrow(8).isoformat()}),
             ("move_event", {"title_or_id": "gcal:abc123", "new_start": tomorrow(10).isoformat()}),
             ("write_file", {"path": "a.txt"})]
    out = {}
    t = threading.Thread(target=lambda: out.update(r=app._approve_many(calls)), daemon=True)
    t.start()
    ev = app.events.get(timeout=5)
    assert [it.get("where") for it in ev["items"]] == [KEY, GOOGLE, None]
    app.answer(ev["id"], False); t.join(5)
    assert out["r"] == [False, False, False]              # nothing ran: gate unchanged


def test_window_shows_the_where_line():
    body = open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"),
                encoding="utf-8").read()
    assert 'class="where meta"' in body and "esc(it.where)" in body

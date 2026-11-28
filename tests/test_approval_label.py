"""Approval cards name the event ("Intervals 6x800m (Mon 23 Nov 07:00)"), never its id."""
import os
import queue
import threading

import keystone.web as web
from keystone.tools import CalendarTools


def test_label_finds_event_by_id_and_title(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Intervals 6x800m", "2026-11-23T07:00", 60)
    uid = cal._events()[0]["UID"]
    assert cal.label(uid) == "Intervals 6x800m (Mon 23 Nov 07:00)"
    assert cal.label("intervals 6x800m") == "Intervals 6x800m (Mon 23 Nov 07:00)"
    assert cal.label("nope") is None


def test_approve_event_carries_the_name(tmp):
    app = web.App.__new__(web.App)
    app.pending, app.preapproved, app.agent, app.vault = {}, None, None, None
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.calendar.add_event("Intervals 6x800m", "2026-11-23T07:00", 60)
    uid = app.calendar._events()[0]["UID"]
    app.events = queue.Queue()
    app.tool_needs_pin = lambda tool: False
    t = threading.Thread(target=lambda: app._approve("delete_event", {"title_or_id": uid}), daemon=True)
    t.start()
    ev = app.events.get(timeout=5)
    assert ev["label"] == "Intervals 6x800m (Mon 23 Nov 07:00)"
    assert ev["args"] == {"title_or_id": uid}          # what runs is unchanged
    app.answer(ev["id"], False); t.join(5)


def test_window_shows_label_instead_of_id():
    body = open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"), encoding="utf-8").read()
    assert "ev.label ? { ...ev.args, title_or_id: ev.label }" in body

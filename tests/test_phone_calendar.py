"""Task 60: the paired phone sends its calendar; Enclave reads it but never changes it."""
import datetime as dt
import os

import keystone.web as web
from keystone import phone_calendar, proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

TOMORROW = (dt.date.today() + dt.timedelta(days=1)).isoformat()


def _send():
    return {"source": "enclave-android", "version": 1, "events": [
        {"id": "41-1", "title": "Team standup", "start": f"{TOMORROW}T08:30",
         "end": f"{TOMORROW}T09:00", "calendar": "Work"},
        {"id": "42-1", "title": "Dentist\r\nINJECT", "start": f"{TOMORROW}T14:00",
         "end": f"{TOMORROW}T14:30"},
        {"id": "43-1", "title": "Holiday", "start": f"{TOMORROW}T00:00",
         "end": f"{TOMORROW}T23:59", "all_day": True},
        {"id": "bad", "title": "no time"},
        "junk",
    ]}


def test_parse_keeps_titles_on_one_line_and_skips_bad_events():
    ev = phone_calendar.parse(_send())
    assert [e["title"] for e in ev] == ["Holiday", "Team standup", "Dentist INJECT"]
    assert ev[1]["start"] == dt.datetime.fromisoformat(f"{TOMORROW}T08:30")
    try:
        phone_calendar.parse({"days": []})
        assert False
    except ValueError:
        pass


def test_store_is_encrypted_and_replaced(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        phone_calendar.store(v, phone_calendar.parse(_send()))
        phone_calendar.store(v, phone_calendar.parse(_send()))
        assert len(v.all(phone_calendar.KIND)) == 1
        raw = open(os.path.join(tmp, "v.db"), "rb").read()
        assert b"Team standup" not in raw                       # encrypted at rest
        events, sent = phone_calendar.load(v)
        assert len(events) == 3 and sent is not None
        assert not v.items()                                    # not a memory
    finally:
        v.close()


def _cal(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.phone = phone_calendar.parse(_send())
    return cal


def test_listed_and_read_only(tmp):
    cal = _cal(tmp)
    listed = cal.list_events(3)
    assert "Team standup (phone)" in listed and "Holiday (all day, phone)" in listed
    msg = cal.move_event("Team standup", f"{TOMORROW}T10:00")
    assert "phone's calendar" in msg
    assert "phone's calendar" in cal.delete_event("phone:41-1")
    assert "phone's calendar" in cal.change_event("phone:41-1", new_title="x")
    assert "(phone)" in cal.label("phone:41-1") or "phone" in cal.label("phone:41-1")
    # an event with the same title on the key is still the key's
    cal.add_event("Team standup", f"{TOMORROW}T16:00")
    assert cal.move_event("Team standup", f"{TOMORROW}T17:00").startswith("Moved")


def test_ideas_see_phone_events_but_offer_no_do_it(tmp):
    cal = _cal(tmp)
    ev = proactive.events_between(cal, dt.date.today(), dt.date.today() + dt.timedelta(days=2))
    phone = [e for e in ev if e.get("source") == "phone"]
    assert {e["title"] for e in phone} == {"Team standup", "Dentist INJECT"}   # all-day skipped
    assert all(e["uid"].startswith("phone:") for e in phone)
    assert proactive._on_phone({"name": "move_event", "arguments": {"title_or_id": "phone:41-1"}})
    assert not proactive._on_phone({"name": "move_event", "arguments": {"title_or_id": "abc@keystone"}})


def test_run_check_drops_the_action_for_a_phone_event(tmp, monkeypatch):
    cal = _cal(tmp)
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        issue = {"kind": "calendar", "fact": "Move 'Team standup' to 09:30?",
                 "tool": {"name": "move_event", "arguments": {"title_or_id": "phone:41-1",
                                                               "new_start": f"{TOMORROW}T09:30"}}}
        monkeypatch.setattr(proactive, "find_issues", lambda *a, **k: [issue])
        out = proactive.run_check(v, cal, MockLLM([]), "m")
        assert out and "tool" not in out[0] and "phone's calendar" in out[0]["ask"] + out[0]["text"]
    finally:
        v.close()


def test_endpoint_stores_and_rechecks(tmp, monkeypatch):
    a = web.App({"models": {"fast": "m"}, "files_root": tmp})
    assert a.api_phone_calendar(_send())[0] == 409                 # locked
    a.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        a.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
        checks = []
        monkeypatch.setattr(a, "check_soon", lambda *x, **k: checks.append(1))
        assert a.api_phone_calendar({"nope": 1})[0] == 400
        code, out = a.api_phone_calendar(_send())
        assert code == 200 and out == {"events": 3} and checks == [1]
        assert len(a.calendar.phone) == 3 and a.phone_calendar_sent
        assert len(phone_calendar.load(a.vault)[0]) == 3
    finally:
        a.vault.close()

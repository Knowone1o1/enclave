"""Task 65: after Enclave moves a Google meeting with other people, the next check offers a
draft note to the organiser (mail_draft: approval card, saved to Drafts, never sent).
No network: the fake Google from test_gcal_write and the fake IMAP server from test_mail_draft."""
import datetime as dt
import email
import email.policy
import os

import pytest

import keystone.web as web
from keystone import gcal, mail, proactive
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault
from test_gcal_write import CLIENT, FakeGoogle, tomorrow
from test_mail_draft import CREDS, connect_to, server  # noqa: F401  (server is a pytest fixture)

ANNA = {"email": "anna@uni.example", "displayName": "Anna Rossi"}
ME = {"email": "sam@example.org", "self": True}


@pytest.fixture
def g(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    gcal.save_creds(v, CLIENT)
    mail.save_creds(v, CREDS)
    fake = FakeGoogle()
    fake.put("abc123", "Team sync", tomorrow(9), 30)
    fake.events["abc123"].update(organizer=ANNA, attendees=[ME, {**ANNA, "organizer": True}])
    cal = CalendarTools(os.path.join(tmp, "c.ics"), gcal.GoogleCalendar(v, http=fake))
    yield v, cal, fake
    v.close()


def ideas(v, cal, mail_on=True):
    return proactive.run_check(v, cal, MockLLM([]), "mock", mail_on=mail_on)


def note(found):
    return next((i for i in found if i["kind"] == "moved_note"), None)


# ---- who to tell (gcal.contact)
def test_contact_is_the_organiser(g):
    _, cal, _ = g
    assert cal.remote.contact("abc123") == {"email": "anna@uni.example", "name": "Anna Rossi"}


def test_contact_when_you_organise_is_the_first_other_person(g):
    _, cal, fake = g
    fake.events["abc123"].update(
        organizer={**ME},
        attendees=[{**ME, "organizer": True}, {"email": "room1@resource.calendar.google.com",
                                               "resource": True},
                   {"email": "marco@uni.example"}, ANNA])
    assert cal.remote.contact("abc123") == {"email": "marco@uni.example", "name": ""}


def test_contact_none_when_nobody_else_is_invited(g):
    _, cal, fake = g
    fake.events["abc123"].update(organizer={**ME}, attendees=[ME])
    assert cal.remote.contact("abc123") is None
    fake.events["abc123"].pop("attendees")
    fake.events["abc123"]["organizer"] = {"email": "team@group.calendar.google.com"}
    assert cal.remote.contact("abc123") is None          # a shared calendar, not a person


# ---- the idea
def test_move_then_check_offers_a_draft_to_the_organiser(g):
    v, cal, _ = g
    assert note(ideas(v, cal)) is None                    # nothing moved yet
    cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    n = note(ideas(v, cal))
    assert n["text"] == "You moved 'Team sync' to 10:00. Draft a note to Anna Rossi (anna@uni.example)?"
    args = n["tool"]["arguments"]
    assert n["tool"]["name"] == "mail_draft"
    assert args["to"] == "anna@uni.example" and args["subject"] == "Moved: Team sync"
    assert args["body"].startswith("Hi Anna,") and "Team sync to tomorrow at 10:00" in args["body"]
    assert n["id"] == note(ideas(v, cal))["id"]           # same id next round (stays done)


def test_email_off_means_no_idea(g):
    v, cal, _ = g
    cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    assert note(ideas(v, cal, mail_on=False)) is None


def test_no_other_person_means_no_idea(g):
    v, cal, fake = g
    fake.events["abc123"].update(organizer={**ME}, attendees=[ME])
    cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    assert note(ideas(v, cal)) is None


def test_key_calendar_move_means_no_idea(g):
    v, cal, _ = g
    remote, cal.remote = cal.remote, None
    cal.add_event("Dentist", tomorrow(15).isoformat())
    cal.remote = remote
    cal.move_event("Dentist", tomorrow(16).isoformat())   # the key's calendar wins for a title
    assert cal.moved == [] and note(ideas(v, cal)) is None


def test_offline_google_means_no_idea_and_no_error(g):
    v, cal, fake = g
    cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    fake.fail = True
    assert note(ideas(v, cal)) is None


def test_a_move_into_the_past_is_forgotten(g):
    v, cal, _ = g
    cal.move_event("gcal:abc123", (dt.datetime.now() - dt.timedelta(hours=2)).isoformat())
    assert note(ideas(v, cal)) is None


def test_nothing_new_is_stored_in_the_vault(g):
    v, cal, _ = g
    before = len(v.items())
    cal.move_event("gcal:abc123", tomorrow(10).isoformat())
    ideas(v, cal)
    assert len(v.items()) == before


# ---- Do it on the idea: Allow -> one draft, Don't allow -> nothing
def _app(tmp, v, cal, srv):
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault, app.calendar, app.llm = v, cal, MockLLM([])
    tools = cal.tools() + [mail.tool(v, connect_to(srv)), mail.draft_tool(v, connect_to(srv))]
    app.agent = Agent(app.llm, v, {"fast": "mock"}, tools, app._approve)
    app.ready = True
    return app


def _do_it(app, allow):
    app.check()
    s = next(s for s in app.suggestions if s["kind"] == "moved_note")
    status, q = app.api_do({"id": s["id"]})
    assert status == 200
    ev = q.get(timeout=10)
    assert ev["type"] == "approve" and ev["tool"] == "mail_draft"   # never_auto: always asked
    app.answer(ev["id"], allow)
    done = q.get(timeout=10)
    return s, done


@pytest.mark.parametrize("allow", [True, False])
def test_do_it_saves_one_draft_only_after_allow(tmp, g, server, allow):  # noqa: F811
    v, cal, _ = g
    app = _app(tmp, v, cal, server)
    try:
        cal.move_event("gcal:abc123", tomorrow(10).isoformat())
        s, done = _do_it(app, allow)
        assert done["type"] == "done" and done["ok"] is allow
        if not allow:
            assert server.appended == [] and server.connections == 0
            return
        assert len(server.appended) == 1 and s.get("done")
        folder, flags, raw = server.appended[0]
        assert folder == "[Gmail]/Drafts" and flags == "(\\Draft)"
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        assert msg["To"] == "anna@uni.example" and msg["Subject"] == "Moved: Team sync"
        assert "APPEND" in server.commands and "NOT sent" in done["result"]
    finally:
        app.vault = None                # the fixture closes it


def test_check_without_mail_tools_offers_no_note(tmp, g):
    v, cal, _ = g
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault, app.calendar, app.llm = v, cal, MockLLM([])
    app.agent = Agent(app.llm, v, {"fast": "mock"}, cal.tools(), app._approve)   # "email" off
    try:
        cal.move_event("gcal:abc123", tomorrow(10).isoformat())
        app.check()
        assert all(s["kind"] != "moved_note" for s in app.suggestions)
    finally:
        app.vault = None

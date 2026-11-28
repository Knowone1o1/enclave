"""Task 7a: standing rules — parse, refuse forbidden actions, confirm (PIN when "Ask for my PIN" is on), saved/listed."""
import datetime as dt
import json
import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone import rules
from keystone.rules import RuleRefused, check_allowed, describe, list_rules, parse_rule, save_rule
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 22, 14, 5)


# ---------------- parse
def test_parse_sleep_rule():
    r = parse_rule("If I sleep under 6h, block my first hour.", NOW)
    assert r["trigger"] == "check"
    assert r["condition"] == {"metric": "sleep_hours", "op": "lt", "value": 6.0}
    assert r["action"] == {"name": "add_event", "arguments": {
        "title": "Slow start", "start": "{date}T08:00", "duration_minutes": 60}}
    assert r["created"] == "2026-11-22T14:05" and len(r["id"]) == 8
    assert "under 6 h" in describe(r) and "08:00" in describe(r)


@pytest.mark.parametrize("text,hours,minutes,start", [
    ("if I slept less than 6.5 hours block my first 90 min", 6.5, 90, "08:00"),
    ("when I get below 5 hrs of sleep, then block the first 2 hours at 7:30", 5.0, 120, "07:30"),
    ("whenever i sleep fewer than 7h, block my first 30 minutes of the day from 9am", 7.0, 30, "09:00"),
])
def test_parse_sleep_variants(text, hours, minutes, start):
    r = parse_rule(text, NOW)
    assert r["condition"]["value"] == hours
    assert r["action"]["arguments"]["duration_minutes"] == minutes
    assert r["action"]["arguments"]["start"] == "{date}T" + start


def test_parse_early_meeting_rule():
    r = parse_rule("if a meeting is before 9:00, move it to 10", NOW)
    assert r["condition"] == {"metric": "first_event_start", "op": "lt", "value": "09:00"}
    assert r["action"] == {"name": "move_event", "arguments": {
        "title_or_id": "{event}", "new_start": "{date}T10:00"}}
    same = parse_rule("when my first meeting starts before 8.30am, move it", NOW)
    assert same["action"]["arguments"]["new_start"] == "{date}T08:30"
    assert "before 08:30" in describe(same)


@pytest.mark.parametrize("text", [
    "", "remind me to drink water", "if it rains, block my first hour",
    "if I sleep under 30h, block my first hour",          # silly number
    "if I sleep under 6h, block my first 5 hours",        # block too long
    "if a meeting is before 25:00, move it",              # bad time
    "if a meeting is before 10:00, move it to 9:00",      # moving earlier makes no sense
])
def test_unknown_or_bad_sentences_are_refused(text):
    with pytest.raises(RuleRefused):
        parse_rule(text, NOW)


# ---------------- forbidden actions
@pytest.mark.parametrize("text", [
    "if I sleep under 6h, send a message to my boss",
    "if a meeting is before 9:00, delete it",
    "if a meeting is before 9:00, cancel it",
    "if I sleep under 6h, pay for a taxi",
    "if I sleep under 6h, set an alarm",
    "if I sleep under 6h, lock the door",
    "if I sleep under 6h, email Anna and block my first hour",   # hidden in a valid rule
])
def test_forbidden_actions_are_refused(text):
    with pytest.raises(RuleRefused) as e:
        parse_rule(text, NOW)
    assert "never" in str(e.value)


def test_forbidden_tool_in_a_built_rule_is_refused(tmp):
    base = parse_rule("if I sleep under 6h, block my first hour", NOW)
    for name in ("delete_event", "send_message", "write_file", "pay", "set_alarm"):
        bad = {**base, "action": {"name": name, "arguments": {}}}
        with pytest.raises(RuleRefused):
            check_allowed(bad)
    # a tool marked never_auto is refused even if someone adds it to ALLOWED_TOOLS
    cal_tools = CalendarTools(os.path.join(tmp, "c.ics")).tools()
    never = next(t for t in cal_tools if t.never_auto)
    rules.ALLOWED_TOOLS.add(never.name)
    try:
        with pytest.raises(RuleRefused):
            check_allowed({**base, "action": {"name": never.name, "arguments": {}}}, cal_tools)
    finally:
        rules.ALLOWED_TOOLS.discard(never.name)


# ---------------- PIN + vault
def test_save_and_list_from_vault(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        r = parse_rule("if I sleep under 6h, block my first hour", NOW)
        save_rule(v, r)
        r2 = parse_rule("if a meeting is before 9:00, move it", NOW)
        save_rule(v, r2)
        got = list_rules(v)
        assert [g["id"] for g in got] == [r["id"], r2["id"]]
        assert got[0]["action"] == r["action"]
        # stored encrypted: the sentence is not in the file as plain text
        with open(v.path, "rb") as fh:
            assert b"block my first hour" not in fh.read()
        # a bad or forbidden row in the vault is skipped, never returned
        v.add("not json", kind="rule")
        v.add(json.dumps({**r, "action": {"name": "delete_event", "arguments": {}}}), kind="rule")
        assert len(list_rules(v)) == 2
    finally:
        v.close()
    # still readable after a re-unlock
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        assert len(list_rules(v)) == 2
    finally:
        v.close()


# ---------------- endpoints
def test_rule_endpoints(tmp, monkeypatch):
    monkeypatch.setattr(web, "HOME", tmp)        # wrong-PIN counter goes in the temp folder
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(path, body=None, token=app.token):
        req = urllib.request.Request(
            f"http://{app.host}{path}", method="POST" if body is not None else "GET",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Enclave-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    text = "if I sleep under 6h, block my first hour"
    app.vault = None
    try:
        assert call("/api/rules", token="wrong")[0] == 403
        assert call("/api/rules")[0] == 409                              # locked
        assert call("/api/rules", {"text": text})[0] == 409

        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        code, body = call("/api/rules/preview", {"text": text})
        assert code == 200 and "without asking" in body["summary"]
        assert call("/api/rules")[1] == {"rules": []}                   # preview saves nothing

        assert call("/api/rules", {"text": "if I sleep under 6h, send a text"})[0] == 400
        # a rule object sent by the browser is ignored; only the sentence counts
        app.vault.set_setting("pin_for", "rules")                       # user chose: rules need the PIN
        assert call("/api/rules", {"text": text})[0] == 401
        assert call("/api/rules", {"text": text, "pin": "9999"})[0] == 401
        assert call("/api/rules")[1] == {"rules": []}
        code, body = call("/api/rules", {"text": text, "pin": "1234",
                                         "rule": {"action": {"name": "delete_event"}}})
        assert code == 200 and body["rule"]["action"]["name"] == "add_event"
        listed = call("/api/rules")[1]["rules"]
        assert len(listed) == 1 and listed[0]["action"]["name"] == "add_event"
        assert listed[0]["summary"].startswith("When you slept under 6 h")
        app.vault.set_setting("pin_for", "")                            # default: no PIN, confirm only
        assert call("/api/rules", {"text": "if a meeting is before 9:00, move it to 10"})[0] == 200
    finally:
        srv.shutdown()
        if app.vault:
            app.vault.close()

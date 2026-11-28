"""Task 7d: the "Done for you" card — one plain line per rule run today, in the window's
"For you" panel and on the phone's ideas route. MockLLM only: no model, no network."""
import datetime as dt
import json
import os
import re

import keystone.web as web
from keystone import rules
from keystone.llm import MockLLM
from keystone.rules import parse_rule, run_line, run_rules, save_rule

from test_phone_chat import phone_app  # noqa: F401  (fixture: unlocked App + paired phone)
from test_phone_link import call
from test_rules_run import MORNING, TODAY, _sleep, cal, vault  # noqa: F401  (fixtures)

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "keystone", "ui", "index.html")


# ---------------- the line itself (plain Python, no model)
def test_sleep_rule_run_gives_a_plain_line(vault, cal):
    save_rule(vault, parse_rule("if I sleep under 6h, block my first hour", MORNING), cal.tools())
    _sleep(vault, 5.2)
    made = run_rules(vault, cal, cal.tools(), MORNING)
    assert made[0]["seen"] == 5.2                              # what the rule saw is logged
    assert run_line(made[0]) == 'Blocked 08:00–09:00 ("Slow start") because you slept 5.2 h.'


def test_move_rule_run_gives_a_plain_line(vault, cal):
    cal.add_event("Standup", f"{TODAY}T08:00", 30)
    save_rule(vault, parse_rule("if my first meeting is before 9:00, move it to 10:00", MORNING),
              cal.tools())
    made = run_rules(vault, cal, cal.tools(), MORNING)
    assert len(made) == 1 and made[0]["seen"] == "08:00"
    assert run_line(made[0]) == "Moved your first meeting to 10:00 because it started at 08:00."


def test_failed_and_old_runs_still_read_well():
    failed = {"tool": "add_event", "ok": False, "seen": 5.0,
              "arguments": {"title": "Slow start", "start": f"{TODAY}T08:00",
                            "duration_minutes": 30}}
    assert run_line(failed).startswith("Didn't work: Blocked 08:00–08:30")
    old = {"tool": "add_event", "ok": True,                    # logged before 7d: no "seen"
           "arguments": {"start": f"{TODAY}T08:00", "duration_minutes": 60}}
    assert run_line(old) == "Blocked 08:00–09:00."
    assert run_line({"tool": "move_event", "ok": True, "arguments": {}}) == "Ran move_event."


# ---------------- through the App and the phone route
def _run_today(app):
    today = dt.date.today().isoformat()
    save_rule(app.vault, parse_rule("if I sleep under 6h, block my first hour at 23:59",
                                    dt.datetime.now()), app.calendar.tools())
    app.vault.add(json.dumps({"date": today, "sleep_hours": 5.2}), kind="health")
    rules.run_rules(app.vault, app.calendar, app.calendar.tools())


def test_window_ideas_have_the_line_but_not_the_tool_args(tmp, vault, cal):
    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault, a.calendar, a.llm = vault, cal, MockLLM([])
    _run_today(a)
    code, body = a.api_ideas()
    assert code == 200
    [done] = body["done_for_you"]
    assert done["line"].startswith("Blocked 23:59–00:59") and "5.2 h" in done["line"]
    assert done["rule"] == "if I sleep under 6h, block my first hour at 23:59"   # the hover text
    assert "arguments" not in done and "seen" not in done


def test_phone_ideas_route_includes_done_for_you(phone_app):  # noqa: F811
    app, port, token = phone_app
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200 and out["done_for_you"] == []
    _run_today(app)
    status, out = call(port, "/api/phone/ideas", "", token=token)
    assert status == 200 and len(out["done_for_you"]) == 1
    assert "because you slept 5.2 h" in out["done_for_you"][0]["line"]


# ---------------- the window
def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def test_done_box_sits_above_the_ideas():
    html = _html()
    panel = html[html.index('id="ideas"'):html.index("<!-- memory drawer -->")]
    assert 'id="doneBox"' in panel and 'id="doneList"' in panel
    assert panel.index('id="doneBox"') < panel.index('id="ideasList"')


def test_done_card_is_read_only_and_safe():
    html = _html()
    js = html[html.index("function renderDone"):html.index("setInterval(() => { if (!$(\"app\")")]
    assert "renderDone(r.done_for_you || [])" in html
    assert "textContent" in js and "innerHTML" not in js       # model/vault text never as HTML
    assert "li.title" in js                                    # the rule's sentence on hover
    assert "button" not in js and "api(" not in js             # no undo, no action from here
    assert html.count("renderDone([])") == 2                   # cleared on lock / quit
    assert not re.search(r"""(src|href)=["']https?://""", html)

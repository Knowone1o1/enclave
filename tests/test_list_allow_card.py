"""Task 48 (K4): several changes on one Allow card, a tick box each (no real model)."""
import datetime as dt
import os
import queue
import threading

from keystone.agent import DECLINED, MAX_LIST, TOO_MANY, Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

from test_pin_sensitive import _Agent, _server

MODELS = {"fast": "f", "smart": "s"}


def day(h, plus=1):
    return (dt.datetime.now() + dt.timedelta(days=plus)).replace(
        hour=h, minute=0, second=0, microsecond=0)


def make_cal(tmp):
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Intervals 6x800m", day(7).isoformat(), 60)
    cal.add_event("Meeting", day(9).isoformat(), 60)
    return cal


def call(name, **args):
    return {"name": name, "arguments": args}


def run(tmp, cal, calls, answer):
    """One model reply with `calls`, then a closing sentence. answer(items) -> picks."""
    asked_one, asked_list = [], []
    llm = MockLLM([{"content": "", "tool_calls": calls},
                   {"content": "Here is your week.", "tool_calls": []}])
    a = Agent(llm, Vault(os.path.join(tmp, "v.db"), "1"), MODELS, cal.tools(),
              approve=lambda t, x: asked_one.append(t) or True,
              approve_many=lambda items: asked_list.append(items) or answer(items))
    out = a.ask("plan my training week around my recovery in the calendar")
    return out, asked_one, asked_list


def titles(cal):
    return sorted(e["SUMMARY"] for e in cal._events())


def test_mixed_list_all_ticked_runs_in_order(tmp):
    cal = make_cal(tmp)
    calls = [call("list_events", days_ahead=7),                       # read-only: no tick box
             call("move_event", title_or_id="Intervals 6x800m", new_start=day(7, 2).isoformat()),
             call("add_event", title="Easy run 30 min", start=day(7).isoformat(), duration_minutes=30),
             call("change_event", title_or_id="Meeting", duration_minutes=30)]
    out, one, lists = run(tmp, cal, calls, lambda items: [True] * len(items))
    assert one == []                                   # asked once, not three times
    assert [t for t, _ in lists[0]] == ["move_event", "add_event", "change_event"]
    res = [a["result"] for a in out["actions"] if a["tool"] != "list_events"]
    assert res[0].startswith("Moved") and res[1].startswith("Added") and res[2].startswith("Changed")
    assert titles(cal) == ["Easy run 30 min", "Intervals 6x800m", "Meeting"]


def test_partial_ticks_only_run_ticked(tmp):
    cal = make_cal(tmp)
    calls = [call("add_event", title="Easy run", start=day(7, 3).isoformat()),
             call("add_event", title="Long run", start=day(8, 5).isoformat()),
             call("delete_event", title_or_id="Meeting")]
    out, one, lists = run(tmp, cal, calls, lambda items: [True, False, False])
    assert one == [] and len(lists) == 1
    assert [a["result"] for a in out["actions"]][1:] == [DECLINED, DECLINED]
    assert titles(cal) == ["Easy run", "Intervals 6x800m", "Meeting"]


def test_one_failing_change_does_not_stop_the_rest(tmp):
    cal = make_cal(tmp)
    calls = [call("move_event", title_or_id="Gym", new_start=day(10).isoformat()),   # no such event
             call("add_event", title="Stretching", start=day(18).isoformat())]
    out, _, _ = run(tmp, cal, calls, lambda items: [True, True])
    assert out["actions"][0]["result"].startswith("Error")
    assert out["actions"][1]["result"].startswith("Added")
    assert "Stretching" in titles(cal)


def test_single_change_keeps_the_normal_card_and_cap_is_six(tmp):
    cal = make_cal(tmp)
    _, one, lists = run(tmp, cal, [call("add_event", title="A", start=day(10).isoformat())],
                        lambda items: [True])
    assert one == ["add_event"] and lists == []
    many = [call("add_event", title=f"E{i}", start=day(10, i + 1).isoformat()) for i in range(MAX_LIST + 1)]
    out, one, lists = run(tmp, make_cal(tmp), many,
                          lambda items: [True] * len(items))
    assert len(lists[0]) == MAX_LIST and one == []
    assert out["actions"][-1]["result"] == TOO_MANY


# ---- the window side: one card, tick boxes, PIN only when a ticked change needs it

def _ask_many(app, calls):
    app.events = queue.Queue()
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("picks", app._approve_many(calls)),
                         daemon=True)
    t.start()
    return app.events.get(timeout=5), out, t


def test_list_card_ticks_and_pin(tmp, monkeypatch):
    app, srv, call_ = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.agent = _Agent()
        app.vault.set_setting("pin_for", "delete")
        calls = [("add_event", {"title": "Run"}), ("delete_event", {"title_or_id": "Meeting"})]

        ev, out, t = _ask_many(app, calls)
        assert ev["type"] == "approve" and [i["pin"] for i in ev["items"]] == [False, True]
        assert call_("/api/approve", {"id": ev["id"], "ok": True, "picks": [0]})[0] == 200
        t.join(5); assert out["picks"] == [True, False]       # delete unticked: no PIN asked

        ev, out, t = _ask_many(app, calls)
        assert call_("/api/approve", {"id": ev["id"], "ok": True, "picks": [0, 1]})[0] == 401
        assert t.is_alive()
        assert call_("/api/approve", {"id": ev["id"], "ok": True, "picks": [0, 1],
                                      "pin": "1234"})[0] == 200
        t.join(5); assert out["picks"] == [True, True]

        ev, out, t = _ask_many(app, calls)                    # Don't allow = nothing runs
        assert call_("/api/approve", {"id": ev["id"], "ok": False, "picks": [0, 1]})[0] == 200
        t.join(5); assert out["picks"] == [False, False]

        ev, out, t = _ask_many(app, calls)                    # bad input is refused, card stays
        assert call_("/api/approve", {"id": ev["id"], "ok": True, "picks": "all"})[0] == 400
        assert call_("/api/approve", {"id": ev["id"], "ok": True, "picks": []})[0] == 200
        t.join(5); assert out["picks"] == [False, False]      # nothing ticked = Don't allow
    finally:
        srv.shutdown()
        app.vault.close()


def test_do_it_preapproval_never_covers_a_list(tmp, monkeypatch):
    app, srv, call_ = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.agent = _Agent()
        app.preapproved = ("add_event", {"title": "Run"})
        ev, out, t = _ask_many(app, [("add_event", {"title": "Run"}), ("add_event", {"title": "X"})])
        assert ev["type"] == "approve" and app.preapproved is None    # asked, not skipped
        app.deny_all()
        t.join(5); assert out["picks"] == [False, False]
    finally:
        srv.shutdown()
        app.vault.close()

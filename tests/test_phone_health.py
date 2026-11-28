"""Task 52: "Send today's health" from the phone app -> POST /api/phone/health.

The days go into the open vault (never a file), the proactive check runs again and the
window learns from /api/ping that its ideas changed. MockLLM only, 127.0.0.1 only."""
import os

import keystone.web as web
from keystone import health

from test_phone_chat import phone_app  # noqa: F401  (pytest fixture)
from test_phone_link import call

DAY = {"source": "enclave-android", "version": 1, "days": [
    {"date": "2026-11-23", "steps": 14000, "workout_type": "running", "workout_min": 55},
    {"date": "2026-11-24", "sleep_hours": 5.2, "resting_hr": 58,
     "screen_time": {"Instagram": 74, "YouTube": 30}},
]}


def fake_check(seen):
    """A run_check stand-in: one idea per stored night of short sleep."""
    def run(vault, *a, **k):
        days = health.summaries(vault)
        seen.append(sorted(days))
        return [{"id": f"sleep-{d}", "kind": "short_sleep", "text": "Short night."}
                for d, v in days.items() if v.get("sleep_hours", 9) < 6]
    return run


def files_in(folder):
    return sorted(os.path.relpath(os.path.join(r, f), folder)
                  for r, _, fs in os.walk(folder) for f in fs)


def test_send_stores_days_and_rechecks(phone_app, tmp, monkeypatch):
    app, port, token = phone_app
    seen = []
    monkeypatch.setattr(web, "run_check", fake_check(seen))
    app.suggestions = []
    rev = app.ideas_rev
    before = files_in(tmp)

    code, out = call(port, "/api/phone/health", "", body=DAY, token=token)
    assert code == 200 and out == {"days": ["2026-11-23", "2026-11-24"]}

    stored = health.summaries(app.vault)
    assert stored["2026-11-24"]["sleep_hours"] == 5.2
    assert stored["2026-11-24"]["screen_time"] == {"Instagram": 74, "YouTube": 30}
    assert stored["2026-11-23"]["workout_type"] == "running"

    # the check runs again in the background and sees the new night
    deadline = web.time.time() + 5
    while app.ideas_rev == rev and web.time.time() < deadline:
        web.time.sleep(0.02)
    assert app.ideas_rev > rev
    assert seen and "2026-11-24" in seen[-1]
    assert [s["id"] for s in app.suggestions] == ["sleep-2026-11-24"]
    assert not app.checking and app.busy.acquire(blocking=False)
    app.busy.release()

    # nothing written next to the vault (no inbox file, no temp file)
    assert files_in(tmp) == before


def test_send_again_updates_the_same_day(phone_app, monkeypatch):
    app, port, token = phone_app
    monkeypatch.setattr(web, "run_check", fake_check([]))
    call(port, "/api/phone/health", "", body=DAY, token=token)
    later = {"days": [{"date": "2026-11-24", "steps": 3000}]}
    code, _ = call(port, "/api/phone/health", "", body=later, token=token)
    assert code == 200
    rows = [m for m in app.vault.all(health.KIND) if '"2026-11-24"' in m.text]
    assert len(rows) == 1                              # one row per day, merged
    day = health.summaries(app.vault)["2026-11-24"]
    assert day["steps"] == 3000 and day["sleep_hours"] == 5.2


def test_needs_the_token(phone_app):
    app, port, _ = phone_app
    assert call(port, "/api/phone/health", "", body=DAY)[0] == 401
    assert call(port, "/api/phone/health", "", body=DAY, token="wrong")[0] == 401
    assert health.summaries(app.vault) == {}


def test_bad_body_imports_nothing(phone_app, monkeypatch):
    app, port, token = phone_app
    seen = []
    monkeypatch.setattr(web, "run_check", fake_check(seen))
    for body in ({}, {"days": []}, {"days": [{"steps": 10}]}, {"date": "not a date"}):
        assert call(port, "/api/phone/health", "", body=body, token=token)[0] == 400
    # values out of range are dropped, never guessed
    code, _ = call(port, "/api/phone/health", "",
                   body={"days": [{"date": "2026-11-24", "sleep_hours": 30, "steps": 5}]},
                   token=token)
    assert code == 200
    assert "sleep_hours" not in health.summaries(app.vault)["2026-11-24"]


def test_locked_refuses(phone_app):
    app, port, token = phone_app
    vault, app.vault = app.vault, None
    try:
        code, _ = call(port, "/api/phone/health", "", body=DAY, token=token)
        assert code == 409
        assert app.api_phone_health(DAY)[0] == 409
    finally:
        app.vault = vault
    assert health.summaries(vault) == {}


def test_check_bumps_ideas_rev_and_ping_reports_it(tmp, monkeypatch):
    monkeypatch.setattr(web, "run_check", lambda *a, **k: [])
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    rev = app.ideas_rev
    app.check()
    assert app.ideas_rev == rev + 1
    page = open(os.path.join(os.path.dirname(web.__file__), "ui", "index.html"),
                encoding="utf-8").read()
    assert "r.ideas !== ideasRev" in page               # the window reloads ideas on a change
    src = open(web.__file__, encoding="utf-8").read()
    assert '{"ok": True, "ideas": app.ideas_rev}' in src


def test_check_soon_waits_for_busy(tmp, monkeypatch):
    calls = []
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.check = lambda **k: calls.append(app.checking)
    app.vault = object()                                 # only "is unlocked" matters here
    app.busy.acquire()                                   # a chat is being answered
    t = app.check_soon()
    t.join(timeout=0.2)
    assert calls == [] and t.is_alive()
    app.busy.release()
    t.join(timeout=5)
    assert calls == [True]                               # ran once, marked as a check round
    app.vault = None


# ---- task 25c: the phone forwards the Garmin watch widget's days on the same route

WATCH_SAMPLES = os.path.join(os.path.dirname(__file__), "data", "garmin_watch")


def watch_sample(name):
    import json
    with open(os.path.join(WATCH_SAMPLES, name), encoding="utf-8") as f:
        return json.load(f)


def test_watch_days_are_stored_with_the_watch_as_source(phone_app, tmp, monkeypatch):
    app, port, token = phone_app
    monkeypatch.setattr(web, "run_check", fake_check([]))
    before = files_in(tmp)
    body = watch_sample("garmin_watch_20261125_081200.json")
    code, out = call(port, "/api/phone/health", "", body=body, token=token)
    assert code == 200 and out == {"days": ["2026-11-24", "2026-11-25"]}
    days = health.summaries(app.vault, meta=True)
    assert days["2026-11-24"]["steps"] == 11234
    assert days["2026-11-24"]["body_battery_low"] == 22
    assert days["2026-11-25"]["sources"] == [health.SRC_WATCH]
    assert files_in(tmp) == before                      # straight into the vault, no file


def test_watch_newer_version_is_refused_with_a_reason(phone_app, monkeypatch):
    app, port, token = phone_app
    monkeypatch.setattr(web, "run_check", fake_check([]))
    body = watch_sample("garmin_watch_20261125_100000_v2.json")
    assert call(port, "/api/phone/health", "", body=body, token=token)[0] == 400
    code, out = app.api_phone_health(body)
    assert code == 400 and "version 2" in out["error"]      # the phone can show why
    assert health.summaries(app.vault) == {}


def test_watch_bad_values_are_dropped(phone_app, monkeypatch):
    app, port, token = phone_app
    monkeypatch.setattr(web, "run_check", fake_check([]))
    body = watch_sample("garmin_watch_20261125_093000_missing.json")
    assert call(port, "/api/phone/health", "", body=body, token=token)[0] == 200
    day = health.summaries(app.vault)["2026-11-25"]
    assert day["steps"] == 2400
    assert not {"resting_hr", "workout_min", "stress_avg", "body_battery_high"} & set(day)

"""Health data in chat: inbox folders are read (Garmin's DI_CONNECT dropped in as-is), and the
agent gets a read-only health_days tool; sleep/heart-rate questions route to agent mode."""
import json, os

from keystone import health
from keystone.agent import Agent
from keystone.vault import Vault


def _uds(date, rhr, steps):
    return {"calendarDate": date, "restingHeartRate": rhr, "totalSteps": steps}


def test_inbox_reads_nested_folders_and_tidies_up(tmp):
    inbox = os.path.join(tmp, "inbox")
    sub = os.path.join(inbox, "DI_CONNECT", "DI-Connect-Aggregator")
    os.makedirs(sub)
    with open(os.path.join(sub, "UDSFile_2026-11-01_2026-11-03.json"), "w") as fh:
        json.dump([_uds("2026-11-01", 47, 8000), _uds("2026-11-02", 49, 12000)], fh)
    other = os.path.join(inbox, "DI_CONNECT", "DI-Connect-User")
    os.makedirs(other)
    with open(os.path.join(other, "user_profile.json"), "w") as fh:
        fh.write("{}")
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        r = health.import_inbox(inbox, v)
        assert r["days"] == ["2026-11-01", "2026-11-02"]
        assert not os.path.exists(sub)                       # imported file gone, empty folder tidied
        assert os.path.exists(os.path.join(other, "user_profile.json"))   # unknown file left alone
        text = health.describe_days(v, 7)
        assert text.splitlines()[1].startswith("2026-11-02: resting HR 49, 12,000 steps")
        assert "2026-11-01" in health.describe_days(v, date="2026-11-01")
        assert "No health data for 2026-10-01" in health.describe_days(v, date="2026-10-01")
    finally:
        v.close()


def test_describe_days_empty(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        assert health.describe_days(v) == "No health data imported yet."
    finally:
        v.close()


def test_health_questions_route_to_agent():
    for q in ("How did I sleep on November 20?", "what was my resting heart rate this week",
              "how many steps yesterday", "body battery today?"):
        assert Agent.needs_agent(Agent.__new__(Agent), q), q


def test_health_tool_is_available_and_read_only(tmp, monkeypatch):
    import keystone.web as web
    from keystone.llm import MockLLM
    monkeypatch.setattr(web, "HOME", tmp)
    monkeypatch.setattr(web, "make_backend", lambda cfg: MockLLM([]))
    app = web.App({"models": {"fast": "mock", "smart": "mock", "vision": "mock"},
                   "files_root": os.path.join(tmp, "files")})
    app.unlock("1234", None)
    t = app.agent.tools["health_days"]
    assert not t.needs_approval and not t.never_auto
    assert t.fn() == "No health data imported yet."
    app.lock()

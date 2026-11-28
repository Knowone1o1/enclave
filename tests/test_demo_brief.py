"""Task 93: `python -m keystone.demo check` also checks the morning brief.

In the throw-away demo folder, after the demo loop's Do it the brief must name the sleep and
"moved … → … (you allowed it at …)"; after Move back it must say "moved … back to …".
MockLLM, key calendar only, no network; the folder is gone afterwards.
"""
import datetime as dt
import os

import pytest

from keystone import demo

NOW = dt.datetime.combine(dt.date.today(), dt.time(7, 0))
CFG = {"models": {}}


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    """Ollama and the phone port aren't what these tests are about."""
    monkeypatch.setattr(demo, "_ollama_models", lambda host: [])
    monkeypatch.setattr(demo, "port_free", lambda port: True)


def _brief_line(steps):
    [step] = [s for s in steps if s[1].startswith("Morning brief")]
    return step


def test_check_has_a_good_brief_line_naming_the_move(tmp):
    steps = demo.check(CFG, where=tmp, now=NOW, real_home=os.path.join(tmp, "data"))
    ok, line = _brief_line(steps)
    assert ok, line
    assert line.startswith("Morning brief: You slept 5.2 h")
    assert "moved Project meeting 09:00 → 10:00 (you allowed it at " in line
    assert os.listdir(tmp) == []                    # nothing new left on disk


def test_brief_after_move_back_says_moved_back(tmp, monkeypatch):
    briefs = []
    real = demo.demo_loop

    def spy(vault, cal, move, now, b=None):
        out = real(vault, cal, move, now, b)
        briefs.extend(b)
        return out
    monkeypatch.setattr(demo, "demo_loop", spy)
    _, failed, (ok, _) = demo.story_check(tmp, NOW, real_home=os.path.join(tmp, "data"))
    assert failed is None and ok
    assert len(briefs) == 2
    assert "moved Project meeting back to 09:00 (you allowed it at " in briefs[1]


def test_no_brief_is_a_cross_and_exit_code_1(tmp, monkeypatch, capsys):
    monkeypatch.setattr(demo.proactive, "morning_brief", lambda *a, **kw: None)
    steps = demo.check(CFG, where=tmp, now=NOW, real_home=os.path.join(tmp, "data"))
    ok, line = _brief_line(steps)
    assert not ok and "Fix: tell the team" in line
    assert os.listdir(tmp) == []

    key = os.path.join(tmp, "key")
    os.makedirs(key)
    monkeypatch.setenv("KEYSTONE_DEMO_HOME", os.path.join(key, "demo"))
    monkeypatch.setattr(demo, "load_config", lambda: CFG)
    monkeypatch.setattr(demo, "HOME", os.path.join(key, "data"))
    with pytest.raises(SystemExit) as e:
        demo.main(["check"])
    out = capsys.readouterr().out
    assert e.value.code == 1 and "Morning brief" in out and "Not ready yet" in out


def test_brief_step_rules():
    good = "You slept 5.2 h · moved Team sync 09:00 → 10:00 (you allowed it at 07:00)"
    back = "You slept 5.2 h · moved Team sync back to 09:00 (you allowed it at 07:01)"
    assert demo.brief_step([good, back]) == (True, f"Morning brief: {good}")
    assert demo.brief_step([])[0] is False
    assert demo.brief_step(["You slept 5.2 h · nothing to change today", back])[0] is False
    assert demo.brief_step([good])[0] is False                  # Move back never ran
    assert demo.brief_step([good, good])[0] is False            # didn't say "back"

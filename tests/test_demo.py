"""Demo mode (backlog task 44): made-up data in its own folder, never the real vault."""
import datetime as dt
import os
import time

import pytest

from keystone import demo, proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault, WrongPin

NOW = dt.datetime(2026, 11, 23, 10, 0)          # a Monday morning


def _kinds(path, now=NOW):
    v = Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    try:
        cal = CalendarTools(os.path.join(path, "calendar.ics"))
        out = proactive.run_check(v, cal, MockLLM([]), "mock", now=now,
                                  files_root=os.path.join(path, "files"))
    finally:
        v.close()
    return [s["kind"] for s in out]


def test_reset_fills_the_demo_folder_fast(tmp):
    real, path = os.path.join(tmp, "data"), os.path.join(tmp, "demo")
    t0 = time.perf_counter()
    demo.reset(path, NOW, real_home=real)
    assert time.perf_counter() - t0 < 10
    v = Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    facts = [m.text for m in v.all("fact")]
    days = {d["date"]: d for d in (__import__("json").loads(m.text) for m in v.all("health"))}
    v.close()
    assert 6 <= len(facts) <= 10 and "My name is Sam." in facts
    assert days["2026-11-23"]["sleep_hours"] == 5.2 and days["2026-11-23"]["body_battery_high"] == 38
    assert days["2026-11-22"]["vigorous_min"] >= proactive.HARD_VIGOROUS_MIN
    with pytest.raises(WrongPin):
        Vault(os.path.join(path, "vault.db"), "0000")
    assert not os.path.exists(real)                       # the real data folder is untouched


def test_recovery_and_clash_cards_show_up(tmp):
    path = demo.reset(os.path.join(tmp, "demo"), NOW, real_home=os.path.join(tmp, "data"))
    kinds = _kinds(path)
    assert "clash" in kinds and "recovery" in kinds


@pytest.mark.parametrize("hour", [8, 13, 18, 21])
def test_clash_is_still_to_come_whatever_the_time(tmp, hour):
    """Up to 22:00 (after that there's no room left today for a clash still to come)."""
    now = NOW.replace(hour=hour, minute=40)
    a, b = demo.clash_times(now)
    assert a.date() == b.date() == now.date() and b > a > now
    assert "clash" in _kinds(demo.reset(os.path.join(tmp, "d"), now,
                                        real_home=os.path.join(tmp, "data")), now)


def test_reset_wipes_and_refills(tmp):
    path = demo.reset(os.path.join(tmp, "demo"), NOW, real_home=os.path.join(tmp, "data"))
    with open(os.path.join(path, "files", "left-over.txt"), "w") as fh:
        fh.write("x")
    demo.reset(path, NOW, real_home=os.path.join(tmp, "data"))
    assert os.listdir(os.path.join(path, "files")) == []
    v = Vault(os.path.join(path, "vault.db"), demo.DEMO_PIN)
    assert len(v.all("fact")) == len(demo.FACTS)          # not doubled
    v.close()


def test_reset_refuses_the_real_folder_and_strangers(tmp):
    real = os.path.join(tmp, "data")
    os.makedirs(real)
    Vault(os.path.join(real, "vault.db"), "9999").close()
    with pytest.raises(RuntimeError):
        demo.reset(real, NOW, real_home=real)
    other = os.path.join(tmp, "photos")
    os.makedirs(other)
    open(os.path.join(other, "cat.jpg"), "w").close()
    with pytest.raises(RuntimeError):
        demo.reset(other, NOW, real_home=real)
    assert os.listdir(real) == ["vault.db"] and os.listdir(other) == ["cat.jpg"]


def test_app_start_reset_and_exit_demo_never_touch_the_real_vault(tmp, monkeypatch):
    import keystone.web as web
    real = os.path.join(tmp, "data")
    monkeypatch.setattr(web, "HOME", real)
    monkeypatch.delenv("KEYSTONE_DEMO_HOME", raising=False)
    monkeypatch.setattr(proactive, "_now", lambda: NOW)
    monkeypatch.setattr(web, "make_backend", lambda cfg: MockLLM([]))
    os.makedirs(real)
    Vault(os.path.join(real, "vault.db"), "9999").close()
    with open(os.path.join(real, "vault.db"), "rb") as fh:
        before = fh.read()
    real_files = os.path.join(tmp, "my-files")
    app = web.App({"models": {"fast": "mock", "smart": "mock", "vision": "mock"},
                   "files_root": real_files})
    assert app.state()["demo"] is False

    app.start_demo()
    app._warmup()
    path = os.path.join(tmp, "demo")
    assert app.state()["demo"] is True and not app.state()["locked"]
    assert app.vault.path == os.path.join(path, "vault.db")
    assert app.files_root == os.path.join(path, "files")   # not the real files_root
    assert app.calendar.path == os.path.join(path, "calendar.ics")
    kinds = [s["kind"] for s in app.suggestions]
    assert "recovery" in kinds and "clash" in kinds

    app.vault.add("said during the demo")
    app.start_demo()                                       # = Reset demo
    assert "said during the demo" not in [m.text for m in app.vault.all("fact")]

    app.exit_demo()
    st = app.state()
    assert st["locked"] and st["demo"] is False
    assert app.vault_path == os.path.join(real, "vault.db") and app.files_root == real_files
    with open(os.path.join(real, "vault.db"), "rb") as fh:
        assert fh.read() == before                         # real vault byte-for-byte the same
    assert sorted(os.listdir(real)) == ["vault.db"]
    assert not os.path.exists(real_files)


def test_window_has_demo_buttons_and_label():
    ui = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "keystone", "ui", "index.html")
    html = open(ui, encoding="utf-8").read()
    for el in ('id="demoStart"', 'id="demoExit"', 'id="demoTag"', '"/api/demo"'):
        assert el in html

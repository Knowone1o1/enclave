"""Task 64: a plain HRV number (Life Dashboard, watch widget) counts as a rough night
when it is low against your own earlier days. Plain Python, no model."""
import datetime as dt
import json
import os

from keystone import proactive
from keystone.vault import Vault

TODAY = dt.date(2026, 11, 24)
NORMAL = [62, 58, 60, 65, 59, 61, 63, 57, 60, 64]   # 10 ordinary nights, mean ~61, sd ~2.5


def _vault(tmp, history, today_row, yesterday=None):
    """Life Dashboard-shaped rows: only 'hrv' (and sleep), never an 'hrv_status'."""
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    for i, ms in enumerate(reversed(history), start=2):        # days before yesterday
        v.add(json.dumps({"date": (TODAY - dt.timedelta(days=i)).isoformat(),
                          "hrv": ms, "sleep_hours": 7.5}), kind="health")
    v.add(json.dumps(dict(yesterday or {"vigorous_min": 50, "hrv": 60},
                          date=(TODAY - dt.timedelta(days=1)).isoformat())), kind="health")
    v.add(json.dumps(dict(today_row, date=TODAY.isoformat())), kind="health")
    return v


def test_low_hrv_from_life_dashboard_names_it(tmp):
    v = _vault(tmp, NORMAL, {"hrv": 41, "sleep_hours": 7.8})
    days = proactive.health_days(v, TODAY)
    assert days["today"]["hrv_status"] == "LOW"
    assert days["yesterday"]["hrv_status"] == "IN_RANGE"
    idea = proactive.recovery_issue(days)
    assert idea and "your HRV is low (41 ms, normal from" in idea["fact"]
    # worked out, not stored: the vault row is unchanged
    stored = [json.loads(m.text) for m in v.items(("health",))]
    assert not any("hrv_status" in d for d in stored)


def test_normal_hrv_is_in_range_and_stays_quiet(tmp):
    v = _vault(tmp, NORMAL, {"hrv": 60, "sleep_hours": 7.8})
    days = proactive.health_days(v, TODAY)
    assert days["today"]["hrv_status"] == "IN_RANGE"
    assert proactive.recovery_issue(days) is None


def test_too_little_history_gives_no_hrv_line(tmp):
    # 2 older days + yesterday = 3 days with HRV: below HRV_MIN_DAYS
    v = _vault(tmp, [62, 58], {"hrv": 30, "sleep_hours": 7.8})
    days = proactive.health_days(v, TODAY)
    assert "hrv_status" not in days["today"]
    assert proactive.recovery_issue(days) is None


def test_garmin_status_always_wins(tmp):
    garmin = {"hrv": 30, "hrv_status": "BALANCED", "hrv_base_low": 25, "sleep_hours": 7.8}
    v = _vault(tmp, NORMAL, garmin)
    today = proactive.health_days(v, TODAY)["today"]
    assert today["hrv_status"] == "BALANCED" and today["hrv_base_low"] == 25
    assert proactive.recovery_issue(proactive.health_days(v, TODAY)) is None


def test_old_days_outside_the_window_are_ignored():
    old = {(TODAY - dt.timedelta(days=40 + i)).isoformat(): 90.0 for i in range(10)}
    day = {"date": TODAY.isoformat(), "hrv": 40}
    assert proactive.hrv_with_status(day, old) is day      # nothing in the last 28 days
    recent = dict(old, **{(TODAY - dt.timedelta(days=i)).isoformat(): 42.0 for i in range(1, 6)})
    assert proactive.hrv_with_status(day, recent)["hrv_status"] == "LOW"        # sd 0, 40 < 42
    same = dict(day, hrv=42)
    assert proactive.hrv_with_status(same, recent)["hrv_status"] == "IN_RANGE"

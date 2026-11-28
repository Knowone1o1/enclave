"""Garmin export in the exact shape of a real Garmin watch export (Nov 2026).

The fixtures in tests/fixtures/garmin_export/ copy the real files' structure (keys, nesting,
empty "retro" sleep rows), but every value is made up and ids are zeroed - no personal data.
Today's parser reads UDSFile + sleepData; healthStatusData (HRV) and summarizedActivities are
not parsed yet (BACKLOG task 28)."""
import os

from keystone import health

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "garmin_export")


def _all():
    days = {}
    for name in sorted(os.listdir(FIX)):
        r = health.parse_path(os.path.join(FIX, name))
        if r:
            health._merge(days, r)
    return days


def test_real_shape_uds_and_sleep_parse():
    days = _all()
    assert {"2026-03-09", "2026-03-10", "2026-03-11"} <= set(days)
    d = days["2026-03-11"]
    assert d["resting_hr"] == 52 and d["steps"] == 4321 and d["body_battery_high"] == 41
    assert abs(d["sleep_hours"] - 5.0) < 0.01          # deep+light+rem = 18000 s
    assert days["2026-03-10"]["vigorous_min"] == 45


def test_empty_retro_sleep_rows_are_skipped():
    r = health.parse_path(os.path.join(FIX, "2026-03-09_2026-03-12_0_sleepData.json"))
    assert set(r) == {"2026-03-09", "2026-03-10", "2026-03-11"}


def test_recovery_fires_on_real_shape():
    from keystone import proactive as P
    days = _all()
    i = P.recovery_issue({"today": days["2026-03-11"], "yesterday": days["2026-03-10"]})
    assert i and i["kind"] == "recovery" and "5.0 h" in i["fact"]


def test_task28_hrv_sleep_score_stress_and_workouts():
    days = _all()
    d = days["2026-03-11"]
    assert d["hrv"] == 58 and d["hrv_status"] == "LOW"
    assert d["hrv_base_low"] == 70 and d["hrv_base_high"] == 106
    assert d["sleep_score"] == 52
    assert 0 <= d["stress_avg"] <= 100
    w = days["2026-03-09"]                    # the fixture run: 1773043200000 ms local = 2026-03-09
    assert w["workout_type"] == "run" and abs(w["workout_km"] - 10.0) < 0.01
    assert abs(w["workout_min"] - 50) < 0.01 and w["workout_hr"] == 158 and w["workout_te"] == 4.1


def test_task28_store_and_describe(tmp):
    from keystone.vault import Vault
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    try:
        health._store(v, _all())
        stored = health.summaries(v)
        assert stored["2026-03-11"]["hrv_status"] == "LOW" and stored["2026-03-09"]["workout_km"] == 10.0
        text = health.describe_days(v, date="2026-03-11")
        assert "HRV 58 ms" in text and "HRV status low (your normal 70-106)" in text
        assert "sleep score 52" in text
        assert "workout: 10.0 km run, 50 min, avg HR 158" in health.describe_days(v, date="2026-03-09")
    finally:
        v.close()


def test_task28_recovery_names_the_workout_and_uses_hrv():
    from keystone import proactive as P
    yday = {"workout_type": "run", "workout_km": 8.4, "workout_min": 52, "workout_te": 4.2, "vigorous_min": 12}
    i = P.recovery_issue({"yesterday": yday,
                          "today": {"sleep_hours": 7.5, "hrv": 58, "hrv_status": "LOW", "hrv_base_low": 70}})
    assert i and "a hard 8.4 km run yesterday" in i["fact"] and "HRV is low (58 ms, normal from 70)" in i["fact"]
    # good sleep, normal HRV, high Body Battery -> no idea
    assert P.recovery_issue({"yesterday": yday, "today": {"sleep_hours": 8, "hrv": 90,
                                                          "hrv_status": "IN_RANGE", "body_battery_high": 95}}) is None
    # an easy day yesterday -> no idea even after a short night
    assert P.recovery_issue({"yesterday": {"workout_type": "walk", "workout_te": 1.2},
                             "today": {"sleep_hours": 5}}) is None

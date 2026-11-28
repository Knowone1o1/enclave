"""Task 37b: import the JSON written by the Enclave Android app (+ screen time).
No model, no network."""
import json
import os

import pytest

from keystone import health
from keystone.vault import Vault

DAY = {"source": "enclave-android", "version": 1, "date": "2026-11-21",
       "sleep_hours": 6.4, "steps": 8123, "resting_hr": 52,
       "workout_type": "running", "workout_min": 42, "workout_km": 7.14,
       "screen_time": {"Instagram": 74, "YouTube": 30.4, "Chrome": 12}}


def test_one_day_file():
    days = health.parse_file("enclave-2026-11-21.json", json.dumps(DAY).encode())
    assert days == {"2026-11-21": {"sleep_hours": 6.4, "steps": 8123, "resting_hr": 52,
                                   "workout_type": "running", "workout_min": 42,
                                   "workout_km": 7.14,
                                   "screen_time": {"Instagram": 74, "YouTube": 30, "Chrome": 12}}}


def test_week_file_and_plain_list():
    week = {"days": [{"date": "2026-11-20", "steps": 100}, {"date": "2026-11-21", "sleep_minutes": 390}]}
    days = health.parse_enclave_json(week)
    assert days["2026-11-20"] == {"steps": 100}
    assert days["2026-11-21"]["sleep_hours"] == pytest.approx(6.5)
    assert health.parse_enclave_json([{"date": "2026-11-20", "steps": 5}]) == {"2026-11-20": {"steps": 5}}


def test_bad_values_are_dropped_not_guessed():
    days = health.parse_enclave_json({"date": "2026-11-21", "steps": "lots", "resting_hr": -3,
                                      "password": "x", "screen_time": {"": 5, "Maps": "?",
                                                                       "Clock": 9999, "Signal": 3}})
    assert days == {"2026-11-21": {"screen_time": {"Signal": 3}}}


def test_screen_time_keeps_the_ten_biggest_apps():
    apps = {f"App{i:02d}": i + 1 for i in range(15)}
    days = health.parse_enclave_json({"date": "2026-11-21", "screen_time": apps})
    kept = days["2026-11-21"]["screen_time"]
    assert len(kept) == 10 and "App14" in kept and "App00" not in kept


def test_json_without_a_date_is_rejected():
    with pytest.raises(ValueError):
        health.parse_enclave_json({"steps": 10})


def test_other_json_names_are_not_read_as_app_files():
    assert health.parse_file("notes.json", json.dumps(DAY).encode()) is None


def test_import_inbox_stores_screen_time_and_describes_it(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    with open(os.path.join(inbox, "enclave-2026-11-21.json"), "w") as fh:
        json.dump(DAY, fh)
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(inbox, vault)

    assert out == {"days": ["2026-11-21"], "skipped": [], "not_deleted": []}
    assert os.listdir(inbox) == []                       # raw file gone, only the vault has it
    s = health.summaries(vault)["2026-11-21"]
    assert s["steps"] == 8123 and s["workout_km"] == 7.1 and s["workout_type"] == "running"
    assert s["screen_time"] == {"Chrome": 12, "Instagram": 74, "YouTube": 30}
    assert "source" not in s and "version" not in s
    text = health.describe_days(vault, date="2026-11-21")
    assert "phone screen time 1 h 56 min (Instagram 74 min, YouTube 30 min, Chrome 12 min)" in text


def test_screen_time_survives_a_later_garmin_import_and_is_replaced_by_a_new_export(tmp):
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    health._store(vault, {"2026-11-21": health.parse_enclave_json(DAY)["2026-11-21"]})
    health._store(vault, {"2026-11-21": {"resting_hr": 50}})          # e.g. a Garmin file
    s = health.summaries(vault)["2026-11-21"]
    assert s["resting_hr"] == 50 and s["screen_time"]["Instagram"] == 74
    health._store(vault, {"2026-11-21": {"screen_time": {"Signal": 5}}})
    assert health.summaries(vault)["2026-11-21"]["screen_time"] == {"Signal": 5}
    assert len(vault.all("health")) == 1


def test_infinity_is_dropped_and_the_stored_day_survives(tmp):
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    health._store(vault, {"2026-11-21": {"steps": 100}})
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    with open(os.path.join(inbox, "enclave-x.json"), "w") as fh:
        fh.write('{"date": "2026-11-21", "steps": "inf", "resting_hr": Infinity, "hrv": NaN}')

    out = health.import_inbox(inbox, vault)              # must not raise

    assert out["days"] == ["2026-11-21"] and os.listdir(inbox) == []
    assert health.summaries(vault)["2026-11-21"] == {"date": "2026-11-21", "steps": 100}


def test_impossible_values_are_dropped():
    days = health.parse_enclave_json({"date": "2026-11-21", "sleep_minutes": -120,
                                      "resting_hr": 1e9, "workout_min": 2000,
                                      "sleep_hours": 30, "steps": 5000})
    assert days == {"2026-11-21": {"steps": 5000}}
    assert health.parse_enclave_json({"date": "2026-11-21", "sleep_minutes": 1500}) == {"2026-11-21": {}}


def test_num_only_gives_finite_numbers():
    assert health._num("inf") is None and health._num(float("nan")) is None
    assert health._num("6.5") == 6.5

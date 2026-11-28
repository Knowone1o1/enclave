"""Task 25a: the watch day format (docs/GARMIN_WIDGET.md) read from data/inbox/.
Sample files in tests/data/garmin_watch/. No model, no network."""
import json
import os
import shutil

import pytest

from keystone import garmin_watch, health
from keystone.vault import Vault

DATA = os.path.join(os.path.dirname(__file__), "data", "garmin_watch")
FULL = "garmin_watch_20261125_081200.json"
MISSING = "garmin_watch_20261125_093000_missing.json"
V2 = "garmin_watch_20261125_100000_v2.json"


def _read(name):
    with open(os.path.join(DATA, name), "rb") as fh:
        return fh.read()


def _drop(inbox, *names):
    os.makedirs(inbox, exist_ok=True)
    for n in names:
        shutil.copy(os.path.join(DATA, n), inbox)


def test_full_day_file_gives_day_summaries():
    days = health.parse_file(FULL, _read(FULL))
    run = days["2026-11-24"]
    assert run["resting_hr"] == 54 and run["steps"] == 11234 and run["stress_avg"] == 29
    assert run["body_battery_low"] == 22 and run["body_battery_high"] == 81
    assert run["workout_type"] == "running" and run["workout_km"] == pytest.approx(8.2)
    assert run["workout_min"] == 46 and run["workout_hr"] == 151
    assert days["2026-11-25"] == {"resting_hr": 57, "steps": 1830, "stress_avg": 41,
                                  "body_battery_low": 18, "body_battery_high": 38}


def test_missing_and_impossible_fields_are_left_out():
    days = health.parse_file(MISSING, _read(MISSING))
    # null, "n/a", negative and > 1440 min are dropped; bad dates and undated days skipped
    assert days == {"2026-11-25": {"steps": 2400}}


def test_unknown_version_is_refused_with_a_plain_sentence():
    with pytest.raises(garmin_watch.FormatError) as e:
        health.parse_file(V2, _read(V2))
    assert "version 2" in str(e.value) and "update Enclave" in str(e.value)


@pytest.mark.parametrize("data", [
    {"source": "garmin-watch", "days": [{"date": "2026-11-25", "steps": 1}]},       # no version
    {"source": "garmin-watch", "version": "1", "days": [{"date": "2026-11-25"}]},  # text version
    {"source": "garmin-watch", "version": 0, "days": [{"date": "2026-11-25"}]},
    {"source": "garmin-watch", "version": 1, "days": []},
    {"source": "garmin-watch", "version": 1, "days": [{"date": "2026-02-30"}]},
    {"source": "something-else", "version": 1, "days": [{"date": "2026-11-25"}]},
])
def test_bad_files_raise_format_error(data):
    with pytest.raises(garmin_watch.FormatError):
        garmin_watch.parse_payload(data)


def test_booleans_are_not_numbers():
    days = garmin_watch.parse_payload({"source": "garmin-watch", "version": 1,
                                       "days": [{"date": "2026-11-25", "steps": True,
                                                 "resting_hr": 50}]})
    assert days == {"2026-11-25": {"resting_hr": 50}}


def test_import_inbox_stores_days_with_the_watch_as_source(tmp_path):
    inbox = str(tmp_path / "inbox")
    _drop(inbox, FULL)
    vault = Vault(str(tmp_path / "v.db"), "1234")
    result = health.import_inbox(inbox, vault)
    assert result["days"] == ["2026-11-24", "2026-11-25"] and result["skipped"] == []
    assert os.listdir(inbox) == []                       # imported files are removed
    stored = health.summaries(vault, meta=True)
    assert stored["2026-11-24"]["sources"] == [health.SRC_WATCH]
    assert stored["2026-11-24"]["workout_km"] == 8.2 and stored["2026-11-24"]["steps"] == 11234
    assert "Garmin watch" in health.describe_days(vault, date="2026-11-24")


def test_watch_merges_with_other_sources(tmp_path):
    vault = Vault(str(tmp_path / "v.db"), "1234")
    health.store_days(vault, {"2026-11-25": {"sleep_hours": 5.2, "steps": 900}})  # phone app
    inbox = str(tmp_path / "inbox")
    _drop(inbox, FULL)
    health.import_inbox(inbox, vault)
    day = health.summaries(vault, meta=True)["2026-11-25"]
    assert day["sleep_hours"] == 5.2                     # the phone's sleep stays
    assert day["steps"] == 1830 and day["body_battery_low"] == 18     # the watch adds/updates
    assert day["sources"] == sorted([health.SRC_PHONE, health.SRC_WATCH])


def test_unknown_version_stays_in_inbox_with_a_note(tmp_path):
    inbox = str(tmp_path / "inbox")
    _drop(inbox, V2, FULL)
    vault = Vault(str(tmp_path / "v.db"), "1234")
    result = health.import_inbox(inbox, vault)
    assert result["skipped"] == [V2] and os.listdir(inbox) == [V2]   # kept, not thrown away
    assert len(result["notes"]) == 1 and result["notes"][0].startswith(V2 + ": ")
    assert "version 2" in result["notes"][0]
    assert result["days"] == ["2026-11-24", "2026-11-25"]           # the good file still imports
    assert "readiness" not in json.dumps(health.summaries(vault))


def test_source_name_for_watch_files():
    assert health.source_of("garmin_watch_20261125_081200.json") == health.SRC_WATCH

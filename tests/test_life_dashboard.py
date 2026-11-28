"""Task 62: import the export files of the Life Dashboard Android app (Health Connect).
Format from the app's own source: docs/webhook.md (JSON) and DataExportCsv.kt (CSV), see
docs/RESEARCH.md. Sample files in tests/data/life_dashboard/. No model, no network."""
import datetime as dt
import json
import os
import shutil

import pytest

from keystone import health, life_dashboard, proactive
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

DATA = os.path.join(os.path.dirname(__file__), "data", "life_dashboard")
JSON_FILE = "health_data_20261124_073000.json"
CSV_FILE = "health_data_20261124_073000.csv"
SCREEN_FILE = "screen_time_20261124_073000.json"


@pytest.fixture(autouse=True)
def utc_laptop(monkeypatch):
    """Pin "this computer's time zone" to UTC so the dates don't depend on where tests run."""
    monkeypatch.setattr(life_dashboard, "_here", lambda: dt.timezone.utc)
    real = life_dashboard._zone
    monkeypatch.setattr(life_dashboard, "_zone",
                        lambda name: dt.timezone.utc if name == "UTC" else real(name))


def _read(name):
    with open(os.path.join(DATA, name), "rb") as fh:
        return fh.read()


def test_json_export_gives_day_summaries():
    days = health.parse_file(JSON_FILE, _read(JSON_FILE))
    night = days["2026-11-24"]
    # asleep = light + deep + rem + light; the 18 awake minutes don't count
    assert night["sleep_hours"] == pytest.approx((7200 + 4320 + 3600 + 4200) / 3600)
    assert night["resting_hr"] == 61 and night["hrv"] == pytest.approx(32.0)
    assert night["steps"] == 1204
    before = days["2026-11-23"]
    assert before["sleep_hours"] == pytest.approx(7.5)      # the 20-min nap neither adds nor wins
    assert before["steps"] == 9874                          # Health Connect's total, not 2 x 5000
    assert before["resting_hr"] == 55


def test_csv_export_gives_the_same_numbers():
    from_csv = health.parse_file(CSV_FILE, _read(CSV_FILE))
    from_json = health.parse_file(JSON_FILE, _read(JSON_FILE))
    assert from_csv == from_json


def test_raw_steps_only_count_when_there_is_no_daily_total():
    payload = {"source": "health_connect", "app_version": "1", "timezone": "UTC",
               "steps": [{"count": 300, "start_time": "2026-11-20T08:00:00Z"},
                         {"count": 200, "start_time": "2026-11-20T09:00:00Z"},
                         {"bucket_start": "2026-11-20T10:00:00Z", "total": 100.0}]}
    assert life_dashboard.parse_payload(payload) == {"2026-11-20": {"steps": 500 + 100}}


def test_screen_time_export_json_and_csv():
    days = health.parse_file(SCREEN_FILE, _read(SCREEN_FILE))
    assert days == {"2026-11-23": {"screen_time": {"Instagram": 74, "YouTube": 30,
                                                   "org.example.noname": 5}}}
    csv_text = ('data_type,date,apps,total_screen_time_minutes\n'
                'screen_time,2026-11-23,"[{""package"":""p.insta"",""name"":""Instagram"",'
                '""minutes"":74}]",74\n')
    assert health.parse_file("screen_time_20261124_073000.csv", csv_text.encode()) == \
        {"2026-11-23": {"screen_time": {"Instagram": 74}}}


def test_bad_values_are_dropped_not_guessed():
    payload = {"source": "health_connect", "app_version": "1", "timezone": "UTC",
               "sleep": [{"session_end_time": "2026-11-24T06:00:00Z", "duration_seconds": 200000},
                         {"session_end_time": "not a time", "duration_seconds": 3600}],
               "resting_heart_rate": [{"bpm": "fast", "time": "2026-11-24T06:00:00Z"},
                                      {"bpm": 900, "time": "2026-11-24T06:00:00Z"}],
               "heart_rate_variability": [{"heart_rate_variability_millis": -4,
                                           "time": "2026-11-24T03:00:00Z"}],
               "daily_totals": [{"date": "2026-11-24", "steps": 52}]}
    assert life_dashboard.parse_payload(payload) == {"2026-11-24": {"steps": 52}}
    with pytest.raises(ValueError):
        life_dashboard.parse_payload({"source": "health_connect", "app_version": "1"})


def test_local_day_uses_the_files_time_zone():
    """A night that ends 23:30 UTC is the next morning in Tokyo (when this computer knows the zone)."""
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo("Asia/Tokyo")
    except Exception:
        pytest.skip("no time zone database here (Windows without tzdata)")
    payload = {"source": "health_connect", "app_version": "1", "timezone": "Asia/Tokyo",
               "sleep": [{"session_end_time": "2026-11-23T23:30:00Z", "duration_seconds": 25200}]}
    assert list(life_dashboard.parse_payload(payload)) == ["2026-11-24"]


def test_other_files_are_not_taken_for_life_dashboard():
    assert health.parse_file("health_data_x.json", json.dumps({"source": "other"}).encode()) is None
    assert health.parse_file("notes.json", _read(JSON_FILE)) is None
    # the generic date,metric,value CSV still works
    assert health.parse_file("h.csv", b"date,metric,value\n2026-11-21,steps,10\n") == \
        {"2026-11-21": {"steps": 10}}


def test_import_inbox_labels_the_source_and_deletes_the_files(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    for name in (JSON_FILE, SCREEN_FILE):
        shutil.copy(os.path.join(DATA, name), inbox)
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(inbox, vault)

    assert out == {"days": ["2026-11-23", "2026-11-24"], "skipped": [], "not_deleted": []}
    assert os.listdir(inbox) == []
    s = health.summaries(vault, meta=True)["2026-11-24"]
    assert s["sleep_hours"] == 5.4 and s["hrv"] == 32 and s["sources"] == ["Life Dashboard"]
    assert health.summaries(vault)["2026-11-23"]["screen_time"]["Instagram"] == 74
    assert "Life Dashboard" in health.describe_days(vault, date="2026-11-24")


def test_short_night_idea_fires_from_an_imported_export(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    shutil.copy(os.path.join(DATA, CSV_FILE), inbox)
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    health.import_inbox(inbox, vault)
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Standup", "2026-11-24T09:00", 30)
    cal.add_event("Evening class", "2026-11-24T19:00", 60)
    now = dt.datetime(2026, 11, 24, 7, 30)

    assert proactive.latest_sleep(vault, now.date()) == 5.4
    out = proactive.run_check(vault, cal, MockLLM([{"content": "Short night - move Standup?",
                                                    "tool_calls": []}]), "fast", now=now)
    assert [s["kind"] for s in out] == ["short_sleep"]
    assert out[0]["tool"]["name"] == "move_event"

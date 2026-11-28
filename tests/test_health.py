"""Health import from data/inbox/ (generic CSV + Garmin export). No model, no network."""
import io
import os
import shutil
import zipfile

import pytest

from keystone import health
from keystone.vault import Vault

DATA = os.path.join(os.path.dirname(__file__), "data", "health")
UDS = "UDSFile_2026-11-01_2026-11-30.json"
SLEEP = "2026-11-01_2026-11-30_12345678_sleepData.json"


def drop(inbox, *names):
    os.makedirs(inbox, exist_ok=True)
    for n in names:
        shutil.copy(os.path.join(DATA, n), inbox)


def test_generic_csv():
    days = health.parse_csv(open(os.path.join(DATA, "generic.csv")).read())
    assert days["2026-11-20"] == {"sleep_hours": 7.25, "resting_hr": 55, "steps": 6500}
    assert days["2026-11-21"] == {"sleep_hours": 5.5}     # minutes -> hours, unknown metric ignored
    assert "not-a-date" not in days


def test_csv_rows_with_extra_cells_still_import():
    assert health.parse_csv("date,metric,value\n2026-11-20,steps,100,extra,cells\n") == {"2026-11-20": {"steps": 100}}


def test_csv_without_the_right_columns_is_rejected():
    with pytest.raises(ValueError):
        health.parse_csv("day,steps\n2026-11-20,100\n")


def test_garmin_json_files():
    uds = health.parse_file(UDS, open(os.path.join(DATA, UDS), "rb").read())
    assert uds["2026-11-20"] == {"steps": 9120, "resting_hr": 52}
    assert uds["2026-11-21"] == {"steps": 3010, "resting_hr": 58}   # dict-style calendarDate
    sleep = health.parse_file(SLEEP, open(os.path.join(DATA, SLEEP), "rb").read())
    assert sleep["2026-11-20"]["sleep_hours"] == pytest.approx(7.0)  # deep+light+rem, not awake
    assert sleep["2026-11-21"]["sleep_hours"] == pytest.approx(5.0)  # unmeasured night skipped


def test_import_inbox_stores_one_summary_per_day_and_deletes_raw(tmp):
    inbox = os.path.join(tmp, "inbox")
    drop(inbox, UDS, SLEEP)
    open(os.path.join(inbox, "photo.jpg"), "wb").write(b"\xff\xd8")
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(inbox, vault)

    assert out == {"days": ["2026-11-20", "2026-11-21"], "skipped": ["photo.jpg"], "not_deleted": []}
    assert os.listdir(inbox) == ["photo.jpg"]                 # unknown file kept, imports gone
    s = health.summaries(vault)
    assert s["2026-11-20"] == {"date": "2026-11-20", "sleep_hours": 7.0, "resting_hr": 52, "steps": 9120}
    assert len(vault.all("health")) == 2
    # stored encrypted: the plain numbers aren't in the database file
    assert b"9120" not in open(os.path.join(tmp, "v.db"), "rb").read()


def test_reimport_merges_into_existing_day(tmp):
    inbox = os.path.join(tmp, "inbox")
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    drop(inbox, UDS)
    health.import_inbox(inbox, vault)
    drop(inbox, SLEEP)
    health.import_inbox(inbox, vault)
    assert len(vault.all("health")) == 2
    assert health.summaries(vault)["2026-11-21"] == {
        "date": "2026-11-21", "sleep_hours": 5.0, "resting_hr": 58, "steps": 3010}


def test_garmin_export_zip_is_read_in_memory(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(os.path.join(DATA, UDS), f"DI_CONNECT/DI-Connect-Aggregator/{UDS}")
        z.write(os.path.join(DATA, SLEEP), f"DI_CONNECT/DI-Connect-Wellness/{SLEEP}")
        z.writestr("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip", b"PK")
        z.writestr("DI_CONNECT/DI-Connect-User/user_profile.json", "{}")
    open(os.path.join(inbox, "garmin_export.zip"), "wb").write(buf.getvalue())
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(inbox, vault)

    assert out["days"] == ["2026-11-20", "2026-11-21"] and os.listdir(inbox) == []
    assert health.summaries(vault)["2026-11-20"]["sleep_hours"] == 7.0


def test_zip_is_opened_from_its_path_and_only_small_files_are_read(tmp, monkeypatch):
    path = os.path.join(tmp, "garmin_export.zip")
    with zipfile.ZipFile(path, "w") as z:
        z.write(os.path.join(DATA, SLEEP), f"DI_CONNECT/DI-Connect-Wellness/{SLEEP}")
        z.writestr("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip", b"x" * 100_000)
    read = []
    real_read = zipfile.ZipFile.read
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda self, n, *a: read.append(str(n)) or real_read(self, n, *a))
    monkeypatch.setattr(health, "parse_file", lambda name, data, _pf=health.parse_file: (
        pytest.fail("whole zip read into memory") if name.endswith("garmin_export.zip") else _pf(name, data)))

    days = health.parse_path(path)

    assert days["2026-11-20"]["sleep_hours"] == 7.0
    assert all(not n.endswith(".zip") for n in read)          # the big FIT zip is never read


def test_json_that_is_not_a_list_of_days_is_skipped(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    open(os.path.join(inbox, UDS), "w").write('["just", "strings"]')
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    assert health.import_inbox(inbox, vault)["skipped"] == [UDS]


def test_broken_file_is_kept_and_reported(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    open(os.path.join(inbox, UDS), "w").write("{not json")
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    assert health.import_inbox(inbox, vault) == {"days": [], "skipped": [UDS], "not_deleted": []}
    assert os.listdir(inbox) == [UDS]


def test_missing_inbox_is_fine(tmp):
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    assert health.import_inbox(os.path.join(tmp, "nope"), vault) == {"days": [], "skipped": [], "not_deleted": []}


# ---------------- Android Health Connect via the Health.md app (task 2c)
HEALTHMD = "healthmd_2026-11-20.csv"


def test_healthmd_csv():
    days = health.parse_csv(open(os.path.join(DATA, HEALTHMD), encoding="utf-8").read())
    assert days["2026-11-20"] == {"sleep_hours": pytest.approx(6.25), "steps": 8450, "resting_hr": 54}
    assert days["2026-11-21"] == {"sleep_hours": pytest.approx(5 + 1 / 3), "steps": 1200}  # minutes ok, HRV ignored


def test_healthmd_skips_samples_and_unknown_sleep_units():
    text = ("Date,Category,Metric,Value,Unit,Timestamp\n"
            "2026-11-20,Heart,Resting Heart Rate,50,bpm,2026-11-20T06:00:00\n"   # a sample, not the day
            "2026-11-20,Sleep,Total Duration,7,fortnights,\n"
            "2026-11-20,Activity,Steps,300,count,\n"
            "2026-11-20,Activity,Steps,500,count,\n")                             # daily total: last wins
    assert health.parse_csv(text) == {"2026-11-20": {"steps": 500}}


def test_healthmd_csv_with_bom_imports_from_inbox(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    raw = open(os.path.join(DATA, HEALTHMD), "rb").read()
    open(os.path.join(inbox, HEALTHMD), "wb").write(b"\xef\xbb\xbf" + raw)   # Excel-style BOM
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(inbox, vault)

    assert out["days"] == ["2026-11-20", "2026-11-21"] and out["skipped"] == []
    assert os.listdir(inbox) == []
    assert health.summaries(vault)["2026-11-20"] == {
        "date": "2026-11-20", "sleep_hours": 6.2, "resting_hr": 54, "steps": 8450}


# ---------------- workout + Body Battery (task 4d)
UDS_WORKOUT = "UDSFile_2026-11-22_2026-11-24.json"


def test_garmin_uds_workout_and_body_battery(tmp):
    days = health.parse_file(UDS_WORKOUT, open(os.path.join(DATA, UDS_WORKOUT), "rb").read())
    assert days["2026-11-23"] == {"steps": 14210, "resting_hr": 51, "moderate_min": 12,
                                  "vigorous_min": 48, "body_battery_high": 81, "body_battery_low": 9}
    assert days["2026-11-24"]["body_battery_high"] == 38      # bad stat values are skipped
    inbox = os.path.join(tmp, "inbox")
    drop(inbox, UDS_WORKOUT)
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    health.import_inbox(inbox, vault)
    assert health.summaries(vault)["2026-11-23"]["vigorous_min"] == 48


def test_old_uds_without_new_fields_and_generic_csv_aliases():
    days = health.parse_file(UDS, open(os.path.join(DATA, UDS), "rb").read())
    assert "vigorous_min" not in days["2026-11-20"]           # older exports still work
    csv_days = health.parse_csv("date,metric,value\n2026-11-20,vigorous_minutes,35\n"
                                "2026-11-20,body_battery_max,44\n")
    assert csv_days == {"2026-11-20": {"vigorous_min": 35, "body_battery_high": 44}}

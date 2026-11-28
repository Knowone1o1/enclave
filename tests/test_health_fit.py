"""Health import from Garmin FIT files (small stdlib reader). No model, no network."""
import io
import os
import shutil
import struct
import zipfile

import pytest

from keystone import fit, health
from keystone.vault import Vault
from tests import fitmaker

DATA = os.path.join(os.path.dirname(__file__), "data", "health")
MONITOR, SLEEPFIT = "monitor_20261120.fit", "sleep_20261121.fit"
UDS = "UDSFile_2026-11-01_2026-11-30.json"


def sample(name):
    return open(os.path.join(DATA, name), "rb").read()


def test_sample_files_match_the_generator():
    for name, data in fitmaker.samples().items():
        assert sample(name) == data, f"run python tests/fitmaker.py to rebuild {name}"


def test_monitoring_file_gives_steps_and_resting_hr_per_local_day():
    days = fit.daily_health(sample(MONITOR))
    # walking 7000 (highest so far) + running 1500; cycling ignored; 7-day RHR 54 ignored
    assert days["2026-11-20"] == {"resting_hr": 51, "steps": 8500}
    assert days["2026-11-21"] == {"steps": 200}           # 23:30 UTC is 00:30 local (UTC+1)


def test_sleep_file_counts_light_deep_rem_not_awake():
    assert fit.daily_health(sample(SLEEPFIT)) == {"2026-11-21": {"sleep_hours": pytest.approx(7.0)}}


def test_activity_files_are_skipped():
    data = fitmaker.make([
        (0, 0, [(0, 0x00, 4)]),                            # file_id: activity
        (1, 55, [(253, 0x86, fitmaker.ts("2026-11-20T09:00:00")), (5, 0x00, 6), (3, 0x86, 500)]),
    ])
    assert fit.daily_health(data) == {}


def test_not_a_fit_file_or_cut_off_raises_value_error():
    with pytest.raises(ValueError):
        fit.daily_health(b"hello, this is not FIT")
    with pytest.raises(ValueError):
        list(fit.messages(sample(MONITOR)[:40]))  # header says more bytes follow
    with pytest.raises(ValueError):
        list(fit.messages(struct.pack("<BBHI4s", 12, 0x20, 0, 1, b".FIT") + b"\x05"))  # no definition


def test_invalid_values_and_strings_are_none():
    data = fitmaker.make([(0, 300, [(1, 0x02, None), (2, 0x07, "abc"), (3, 0x84, 7)])])
    assert list(fit.messages(data)) == [(300, {1: None, 2: None, 3: 7})]


def test_fit_files_in_the_inbox_are_imported_and_deleted(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    for n in (MONITOR, SLEEPFIT):
        shutil.copy(os.path.join(DATA, n), inbox)
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(inbox, vault)

    assert out["days"] == ["2026-11-20", "2026-11-21"] and os.listdir(inbox) == []
    assert health.summaries(vault)["2026-11-21"] == {"date": "2026-11-21", "sleep_hours": 7.0, "steps": 200}


def test_fit_only_fills_gaps_next_to_garmin_json(tmp):
    inbox = os.path.join(tmp, "inbox")
    os.makedirs(inbox)
    vault = Vault(os.path.join(tmp, "v.db"), "1234")
    shutil.copy(os.path.join(DATA, UDS), inbox)            # 2026-11-20: 9120 steps, RHR 52
    health.import_inbox(inbox, vault)
    shutil.copy(os.path.join(DATA, MONITOR), inbox)        # FIT later: 8500 steps, RHR 51
    health.import_inbox(inbox, vault)
    day = health.summaries(vault)["2026-11-20"]
    assert day["steps"] == 9120 and day["resting_hr"] == 52  # the Garmin summary is kept


def test_export_zip_with_nested_fit_zips(tmp):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("me@example.com_1.fit", sample(MONITOR))
        z.writestr("me@example.com_2.fit", sample(SLEEPFIT))
        z.writestr("me@example.com_3.fit", b"broken")       # one bad file doesn't stop the rest
        z.writestr("deeper.zip", b"PK")                     # never opened: one level only
    outer = os.path.join(tmp, "inbox", "garmin_export.zip")
    os.makedirs(os.path.dirname(outer))
    with zipfile.ZipFile(outer, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(DATA, UDS), f"DI_CONNECT/DI-Connect-Aggregator/{UDS}")
        z.writestr("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip", inner.getvalue())
    vault = Vault(os.path.join(tmp, "v.db"), "1234")

    out = health.import_inbox(os.path.dirname(outer), vault)

    assert out["days"] == ["2026-11-20", "2026-11-21"]
    s = health.summaries(vault)
    assert s["2026-11-20"]["steps"] == 9120                 # JSON wins over FIT
    assert s["2026-11-21"]["sleep_hours"] == 7.0            # FIT fills the night JSON didn't have


def _float_timestamp_fit():
    """Corrupted file: the timestamp field is defined as a float, then compressed-time records."""
    return fitmaker.make([
        (0, 0, [(0, 0x00, 32)]),
        (1, 55, [(253, 0x88, 1.5e9), (5, 0x00, 6), (3, 0x86, 500)]),
        ("compressed", 1, 3, [None, 6, 600]),
    ])


def test_float_timestamp_never_raises_type_error():
    try:
        fit.daily_health(_float_timestamp_fit())  # the float time is dropped: no crash
    except ValueError:
        pass                                       # also fine; anything else is a bug


def test_nonsense_utc_offset_is_ignored():
    t = fitmaker.ts("2026-11-20T12:00:00")
    data = fitmaker.make([
        (0, 0, [(0, 0x00, 32)]),
        (1, 103, [(253, 0x86, t), (0, 0x86, 0)]),   # local time "1989": offset of -37 years
        (2, 211, [(253, 0x86, t), (1, 0x02, 50)]),
    ])
    assert fit.daily_health(data) == {"2026-11-20": {"resting_hr": 50}}


def test_one_bad_fit_file_never_sinks_the_whole_export(tmp, monkeypatch):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("me_1.fit", _float_timestamp_fit())
        z.writestr("me_2.fit", b"bad")
        z.writestr("me_3.fit", sample(MONITOR))
    path = os.path.join(tmp, "garmin_export.zip")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip", inner.getvalue())
    real = fit.daily_health

    def flaky(data):                               # any error type from one file is contained
        if data == b"bad":
            raise OverflowError("boom")
        return real(data)
    monkeypatch.setattr(fit, "daily_health", flaky)

    days = health.parse_path(path)

    assert days["2026-11-20"] == {"resting_hr": 51, "steps": 8500}

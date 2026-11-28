"""Task 25b: checks on the Monkey C widget under watch/ that need no Connect IQ SDK.

Cloud agents can't compile Monkey C, so these tests only make sure the source keeps the
promises: FR165 listed, no web requests, the same format version and field names as
keystone/garmin_watch.py (docs/GARMIN_WIDGET.md). Building it is Sam's step.
"""
import pathlib
import re
import xml.etree.ElementTree as ET

from keystone import garmin_watch

WATCH = pathlib.Path(__file__).resolve().parent.parent / "watch"
NS = {"iq": "http://www.garmin.com/xml/connectiq"}


def _source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((WATCH / "source").glob("*.mc")))


def test_manifest_lists_fr165_and_only_needed_permissions():
    app = ET.parse(WATCH / "manifest.xml").getroot().find("iq:application", NS)
    assert re.fullmatch(r"[0-9a-f]{32}", app.get("id"))
    products = {p.get("id") for p in app.findall("iq:products/iq:product", NS)}
    assert "fr165" in products
    perms = {p.get("id") for p in app.findall("iq:permissions/iq:uses-permission", NS)}
    assert perms == {"Background", "Communications", "SensorHistory", "UserProfile"}
    assert (WATCH / "resources" / "drawables" / "launcher_icon.png").read_bytes()[:4] == b"\x89PNG"


def test_no_web_requests_only_transmit_to_the_phone():
    src = _source()
    assert "makeWebRequest" not in src and "openWebPage" not in src
    assert "http" not in src.lower()
    assert "Communications.transmit(" in src


def test_version_and_fields_match_the_python_reader():
    src = _source()
    assert f"const VERSION = {garmin_watch.VERSION};" in src
    assert f'"source" => "{garmin_watch.SOURCE}"' in src
    day_keys = set(re.findall(r'day\["([a-z_]+)"\]', src)) | {"date"}
    known = set(garmin_watch.NUMBERS) | set(garmin_watch.TEXTS) | {"date"}
    assert day_keys - known == set()
    # what the FR165 can give (workout_hr isn't in UserActivity, so it's left out)
    assert known - day_keys == {"workout_hr"}

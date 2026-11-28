"""Task 31: weather-proof your run. No network: the forecast fetch is always faked."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import keystone.web as web
from keystone import weather
from keystone.llm import MockLLM
from keystone.proactive import find_issues, run_check
from keystone.tools import CalendarTools
from keystone.vault import Vault

NOW = dt.datetime(2026, 11, 24, 6, 30)          # Tuesday morning
DAY = NOW.replace(hour=0, minute=0)


def ev(title, h, m=0, mins=45, day=0, uid=""):
    s = DAY + dt.timedelta(days=day, hours=h, minutes=m)
    return {"uid": uid, "title": title, "start": s, "end": s + dt.timedelta(minutes=mins)}


def sky(bad: dict | None = None, rain=10, feels=12, wind=10):
    """48 hours of nice weather from today 00:00, with `bad` = {hour offset: overrides}."""
    out = {}
    for i in range(48):
        w = {"rain": rain + (i % 24) % 5, "feels": feels, "wind": wind}   # small differences
        w.update((bad or {}).get(i, {}))
        out[DAY + dt.timedelta(hours=i)] = w
    return out


def api_json(hours: dict) -> dict:
    ts = sorted(hours)
    return {"hourly": {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in ts],
                       "precipitation_probability": [hours[t]["rain"] for t in ts],
                       "apparent_temperature": [hours[t]["feels"] for t in ts],
                       "wind_speed_10m": [hours[t]["wind"] for t in ts]}}


# ---------------- the rule
def test_rain_moves_run_to_driest_free_hour():
    hours = sky({7: {"rain": 80}, 8: {"rain": 70}, 10: {"rain": 0}})
    card = weather.weather_issue([ev("Easy run", 7, uid="r1")], NOW, hours)
    assert card["kind"] == "weather"
    assert card["fact"].startswith("Rain (80 %) at 07:00 today for 'Easy run'.")
    assert "Move it to 10:00 (rain 0 %" in card["fact"]
    assert card["tool"] == {"name": "move_event",
                            "arguments": {"title_or_id": "r1", "new_start": "2026-11-24T10:00"}}


def test_heat_and_wind_count_too():
    assert weather.why_bad({"rain": 0, "feels": 31, "wind": 5}) == "Feels like 31 °C"
    assert weather.why_bad({"rain": 0, "feels": 15, "wind": 45}) == "Wind 45 km/h"
    assert weather.why_bad({"rain": 59, "feels": 27.9, "wind": 39}) is None


def test_skips_busy_hours_and_past_hours():
    # 10:00 is driest but there's a meeting; 06:00 is before now; 11:00 next driest
    hours = sky({7: {"rain": 90}, 10: {"rain": 0}, 11: {"rain": 1}, 6: {"rain": 0}})
    evs = [ev("Easy run", 7), ev("Lecture", 10, mins=60)]
    card = weather.weather_issue(evs, NOW, hours)
    assert card["tool"]["arguments"]["new_start"] == "2026-11-24T11:00"


def test_tomorrow_session_is_checked():
    hours = sky({24 + 9: {"rain": 85}, 24 + 15: {"rain": 0}})
    card = weather.weather_issue([ev("Long run", 9, day=1)], NOW, hours)
    assert "tomorrow" in card["fact"]
    assert card["tool"]["arguments"]["new_start"] == "2026-11-25T15:00"


def test_indoor_and_non_sport_events_stay_quiet():
    hours = sky({h: {"rain": 95} for h in range(48)})
    for title in ("Gym session", "Treadmill run", "Swim", "Dry run of the demo", "Team meeting"):
        assert weather.weather_issue([ev(title, 9)], NOW, hours) is None, title


def test_good_weather_offline_or_no_session_stays_quiet():
    assert weather.weather_issue([ev("Easy run", 9)], NOW, sky()) is None
    assert weather.weather_issue([ev("Easy run", 9)], NOW, None) is None
    assert weather.weather_issue([], NOW, sky({9: {"rain": 99}})) is None


def test_no_good_hour_left_gives_an_ask_not_a_move():
    hours = sky({h: {"rain": 90} for h in range(24)})
    card = weather.weather_issue([ev("Bike ride", 9)], NOW, hours)
    assert "tool" not in card and "No better free hour" in card["fact"]
    assert "indoor" in card["ask"]


def test_find_issues_includes_weather_card():
    hours = sky({7: {"rain": 80}})
    out = find_issues(None, [ev("Easy run", 7)], NOW, week=[ev("Easy run", 7)], weather=hours)
    assert [i["kind"] for i in out] == ["weather"]


def test_run_check_end_to_end_with_mock_llm(tmp):
    v = Vault(os.path.join(tmp, "v.db"), "1234")
    cal = CalendarTools(os.path.join(tmp, "c.ics"))
    cal.add_event("Easy run", "2026-11-24T07:00", 45)
    try:
        out = run_check(v, cal, MockLLM([]), "mock", now=NOW, weather=sky({7: {"rain": 80}}))
    finally:
        v.close()
    assert out[0]["kind"] == "weather" and out[0]["tool"]["name"] == "move_event"


# ---------------- location + forecast
def test_parse_location_rounds_to_about_1_km():
    assert weather.parse_location("52.3731, 4.8922") == (52.37, 4.89)
    assert weather.parse_location("-33.87 151.21") == (-33.87, 151.21)
    for bad in ("", "Amsterdam", "95, 4", "52.3, 200", "1, 2, 3"):
        assert weather.parse_location(bad) is None, bad


def test_url_only_sends_rounded_coordinates():
    url = weather.forecast_url(52.37, 4.89)
    assert url.startswith("https://api.open-meteo.com/v1/forecast?")
    assert "latitude=52.37" in url and "longitude=4.89" in url
    assert "precipitation_probability" in url and "wind_speed_10m" in url


def test_parse_open_meteo_shape():
    hours = weather.parse(api_json(sky({7: {"rain": 80}})))
    assert hours[DAY.replace(hour=7)]["rain"] == 80 and len(hours) == 48
    assert weather.parse({}) == {} and weather.parse({"hourly": {"time": ["nope"]}}) == {}


def test_forecast_fetches_once_per_hour_and_offline_is_quiet():
    calls = []

    def fake(url):
        calls.append(url)
        return api_json(sky())

    fc = weather.Forecast(fetch=fake)
    assert fc.get(52.37, 4.89, NOW) and fc.get(52.37, 4.89, NOW.replace(minute=59))
    assert len(calls) == 1
    fc.get(52.37, 4.89, NOW + dt.timedelta(hours=1))
    assert len(calls) == 2

    def offline(url):
        calls.append(url)
        raise OSError("no network")

    off = weather.Forecast(fetch=offline)
    n = len(calls)
    assert off.get(52.37, 4.89, NOW) is None and off.get(52.37, 4.89, NOW) is None
    assert len(calls) == n + 1                 # waits before trying again


# ---------------- App: off by default, location encrypted
@pytest.fixture
def app(tmp):
    a = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    a.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    a.forecast = weather.Forecast(fetch=lambda url: pytest.fail("network used"))
    yield a
    a.vault.close()


def test_off_by_default_never_fetches(app):
    app.set_home_location("52.37, 4.89")
    assert app.weather_on() is False and app.weather_hours() is None
    assert app.prefs()["weather"] is False


def test_home_location_is_encrypted_and_not_a_memory(app, tmp):
    app.set_prefs({"home_location": "52.3731, 4.8922"})
    assert app.prefs()["home_location"] == "52.37, 4.89"
    assert app.vault.items() == []                         # not in recall / Memory panel
    assert app.vault.get_setting("home_location") is None  # not a plain-text setting
    with open(os.path.join(tmp, "v.db"), "rb") as fh:
        assert b"52.37" not in fh.read()
    app.set_prefs({"home_location": "48.85, 2.35"})        # replaces, doesn't add
    assert len(app.vault.items(("home_location",))) == 1
    app.set_prefs({"home_location": ""})                   # clear
    assert app.home_location() is None
    with pytest.raises(ValueError):
        app.set_prefs({"home_location": "my house"})


def test_on_with_location_uses_forecast(app):
    app.cfg["weather"] = True
    assert app.weather_hours() is None                     # no location yet -> quiet
    seen = []
    app.set_home_location("52.37, 4.89")
    app.forecast = weather.Forecast(fetch=lambda url: seen.append(url) or api_json(sky()))
    assert app.weather_hours() and "latitude=52.37" in seen[0]

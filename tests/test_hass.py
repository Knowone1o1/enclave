"""Task 10: Home Assistant connector. A fake Home Assistant runs on 127.0.0.1 (no internet),
the model is MockLLM. Read states, call approved, call denied -> nothing sent, flag off -> no
request at all, cloud address refused, token only in the vault."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from keystone import hass, netlog
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

MODELS = {"fast": "f", "smart": "s", "vision": "v"}
TOKEN = "secret-test-token"
STATES = [
    {"entity_id": "light.kitchen", "state": "off", "attributes": {"friendly_name": "Kitchen light"}},
    {"entity_id": "sensor.living_temp", "state": "20.5",
     "attributes": {"friendly_name": "Living room", "unit_of_measurement": "°C"}},
    {"entity_id": "lock.front_door", "state": "locked", "attributes": {"friendly_name": "Front door"}},
]


@pytest.fixture
def fake_ha():
    """A tiny Home Assistant: GET /api/states, POST /api/services/<domain>/<service>."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def _send(self, code, body):
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _ok(self):
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                self._send(401, {"message": "unauthorized"})
                return False
            return True

        def do_GET(self):
            seen.append(("GET", self.path, None))
            if self._ok():
                self._send(200, STATES if self.path == "/api/states" else {"message": "API running."})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            seen.append(("POST", self.path, body))
            if self._ok():
                self._send(200, [{"entity_id": body.get("entity_id"), "state": "on",
                                  "attributes": {"friendly_name": "Kitchen light"}}])

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", seen
    srv.shutdown()
    srv.server_close()


def _call(name, **args):
    return {"content": "", "tool_calls": [{"name": name, "arguments": args}]}


def _agent(tmp, ha, script, answer=True):
    asked = []
    vault = Vault(os.path.join(tmp, "v.db"), "1")
    a = Agent(MockLLM(script), vault, MODELS, CalendarTools(os.path.join(tmp, "c.ics")).tools(),
              approve=lambda tool, args: asked.append((tool, args)) or answer,
              mcp=hass.extras(ha))
    return a, asked


# ---------------- local network only
@pytest.mark.parametrize("url,ok", [
    ("http://homeassistant.local:8123", True), ("http://192.168.1.20:8123", True),
    ("http://10.0.0.5", True), ("http://127.0.0.1:8123", True), ("http://homeassistant:8123", True),
    ("https://abcd.ui.nabu.casa", False), ("http://8.8.8.8", False), ("ftp://192.168.1.2", False),
    ("http://example.com", False), ("", False)])
def test_only_home_network_addresses(url, ok):
    assert hass.is_local_url(url) is ok


def test_cloud_address_refused_before_any_request(tmp_path):
    with pytest.raises(hass.HassError):
        hass.HomeAssistant("https://abcd.ui.nabu.casa", TOKEN, http=lambda *a, **k: 1 / 0)
    with pytest.raises(hass.HassError):
        hass.http_json("GET", "https://example.com/api/states", TOKEN)


# ---------------- token in the vault, flag off = nothing
def test_token_stored_encrypted_in_vault_only(tmp_path):
    v = Vault(str(tmp_path / "v.db"), "1")
    hass.save_creds(v, "http://192.168.1.20:8123/", TOKEN)
    assert hass.load_creds(v) == {"url": "http://192.168.1.20:8123", "token": TOKEN}
    v.close()
    for f in os.listdir(tmp_path):                     # nowhere in plain text
        assert TOKEN.encode() not in (tmp_path / f).read_bytes()
    v = Vault(str(tmp_path / "v.db"), "1")
    assert hass.forget(v) == 1 and hass.load_creds(v) is None


def test_flag_off_means_no_connector_and_no_request(tmp_path, fake_ha):
    url, seen = fake_ha
    v = Vault(str(tmp_path / "v.db"), "1")
    hass.save_creds(v, url, TOKEN)
    assert hass.hass_for({}, v) is None
    assert hass.hass_for({"home_assistant": False}, v) is None
    assert hass.extras(None, hass.hass_for({}, v)) is None
    assert hass.hass_for({"home_assistant": True}, Vault(str(tmp_path / "w.db"), "1")) is None
    assert isinstance(hass.hass_for({"home_assistant": True}, v), hass.HomeAssistant)
    assert seen == []


def test_config_ships_with_home_assistant_off():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "config.json"), encoding="utf-8") as fh:
        assert json.load(fh)["home_assistant"] is False


# ---------------- router: tools only for messages about the home
def test_tools_only_offered_for_home_messages(fake_ha):
    ha = hass.HomeAssistant(fake_ha[0], TOKEN)
    assert [t.name for t in ha.tools_for("turn off the kitchen light")] == ["ha_states", "ha_call"]
    assert ha.tools_for("what's the capital of France?") == []
    call = next(t for t in ha.tools_for("lights") if t.name == "ha_call")
    assert call.needs_approval and call.never_auto
    assert not next(t for t in ha.tools_for("lights") if t.name == "ha_states").needs_approval


# ---------------- read states
def test_read_states(fake_ha):
    url, seen = fake_ha
    netlog.clear()
    ha = hass.HomeAssistant(url, TOKEN)
    out = ha.states()
    assert "Kitchen light (light.kitchen): off" in out
    assert "Living room (sensor.living_temp): 20.5 °C" in out
    assert ha.states("kitchen") == "Kitchen light (light.kitchen): off"
    assert ha.states("garden") == "No matching devices."
    assert netlog.entries() == []                    # 127.0.0.1 is this laptop: not listed
    assert hass.HomeAssistant(url, "wrong").states().startswith("Error: Home Assistant said 401")


def test_states_in_agent_need_no_approval(tmp_path, fake_ha):
    a, asked = _agent(str(tmp_path), hass.HomeAssistant(fake_ha[0], TOKEN),
                      [_call("ha_states", search="kitchen"), {"content": "It's off.", "tool_calls": []}])
    assert a.needs_agent("is the kitchen light on?")
    out = a.ask("is the kitchen light on?")
    assert "off" in str(out) and asked == []
    assert ("GET", "/api/states", None) in fake_ha[1]


# ---------------- calls go through the approval gate
def test_call_approved_switches_the_device(tmp_path, fake_ha):
    url, seen = fake_ha
    a, asked = _agent(str(tmp_path), hass.HomeAssistant(url, TOKEN),
                      [_call("ha_call", entity_id="light.kitchen", service="turn_on",
                             data={"brightness_pct": 40}), {"content": "Light is on.", "tool_calls": []}])
    a.ask("turn on the kitchen light")
    assert asked and asked[0][0] == "ha_call"
    assert ("POST", "/api/services/light/turn_on",
            {"entity_id": "light.kitchen", "brightness_pct": 40}) in seen


def test_call_denied_sends_nothing(tmp_path, fake_ha):
    url, seen = fake_ha
    a, asked = _agent(str(tmp_path), hass.HomeAssistant(url, TOKEN),
                      [_call("ha_call", entity_id="lock.front_door", service="unlock"),
                       {"content": "OK, I left it locked.", "tool_calls": []}], answer=False)
    a.ask("unlock the front door")
    assert asked and asked[0][0] == "ha_call"
    assert not [s for s in seen if s[0] == "POST"]


def test_bad_call_arguments_are_refused_without_a_request(fake_ha):
    url, seen = fake_ha
    ha = hass.HomeAssistant(url, TOKEN)
    assert ha.call("../../api/config", "turn_on").startswith("Not done")
    assert ha.call("light.kitchen", "turn_on/../x").startswith("Not done")
    assert seen == []
    ha.call("light.kitchen", "turn_on", {"entity_id": "lock.front_door", "x": {"nested": 1}})
    assert seen[-1][2] == {"entity_id": "light.kitchen"}     # can't retarget or smuggle data


def test_offline_home_assistant_is_an_error_not_a_crash():
    ha = hass.HomeAssistant("http://127.0.0.1:9", TOKEN)    # nothing listens on port 9
    assert ha.states().startswith("Error: can't reach Home Assistant")
    assert ha.call("light.kitchen", "turn_on").startswith("Not done: can't reach")


def test_extras_combines_mcp_and_home_assistant(fake_ha):
    class FakeHub:
        closed = False
        def route(self, text): return ["mail"] if "mail" in text else []
        def tools_for(self, text): return []
        def close(self): FakeHub.closed = True
    e = hass.extras(FakeHub(), hass.HomeAssistant(fake_ha[0], TOKEN))
    assert e.route("mail and lights") == ["mail", "home_assistant"]
    e.close()
    assert FakeHub.closed


def test_redirect_is_refused_and_token_never_leaves():
    """A 302 to another address (could be on the internet) is not followed: no token sent."""
    other_seen = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            other_seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"[]")

        def log_message(self, *a):
            pass

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    target = f"http://127.0.0.1:{other.server_address[1]}/api/states"

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    first = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    for s in (other, first):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        out = hass.HomeAssistant(f"http://127.0.0.1:{first.server_address[1]}", TOKEN).states()
        assert out.startswith("Error: Home Assistant redirected")
        assert other_seen == []
    finally:
        for s in (other, first):
            s.shutdown()
            s.server_close()

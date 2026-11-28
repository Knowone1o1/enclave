"""Wi-Fi place: Windows hiding the name, no 'unknown' names, and asking which network you're on."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from keystone import activity as act
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.tools import CalendarTools
from keystone.vault import Vault

BLOCKED = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Qualcomm FastConnect 6900 Wi-Fi 7
    State                  : connected

Network shell commands need location permission to access WLAN information. Turn on Location
services on the Location page in Privacy & security settings.
"""


class Probe:
    supported = True

    def __init__(self, wifi="Sam's phone", blocked=False):
        self.wifi, self.blocked = wifi, blocked

    def foreground_app(self):
        return None

    def idle_seconds(self):
        return 0.0

    def wifi_name(self):
        return self.wifi

    def wifi_blocked(self):
        return self.blocked


def _app(tmp, probe):
    import keystone.web as web
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    app.calendar = CalendarTools(os.path.join(tmp, "c.ics"))
    app.llm = MockLLM([])
    app.agent = Agent(app.llm, app.vault, {"fast": "mock"}, app.calendar.tools(), app._approve)
    app.probe = probe
    return app


def test_netsh_location_block_is_detected():
    assert act.parse_netsh(BLOCKED) is None
    assert act.netsh_blocked(BLOCKED)
    assert not act.netsh_blocked("There is no wireless interface on the system.")


def test_placeholder_names_are_refused():
    for bad in ("unknown", "Unknown", " ", "“unknown”", "none", "?", "Wi-Fi"):
        assert act.clean_label(bad) is None
    assert act.clean_label("  my  hotspot ") == "my hotspot"


def test_name_then_ask_in_a_new_chat(tmp):
    app = _app(tmp, Probe())
    assert "no name given" in app.name_this_place("unknown")
    assert act.load_cfg(app.vault)[1] == {}                       # nothing saved
    assert app.name_this_place("hotspot") == "This Wi-Fi network is now 'hotspot'."
    app.agent.history.clear()                                     # like pressing New chat
    assert "named 'hotspot'" in app.where_am_i()


def test_unnamed_network_says_so(tmp):
    app = _app(tmp, Probe(wifi="Olive-Guest"))
    out = app.where_am_i()
    assert "'Olive-Guest'" in out and "no name yet" in out


def test_windows_hiding_the_name_explains_the_setting(tmp):
    app = _app(tmp, Probe(wifi=None, blocked=True))
    assert "Location services" in app.where_am_i()
    out = app.name_this_place("hotspot")
    assert out.startswith("Error") and "Location services" in out
    assert act.load_cfg(app.vault)[1] == {}


def test_chat_list_and_view_work_while_busy(tmp):
    app = _app(tmp, Probe())
    app.chat_msgs = []
    app._save_chat("Which wifi am I on?", {"reply": "Your hotspot.", "actions": []}, 1.0, 0.5)
    first = app.chat_id
    app.chat_id, app.chat_msgs = None, []
    app._save_chat("Plan my week", {"reply": "Sure.", "actions": []}, 1.0, 0.5)
    assert {c["id"] for c in app.list_chats()} == {first, app.chat_id}
    with app.busy:                                                # an answer is streaming
        assert {c["id"] for c in app.cached_chats()} == {first, app.chat_id}
        msgs = app.view_chat(first)
        assert [m["content"] for m in msgs] == ["Which wifi am I on?", "Your hotspot."]
        assert app.chat_id != first                               # viewing didn't switch chats
    app.lock()
    assert app.chat_cache == {}                                   # nothing left in memory


def test_chat_endpoints_answer_while_busy(tmp):
    import json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    import pytest
    import keystone.web as web

    app = _app(tmp, Probe())
    app.chat_msgs = []
    app._save_chat("Which wifi am I on?", {"reply": "Your hotspot.", "actions": []}, 1.0, 0.5)
    old = app.chat_id
    app.list_chats()
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(path, body=None, token=app.token):
        req = urllib.request.Request(
            f"http://{app.host}{path}", method="POST" if body is not None else "GET",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Enclave-Token": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    try:
        with app.busy:                                       # an answer is streaming
            r = call("/api/chats")
            assert r["busy"] and [c["id"] for c in r["chats"]] == [old]
            r = call("/api/chats/view", {"id": old})
            assert r["messages"][1]["content"] == "Your hotspot."
            with pytest.raises(urllib.error.HTTPError) as e:
                call("/api/chats/view", {"id": old}, token="wrong")
            assert e.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as e:
            call("/api/chats/view", {"id": 99999})
        assert e.value.code == 404
    finally:
        srv.shutdown()
        app.lock()

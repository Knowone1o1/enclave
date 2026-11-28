"""Task 42: "What went out". Every outgoing request goes through keystone.netlog, which keeps
host + purpose + time in memory (never the path, query or body). No real network: the one
place a request would leave (urllib.request.urlopen) is always faked here."""
import io
import json
import os
import sys
import threading
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from http.server import ThreadingHTTPServer

import keystone.web as web
from keystone import gcal, netlog, weather
from keystone.llm import Ollama, OpenAICompat
from keystone.vault import Vault


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


@pytest.fixture(autouse=True)
def fake_net(monkeypatch):
    """Fake urlopen: records what was asked, answers with a small JSON body."""
    netlog.clear()
    asked = []

    def fake(req, timeout=None, **kw):
        url = req.full_url if isinstance(req, urllib.request.Request) else req
        asked.append(url)
        if url.endswith("/api/pull"):
            return _Reply(b'{"status":"success"}\n')
        if url.endswith("/api/tags"):
            return _Reply(b'{"models":[]}')
        return _Reply(json.dumps({"ok": True, "choices": [{"message": {"content": "hi"}}],
                                  "message": {"content": "hi"}}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    yield asked
    netlog.clear()


def test_host_only_never_the_path_or_query():
    assert netlog.host_of("https://api.open-meteo.com/v1/forecast?latitude=52.37") == "api.open-meteo.com"
    weather._fetch(weather.forecast_url(52.37, 4.89))
    rows = netlog.entries()
    assert [(r["host"], r["purpose"], r["count"]) for r in rows] == \
        [("api.open-meteo.com", "Weather forecast", 1)]
    assert "52.37" not in json.dumps(rows) and "forecast" not in rows[0]["host"]


def test_same_place_twice_counts_up_newest_first():
    weather._fetch(weather.forecast_url(52.37, 4.89))
    gcal.http_json("GET", "https://www.googleapis.com/calendar/v3/calendars/primary/events?q=x",
                   headers={"Authorization": "Bearer secret-token"})
    weather._fetch(weather.forecast_url(52.37, 4.89))
    rows = netlog.entries()
    assert [(r["host"], r["count"]) for r in rows] == [("api.open-meteo.com", 2),
                                                       ("www.googleapis.com", 1)]
    assert rows[1]["purpose"] == "Google Calendar"
    assert "secret-token" not in json.dumps(rows)


def test_this_laptop_is_not_listed():
    o = Ollama("http://localhost:11434")
    o.list_models()
    o.chat("mock", [{"role": "user", "content": "hi"}])
    OpenAICompat("http://127.0.0.1:1234/v1")._req("/models")
    assert netlog.is_local("::1") and netlog.is_local("127.0.0.5") and not netlog.is_local("10.0.0.2")
    assert netlog.entries() == []


def test_model_download_and_cloud_boost_are_listed():
    Ollama("http://localhost:11434").pull("qwen3:4b-instruct-2507")
    OpenAICompat("https://generativelanguage.googleapis.com/v1beta/openai", "k")._req(
        "/chat/completions", {"messages": []})
    hosts = {r["host"]: r["purpose"] for r in netlog.entries()}
    assert hosts == {"registry.ollama.ai": "Model download",
                     "generativelanguage.googleapis.com": "Model (OpenAI-compatible server)"}


def test_failed_request_is_still_listed(monkeypatch):
    def offline(req, timeout=None, **kw):
        raise OSError("no network")
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    with pytest.raises(OSError):
        weather._fetch(weather.forecast_url(1, 2))
    assert [r["host"] for r in netlog.entries()] == ["api.open-meteo.com"]


def test_list_is_capped():
    for i in range(netlog.MAX_ROWS + 5):
        netlog.note(f"h{i}.example", "x")
    rows = netlog.entries()
    assert len(rows) == netlog.MAX_ROWS and rows[0]["host"] == f"h{netlog.MAX_ROWS + 4}.example"


# ---------------- with every flag off, nothing leaves (and the window says so)
@pytest.fixture
def server(tmp):
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app
    srv.shutdown()
    app.vault.close()


def _get_netlog(app):
    # urlopen is faked in this file, so talk to the local test server with http.client
    import http.client
    c = http.client.HTTPConnection(app.host, timeout=10)
    c.request("GET", "/api/netlog", headers={"Host": app.host, "X-Enclave-Token": app.token})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_all_flags_off_nothing_listed(server, fake_net):
    server.check()                                   # proactive round: health, calendar, weather
    assert netlog.entries() == []
    assert [u for u in fake_net if not netlog.is_local(netlog.host_of(u))] == []
    status, body = _get_netlog(server)
    assert status == 200 and body == {"sent": []}


def test_route_shows_rows_and_needs_unlock(server):
    netlog.note("api.open-meteo.com", "Weather forecast")
    status, body = _get_netlog(server)
    assert status == 200 and body["sent"][0]["host"] == "api.open-meteo.com"
    v, server.vault = server.vault, None            # locked
    status, body = _get_netlog(server)
    server.vault = v
    assert status == 409


def test_window_has_the_list():
    html = open(web.UI_FILE, encoding="utf-8").read()
    assert 'id="netlog"' in html and "Nothing left this laptop" in html
    assert 'api("/api/netlog")' in html

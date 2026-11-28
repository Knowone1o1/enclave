"""Task 39: pop-ups. The page registers /sw.js; the window's profile pre-allows pop-ups."""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from http.server import ThreadingHTTPServer

import keystone.web as web


@pytest.fixture
def server(tmp):
    app = web.App({"models": {"fast": "mock"}, "files_root": tmp})
    web.Handler.app = app
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    srv.daemon_threads = True
    app.host = f"127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app
    srv.shutdown()


def _get(app, path, host=None):
    req = urllib.request.Request(f"http://{app.host}{path}", headers={"Host": host or app.host})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, dict(r.headers), r.read().decode()


def test_service_worker_served_without_token_but_host_checked(server):
    status, headers, body = _get(server, "/sw.js")
    assert status == 200 and headers["Content-Type"].startswith("text/javascript")
    assert "notificationclick" in body and "fetch(" not in body      # no network, no cache
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(server, "/sw.js", host="evil.example:80")
    assert e.value.code == 403


def test_page_csp_allows_only_own_worker(server):
    _, headers, body = _get(server, "/")
    assert "worker-src 'self'" in headers["Content-Security-Policy"]
    assert 'navigator.serviceWorker.register("/sw.js")' in body
    assert 'id="popTest"' in body


def test_window_profile_preallows_popups_for_this_address_only(tmp):
    web.allow_popups(tmp, "http://127.0.0.1:51234/#t=secret")
    prefs = json.load(open(os.path.join(tmp, "Default", "Preferences"), encoding="utf-8"))
    rules = prefs["profile"]["content_settings"]["exceptions"]["notifications"]
    assert rules == {"http://127.0.0.1:51234,*": {"setting": 1}}
    assert "secret" not in json.dumps(prefs)                            # the token never goes to disk


def test_popups_go_away_on_their_own(server):
    _, _, body = _get(server, "/")
    assert "requireInteraction: true" not in body                     # Windows slides it away
    assert "POP_SECONDS" in body and "getNotifications({ tag })" in body  # and it's closed later


def test_esc_accepts_numbers(server):
    # "for 60 minutes" arrives as a number; esc() must not crash the approval card
    _, _, body = _get(server, "/")
    assert 'const esc = (s) => String(s ?? "").replace' in body

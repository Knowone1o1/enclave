"""Local Wi-Fi link for the phone (backlog task 50a, P2a).

While a pairing code is offered or a phone is paired, the laptop also listens on the local
network so the phone app can reach it. This listener is separate from the window's server:

  * it speaks HTTPS only, with the RAM-only certificate from `keystone/phone.py` (the one whose
    fingerprint is in the QR, so the phone can check it is talking to this laptop);
  * it serves the phone API only. The window's routes (`/api/chat`, `/api/unlock`, ...) are
    never answered here: anything that isn't a phone route is "404 not found";
  * `POST /api/phone/pair {"code"}` -> `{"token"}` is the only route that works without a token.
    Every other `/api/phone/*` route needs `Authorization: Bearer <token>`, else 401.
  * it stops when no code is offered and no phone is paired, and on Lock, a closed window,
    Quit, Eject or an unplugged key (task 53, `App.end_phone`). A request that still gets in
    while Enclave is locked is answered 409 `{"error": "Enclave is locked ...", "locked": true}`.

Task 50b adds, on the same token check, the phone's versions of the window's routes:
  * `POST /api/phone/chat {"text", "agent"}` -> streamed NDJSON, the same events as the window;
  * `GET  /api/phone/ideas` -> `{"ready", "suggestions", "brief", "done_for_you"}` (the "For you" ideas and today's rule runs);
  * `POST /api/phone/do {"id"}` -> "Do it" on an idea, streamed like a chat turn;
  * `POST /api/phone/approve {"id", "ok", "picks", "pin"}` -> Allow / Don't allow.
They call the very same `App.api_*` methods as the window, so the busy lock (409 while an
answer is being written) and the approval gate (`App._approve`, PIN for sensitive actions)
are exactly the window's. Nothing here decides on its own whether an action may run.

Task 60 adds `POST /api/phone/calendar {"events": [...]}` -> `{"events": 12}`: the phone's own
calendar (titles + times only), kept encrypted in the vault and read-only for Enclave.

Task 52 adds `POST /api/phone/health {"days": [...]}` -> `{"days": ["2026-11-24", ...]}`: the
app's "Send today's health" (the same JSON as its Export file), stored in the open vault, after
which the proactive check runs again so a new idea can appear in the window.

About the certificate: Python's `ssl` module can only load a certificate and key from files.
So for the split second it takes to start, the certificate (public) and the private key
*encrypted with a random password that exists only in RAM* are written to a fresh folder on
the key, loaded, and deleted again. The file on disk is useless without that password.
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives import serialization

from . import phone

PREFIX = "/api/phone/"
LOCKED = "Enclave is locked \u2014 plug in your key."   # task 53: the app shows this as is
IDLE_CHECK_SECS = phone.CODE_SECS + 5   # after an offer: stop again if nobody paired


def tls_context(pairing: phone.Pairing, workdir: str) -> ssl.SSLContext:
    """A server TLS context with the pairing certificate (see the note at the top)."""
    if pairing.cert_pem is None or pairing.key_pem is None:
        raise RuntimeError("No pairing certificate yet: make an offer first.")
    password = secrets.token_bytes(32)
    key = serialization.load_pem_private_key(pairing.key_pem, password=None)
    enc_key = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.BestAvailableEncryption(password))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    os.makedirs(workdir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="phone-tls-", dir=workdir)
    try:
        cert_file, key_file = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
        with open(cert_file, "wb") as fh:
            fh.write(pairing.cert_pem)
        with open(key_file, "wb") as fh:
            fh.write(enc_key)
        ctx.load_cert_chain(cert_file, key_file, password=password)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ctx


class PhoneHandler(BaseHTTPRequestHandler):
    """Requests from the phone on the LAN socket. `link` is set per server (see PhoneLink)."""
    server_version = "Enclave"
    timeout = 15                    # a phone that connects and says nothing is dropped

    def log_message(self, *args):   # nothing about the phone's requests is logged
        pass

    @property
    def link(self) -> "PhoneLink":
        return self.server.link

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if n <= 0 or n > 256_000:         # a phone calendar of ~400 events fits
            return {}
        try:
            data = json.loads(self.rfile.read(n))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _token_ok(self) -> bool:
        auth = self.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and self.link.pairing.check(auth[7:].strip())

    def _route(self, method: str) -> None:
        path = self.path.split("?")[0]
        if not path.startswith(PREFIX) or path == PREFIX + "offer":   # window-only routes
            return self._json(404, {"error": "not found"})
        app = self.link.app
        if app is not None and not app.vault:     # task 53: locked beats "not paired"
            return self._json(409, {"error": LOCKED, "locked": True})
        if method == "POST" and path == PREFIX + "pair":
            token = self.link.pairing.redeem(self._body().get("code"))
            if not token:
                return self._json(403, {"error": "Wrong or expired code."})
            return self._json(200, {"token": token})
        if not self._token_ok():
            return self._json(401, {"error": "Not paired."})
        if method == "GET" and path == PREFIX + "status":
            return self._json(200, {"paired": True})
        if app is None or not app.vault:
            return self._json(409, {"error": LOCKED, "locked": True})
        if method == "GET" and path == PREFIX + "ideas":
            return self._json(*app.api_ideas())
        if method == "POST" and path == PREFIX + "health":
            return self._json(*app.api_phone_health(self._body()))
        if method == "POST" and path == PREFIX + "calendar":
            return self._json(*app.api_phone_calendar(self._body()))
        if method == "POST" and path in (PREFIX + "chat", PREFIX + "do", PREFIX + "approve"):
            data = self._body()
            act = {"chat": app.api_chat, "do": app.api_do,
                   "approve": app.api_approve}[path[len(PREFIX):]]
            code, out = act(data)
            if isinstance(out, queue.Queue):
                return self._stream(out, app)
            return self._json(code, out)
        return self._json(404, {"error": "not found"})

    def _stream(self, q: queue.Queue, app) -> None:
        """The worker's events as NDJSON lines, like the window's stream. The phone sees the
        approval cards here and answers them with /api/phone/approve."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                ev = q.get()
                if ev is None:
                    break
                self.wfile.write((json.dumps(ev) + "\n").encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            app.deny_all()      # phone went away mid-answer: refuse pending actions

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


class PhoneLink:
    """Starts and stops the LAN listener for one unlocked session."""

    def __init__(self, pairing: phone.Pairing, workdir: str, app=None):
        self.pairing = pairing
        self.workdir = workdir
        self.app = app              # the window's App (task 50b): chat, ideas, approve
        self.server: ThreadingHTTPServer | None = None
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    @property
    def running(self) -> bool:
        return self.server is not None

    @property
    def port(self) -> int | None:
        return self.server.server_address[1] if self.server else None

    def start(self, host: str, port: int) -> int:
        """Listen on host:port (port 0 = any free port). Returns the port. Already running -> same port."""
        with self._lock:
            if self.server is not None:
                return self.server.server_address[1]
            ctx = tls_context(self.pairing, self.workdir)
            server = ThreadingHTTPServer((host, port), PhoneHandler)
            server.daemon_threads = True
            # The TLS handshake happens in the request's own thread, so a slow phone can't
            # hold up the others.
            server.socket = ctx.wrap_socket(server.socket, server_side=True,
                                            do_handshake_on_connect=False)
            server.link = self
            server.handle_error = lambda *a: None   # a failed TLS handshake isn't printed
            self.server = server
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server.server_address[1]

    def stop(self) -> None:
        """Close the LAN socket. Safe to call any time (also when not running)."""
        with self._lock:
            server, self.server = self.server, None
            if self._timer:
                self._timer.cancel()
                self._timer = None
        if server is not None:
            server.shutdown()
            server.server_close()

    def stop_if_idle(self) -> bool:
        """Stop when no code is offered and no phone is paired. True if it stopped."""
        if self.running and not self.pairing.code_active() and not self.pairing.paired():
            self.stop()
            return True
        return False

    def check_later(self, secs: float = IDLE_CHECK_SECS) -> None:
        """After an offer: if nobody paired by the time the code runs out, stop listening."""
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(secs, self.stop_if_idle)
            self._timer.daemon = True
            self._timer.start()

"""Phone pairing, laptop side (backlog task 49a, P1a).

"Pair phone" in Settings asks this module for a pairing offer:
  - the laptop's address on the local network and the port the phone will use,
  - a one-time 6-digit code (valid 2 minutes, works once),
  - the fingerprint of the laptop's TLS certificate, so the phone can check it is talking
    to *this* laptop and not to something in between.

The phone sends the code back; a right code gives it a random session token. Everything here
lives in RAM only: the code, the token and the certificate (with its private key) are made
fresh for each unlocked session and are gone after Lock. Nothing is written to disk.

This module does not listen on the network. The LAN listener that uses it is
`keystone/phone_link.py` (task 50a).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import socket
import threading
import time

CODE_SECS = 120          # a pairing code works for 2 minutes
MAX_TRIES = 5            # this many wrong codes and the current code stops working
DEFAULT_PORT = 8443      # where the phone will connect (task 50)


def lan_address() -> str:
    """The laptop's IPv4 address on the local network (e.g. 192.168.1.20).

    Connecting a UDP socket sends no packet; it only asks the OS which network card it
    would use. Falls back to 127.0.0.1 when there's no network.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def make_cert(name: str = "Enclave") -> tuple[bytes, bytes, str]:
    """A fresh self-signed certificate. Returns (cert PEM, private key PEM, SHA-256 fingerprint).

    The fingerprint is the SHA-256 of the certificate (DER bytes), as 64 hex characters.
    Kept in RAM only by `Pairing`; the private key is never written anywhere.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=30))
            .sign(key, hashes.SHA256()))
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    fp = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    return cert_pem, key_pem, fp


class Pairing:
    """Pairing codes and phone session tokens for one unlocked session (RAM only)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self.end()

    def end(self) -> None:
        """Forget everything: code, tokens, certificate. Called on Lock."""
        with self._lock:
            self._code: str | None = None
            self._code_until = 0.0
            self._tries = 0
            self._tokens: set[str] = set()
            self.cert_pem: bytes | None = None
            self.key_pem: bytes | None = None
            self.fingerprint: str | None = None

    def ensure_cert(self) -> str:
        """Make this session's certificate if there isn't one yet. Returns its fingerprint."""
        with self._lock:
            if self.fingerprint is None:
                self.cert_pem, self.key_pem, self.fingerprint = make_cert()
            return self.fingerprint

    def offer(self, host: str | None = None, port: int = DEFAULT_PORT) -> dict:
        """Make a new one-time code (the old one stops working) and return what the QR holds."""
        self.ensure_cert()
        with self._lock:
            self._code = f"{secrets.randbelow(1_000_000):06d}"
            self._code_until = self._clock() + CODE_SECS
            self._tries = 0
            host = host or lan_address()
            qr = f"enclave://pair?h={host}&p={port}&c={self._code}&f={self.fingerprint}"
            return {"host": host, "port": port, "code": self._code,
                    "fingerprint": self.fingerprint, "expires_in": CODE_SECS, "qr": qr}

    def redeem(self, code) -> str | None:
        """The phone sends the code. Right, fresh and unused -> a new session token; else None."""
        with self._lock:
            if self._code is None:
                return None
            if self._clock() > self._code_until:
                self._code = None
                return None
            if not isinstance(code, str) or not secrets.compare_digest(code, self._code):
                self._tries += 1
                if self._tries >= MAX_TRIES:      # stop guessing: the code is burned
                    self._code = None
                return None
            self._code = None                     # one use only
            token = secrets.token_urlsafe(32)
            self._tokens.add(token)
            return token

    def check(self, token) -> bool:
        """Is this a session token we gave out in this unlocked session?"""
        if not isinstance(token, str) or not token:
            return False
        with self._lock:
            return any(secrets.compare_digest(token, t) for t in self._tokens)

    def paired(self) -> bool:
        with self._lock:
            return bool(self._tokens)

    def code_active(self) -> bool:
        with self._lock:
            return self._code is not None and self._clock() <= self._code_until

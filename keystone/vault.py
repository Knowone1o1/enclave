"""Encrypted memory vault.

Everything the assistant remembers lives in one SQLite file. Every row's
payload is encrypted with a random vault key (Fernet / AES-128-CBC + HMAC).
That key is stored only locked with the PIN (scrypt) and, optionally, with the
24-word recovery code. Without the PIN or the code the file is unreadable.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .recovery_words import BadRecoveryCode, make_words, normalise  # noqa: F401

VERIFY_PLAINTEXT = b"keystone-vault-ok"
FORMAT = "2"


class WrongPin(Exception):
    pass


class WrongRecoveryCode(WrongPin):
    """The 24 words are well-formed but don't open this vault."""


def _derive_key(pin: str, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1)
    return base64.urlsafe_b64encode(kdf.derive(pin.encode()))


@dataclass
class Memory:
    id: int
    kind: str          # "fact" | "note" | "log" | "health" | "chat"
    text: str
    created: float
    embedding: list[float] | None = None


class Vault:
    """Format 2 (docs/RECOVERY_KEY.md): a random vault key encrypts every row. The key is
    stored only "wrapped" (locked): once with a key made from the PIN (`wrap:pin`) and, once the
    user made a recovery code, once with a key made from the 24 words (`wrap:recovery`).
    Old vaults (format 1: rows encrypted straight with scrypt(PIN)) are moved to format 2 on
    the first unlock: new random key, every row re-encrypted in one transaction."""

    def __init__(self, path: str, pin: str):
        new = not os.path.exists(path)
        self._connect(path)
        self._legacy_salt = None       # set only if migrating an old vault failed
        if str(self._meta("format")) == FORMAT:
            self._use_key(self._unwrap("pin", pin))       # raises WrongPin
        elif new or self._meta("salt") is None:
            key = Fernet.generate_key()
            with self._lock:
                self._set_wrap("pin", pin, key)
                self._set_meta("verify", Fernet(key).encrypt(VERIFY_PLAINTEXT))
                self._set_meta("format", FORMAT)
                self.db.commit()
            self._use_key(key)
        else:                                             # format 1: migrate (option B)
            salt = self._meta("salt")
            old = Fernet(_derive_key(pin, salt))
            try:
                assert old.decrypt(self._meta("verify")) == VERIFY_PLAINTEXT
            except (InvalidToken, AssertionError):
                raise WrongPin("Wrong PIN — vault stays locked.")
            try:
                self._rekey(old, pin)
            except Exception:
                if str(self._meta("format")) == FORMAT:
                    raise          # committed but didn't re-open: leave vault.db.bak alone
                # rolled back: keep working on the old format; the next unlock tries again
                self.f, self._key, self._legacy_salt = old, None, salt
                self._legacy_verify = self._meta("verify")

    def _connect(self, path: str) -> None:
        self.path = path
        # check_same_thread=False: the window app uses the vault from worker threads.
        # Every database call takes self._lock, so the memory panel can read while a chat
        # turn is writing (no half-finished reads, no interleaved commits).
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v BLOB)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, kind TEXT, created REAL, blob BLOB)"
        )

    @classmethod
    def open_with_recovery(cls, path: str, code, new_pin: str) -> "Vault":
        """Forgot the PIN: unlock with the 24 words and set `new_pin`. The rows don't change.
        Raises BadRecoveryCode (typo, checked before any slow work) or WrongRecoveryCode."""
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        code = normalise(code)
        v = cls.__new__(cls)
        v._connect(path)
        v._legacy_salt = None
        try:
            key = v._unwrap("recovery", code, WrongRecoveryCode)
        except Exception:
            v.close()
            raise
        with v._lock:
            v._set_wrap("pin", new_pin, key)
            v.db.commit()
        v._use_key(key)
        return v

    # --- the wrapped vault key
    def _use_key(self, key: bytes) -> None:
        self._key, self.f = key, Fernet(key)
        # kept in memory so check_pin() never touches the database (it can run while a
        # chat turn is using the vault from another thread)
        self._pin_salt, self._pin_wrap = self._meta("salt:pin"), self._meta("wrap:pin")

    def _set_wrap(self, name: str, secret: str, key: bytes) -> None:
        """Lock `key` with a key made from `secret` (new salt). The caller commits."""
        salt = os.urandom(16)
        self._set_meta("salt:" + name, salt)
        self._set_meta("wrap:" + name, Fernet(_derive_key(secret, salt)).encrypt(key))

    def _unwrap(self, name: str, secret: str, error=WrongPin) -> bytes:
        salt, wrap = self._meta("salt:" + name), self._meta("wrap:" + name)
        try:
            key = Fernet(_derive_key(str(secret), salt)).decrypt(wrap)
            assert Fernet(key).decrypt(self._meta("verify")) == VERIFY_PLAINTEXT
            return key
        except (InvalidToken, AssertionError, ValueError, TypeError):
            raise error("Wrong PIN — vault stays locked." if error is WrongPin
                        else "That recovery code doesn't open this vault.")

    def _rekey(self, old_f: Fernet, pin: str, code: str | None = None) -> None:
        """New random vault key; every row re-encrypted and the wraps rewritten in ONE
        transaction. A backup copy sits next to the vault (on the key) until the new file
        opens with the PIN. Used by the format-1 migration and by rotate_key()."""
        key = Fernet.generate_key()
        new_f = Fernet(key)
        bak = self.path + ".bak"
        with self._lock:
            shutil.copyfile(self.path, bak)
            try:
                rows = self.db.execute("SELECT id, blob FROM items").fetchall()
                for id_, blob in rows:
                    self.db.execute("UPDATE items SET blob=? WHERE id=?",
                                    (new_f.encrypt(old_f.decrypt(blob)), id_))
                self._set_wrap("pin", pin, key)
                if code:
                    self._set_wrap("recovery", code, key)
                else:   # a wrap of the old key would be useless; don't keep it around
                    self.db.execute("DELETE FROM meta WHERE k IN ('salt:recovery','wrap:recovery')")
                self._set_meta("verify", new_f.encrypt(VERIFY_PLAINTEXT))
                self._set_meta("format", FORMAT)
                self.db.execute("DELETE FROM meta WHERE k='salt'")
                self.db.commit()
            except BaseException:
                self.db.rollback()
                os.remove(bak)
                raise
            self._unwrap("pin", pin)          # re-open check; on failure the backup stays
            os.remove(bak)
            self._legacy_salt = None
            self._use_key(key)

    def _need_format2(self) -> None:
        if self._legacy_salt is not None:
            raise RuntimeError("This vault still uses the old format; unlock it again first.")

    def check_pin(self, pin: str) -> bool:
        """True if `pin` is this vault's PIN. Used to confirm sensitive actions.
        The recovery code is never accepted here."""
        try:
            if self._legacy_salt is not None:
                f = Fernet(_derive_key(str(pin), self._legacy_salt))
                return f.decrypt(self._legacy_verify) == VERIFY_PLAINTEXT
            f = Fernet(_derive_key(str(pin), self._pin_salt))
            return f.decrypt(self._pin_wrap) == self._key
        except (InvalidToken, ValueError, TypeError):
            return False

    def change_pin(self, old_pin: str, new_pin: str) -> None:
        """Re-lock the vault key with a new PIN. No row is re-encrypted."""
        self._need_format2()
        if not self.check_pin(old_pin):
            raise WrongPin("Wrong PIN — nothing changed.")
        with self._lock:
            self._set_wrap("pin", new_pin, self._key)
            self.db.commit()
            self._use_key(self._key)

    def has_recovery(self) -> bool:
        return self._meta("wrap:recovery") is not None

    def new_recovery_code(self) -> list[str]:
        """Make a new recovery code and return its 24 words. Only the wrap is stored; show the
        words once and forget them. The old code stops working at once.
        The caller asks for the PIN first (sensitive action)."""
        self._need_format2()
        words = make_words()
        with self._lock:
            self._set_wrap("recovery", " ".join(words), self._key)
            self.db.commit()
        return words

    def rotate_key(self, pin: str, code=None) -> list[str] | None:
        """New random vault key, every row re-encrypted, so an old copy of the file plus an
        old PIN can no longer read the current rows. Needs the PIN. If `code` (the current 24
        words) is given it keeps working; otherwise, when the vault had a recovery code, a new
        one is made and its words are returned (show them once). Returns None otherwise."""
        self._need_format2()
        if not self.check_pin(pin):
            raise WrongPin("Wrong PIN — nothing changed.")
        words = None
        if code is not None:
            code = normalise(code)
            self._unwrap("recovery", code, WrongRecoveryCode)
        elif self.has_recovery():
            words = make_words()
            code = " ".join(words)
        self._rekey(self.f, pin, code)
        return words

    # --- settings (small on/off values; stored next to the salt, not personal data)
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            v = self._meta("setting:" + key)
            return default if v is None else (v.decode() if isinstance(v, bytes) else str(v))

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._set_meta("setting:" + key, str(value))
            self.db.commit()

    # --- meta helpers
    def _meta(self, k):
        with self._lock:
            row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return row[0] if row else None

    def _set_meta(self, k, v):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))

    # --- CRUD
    def add(self, text: str, kind: str = "fact", embedding: list[float] | None = None) -> int:
        with self._lock:
            blob = self.f.encrypt(json.dumps({"text": text, "emb": embedding}).encode())
            cur = self.db.execute(
                "INSERT INTO items (kind, created, blob) VALUES (?,?,?)", (kind, time.time(), blob)
            )
            self.db.commit()
            return cur.lastrowid

    def all(self, kind: str | None = None) -> list[Memory]:
        with self._lock:
            q, args = "SELECT id, kind, created, blob FROM items", ()
            if kind:
                q, args = q + " WHERE kind=?", (kind,)
            out = []
            for id_, k, created, blob in self.db.execute(q + " ORDER BY id", args):
                d = json.loads(self.f.decrypt(blob))
                out.append(Memory(id_, k, d["text"], created, d.get("emb")))
            return out

    def items(self, kinds=("fact", "note")) -> list[Memory]:
        """Decrypt only the given kinds (skips the action log)."""
        with self._lock:
            marks = ",".join("?" * len(kinds))
            out = []
            for id_, k, created, blob in self.db.execute(
                    f"SELECT id, kind, created, blob FROM items WHERE kind IN ({marks}) ORDER BY id",
                    tuple(kinds)):
                d = json.loads(self.f.decrypt(blob))
                out.append(Memory(id_, k, d["text"], created, d.get("emb")))
            return out

    def update(self, item_id: int, text: str) -> bool:
        """Re-encrypt an item's text in place (used for saved conversations)."""
        with self._lock:
            blob = self.f.encrypt(json.dumps({"text": text, "emb": None}).encode())
            cur = self.db.execute("UPDATE items SET blob=? WHERE id=?", (blob, item_id))
            self.db.commit()
            return cur.rowcount > 0

    def set_embedding(self, item_id: int, embedding: list[float]) -> bool:
        """Add a search embedding to an item saved without one (text unchanged)."""
        with self._lock:
            row = self.db.execute("SELECT blob FROM items WHERE id=?", (item_id,)).fetchone()
            if not row:
                return False
            d = json.loads(self.f.decrypt(row[0]))
            d["emb"] = embedding
            self.db.execute("UPDATE items SET blob=? WHERE id=?",
                            (self.f.encrypt(json.dumps(d).encode()), item_id))
            self.db.commit()
            return True

    def delete(self, item_id: int) -> bool:
        with self._lock:
            cur = self.db.execute("DELETE FROM items WHERE id=?", (item_id,))
            self.db.commit()
            return cur.rowcount > 0

    # --- recall
    def search(self, query: str, query_emb: list[float] | None = None, k: int = 5,
               kinds=("fact", "note")) -> list[Memory]:
        items = self.items(kinds)
        if not items:
            return []
        if query_emb is not None and all(m.embedding for m in items):
            scored = [(_cosine(query_emb, m.embedding), m) for m in items]
        else:  # keyword fallback when no embedding model is available
            qw = _words(query)
            scored = [(_overlap(qw, _words(m.text)), m) for m in items]
        scored.sort(key=lambda s: s[0], reverse=True)
        return [m for s, m in scored[:k] if s > 0]

    def close(self):
        with self._lock:
            self.db.close()


_STOP = {"the", "a", "an", "is", "are", "my", "i", "me", "you", "what", "do", "to", "of",
         "and", "in", "on", "for", "it", "at", "be", "was", "with", "about", "know",
         "where", "did", "does", "am", "how", "which", "who", "when", "your", "can", "give",
         "tell", "please", "have", "has", "im", "any", "some", "summary", "this", "that"}


def _words(t: str) -> set[str]:
    # plural "s" dropped so "car" and "cars" match
    return {(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
            for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in _STOP}


def _overlap(qw: set[str], tw: set[str]) -> float:
    """Share of query words found in the text; a word also matches a longer form of it
    ("intern" ~ "internship", "car" ~ "cars")."""
    if not qw:
        return 0.0
    hits = sum(1 for q in qw if q in tw or (len(q) >= 5 and any(t.startswith(q) for t in tw)))
    return hits / len(qw)


def _cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)); nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0

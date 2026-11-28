"""The 24-word recovery code (task 6b, design in docs/RECOVERY_KEY.md).

24 words from the BIP39 English list (keystone/wordlist.txt, 2048 words, MIT licence):
256 random bits + an 8-bit checksum, exactly like BIP39. The checksum lives in the last
word, so a typo is caught here, before any slow key work. The first 4 letters of every
word are unique, so "abou" is enough for "about".

Nothing in this module stores or logs the words.
"""
from __future__ import annotations

import hashlib
import os
import secrets

_WORDS: list[str] | None = None


class BadRecoveryCode(ValueError):
    """The words can't be a recovery code (wrong count, unknown word or bad checksum).
    The message is safe to show: it never contains the words themselves."""


def wordlist() -> list[str]:
    global _WORDS
    if _WORDS is None:
        with open(os.path.join(os.path.dirname(__file__), "wordlist.txt"), encoding="utf-8") as fh:
            _WORDS = fh.read().split()
        assert len(_WORDS) == 2048, "keystone/wordlist.txt must have 2048 words"
    return _WORDS


def _to_words(entropy: bytes) -> list[str]:
    bits = int.from_bytes(entropy, "big") << 8 | hashlib.sha256(entropy).digest()[0]
    words = wordlist()
    return [words[(bits >> (11 * (23 - i))) & 0x7FF] for i in range(24)]


def make_words() -> list[str]:
    """A fresh random recovery code: 24 words."""
    return _to_words(secrets.token_bytes(32))


def normalise(code: str | list[str]) -> str:
    """Check the code and return it as 24 full lower-case words joined by single spaces.

    Accepts extra spaces, capitals, and the first 4 letters of a word instead of the whole word.
    Raises BadRecoveryCode with a message like "Word 7 doesn't look right"."""
    parts = code.split() if isinstance(code, str) else [str(w) for w in code]
    parts = [p.strip().lower() for p in parts if p.strip()]
    if len(parts) != 24:
        raise BadRecoveryCode(f"A recovery code has 24 words; this one has {len(parts)}.")
    words = wordlist()
    by_prefix = {w[:4]: w for w in words}
    full = []
    for i, p in enumerate(parts, 1):
        w = by_prefix.get(p[:4])
        # the whole word, or at least its first 4 letters ("act" has only 3)
        if w is None or not w.startswith(p) or len(p) < min(4, len(w)):
            raise BadRecoveryCode(f"Word {i} doesn't look right.")
        full.append(w)
    index = {w: n for n, w in enumerate(words)}
    bits = 0
    for w in full:
        bits = bits << 11 | index[w]
    entropy = (bits >> 8).to_bytes(32, "big")
    if hashlib.sha256(entropy).digest()[0] != bits & 0xFF:
        raise BadRecoveryCode("These words don't fit together. Check each word against your paper.")
    return " ".join(full)

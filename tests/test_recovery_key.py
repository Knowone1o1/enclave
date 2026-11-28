"""Task 6b-1: envelope vault format, recovery code, change PIN, migration, rotate.
Tests from docs/RECOVERY_KEY.md. No model, no network."""
import base64
import os
import sqlite3

import pytest
from cryptography.fernet import Fernet, InvalidToken

from keystone import recovery_words as rw
from keystone.vault import (BadRecoveryCode, Vault, WrongPin, WrongRecoveryCode,
                            VERIFY_PLAINTEXT, _derive_key)


def meta(path, k):
    db = sqlite3.connect(path)
    row = db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    db.close()
    return row[0] if row else None


def blobs(path):
    db = sqlite3.connect(path)
    rows = [b for (b,) in db.execute("SELECT blob FROM items ORDER BY id")]
    db.close()
    return rows


def make_format1(path, pin, texts):
    """A vault as the old code wrote it: rows encrypted straight with scrypt(PIN, salt)."""
    import json
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v BLOB)")
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, kind TEXT, created REAL, blob BLOB)")
    salt = os.urandom(16)
    f = Fernet(_derive_key(pin, salt))
    db.execute("INSERT INTO meta VALUES ('salt', ?)", (salt,))
    db.execute("INSERT INTO meta VALUES ('verify', ?)", (f.encrypt(VERIFY_PLAINTEXT),))
    db.execute("INSERT INTO meta VALUES ('setting:x', '1')")
    for t in texts:
        db.execute("INSERT INTO items (kind, created, blob) VALUES ('fact', 0, ?)",
                   (f.encrypt(json.dumps({"text": t, "emb": None}).encode()),))
    db.commit()
    db.close()
    return f


# --- the words
def test_words_are_24_bip39_words_with_checksum():
    words = rw.make_words()
    assert len(words) == 24 and all(w in rw.wordlist() for w in words)
    assert rw.normalise(words) == " ".join(words)
    # capitals, extra spaces and 4-letter prefixes all give the same code
    messy = "  ".join(w[:4].upper() for w in words)
    assert rw.normalise(messy) == " ".join(words)


def test_known_bip39_vector():
    # official BIP39 test vector: 32 zero bytes -> "abandon" x23 + "art"
    assert rw._to_words(bytes(32)) == ["abandon"] * 23 + ["art"]
    rw.normalise("abandon " * 23 + "art")


def test_typo_caught_by_word_or_checksum():
    words = rw.make_words()
    bad = list(words)
    bad[6] = "zzzz"
    with pytest.raises(BadRecoveryCode, match="Word 7"):
        rw.normalise(bad)
    with pytest.raises(BadRecoveryCode, match="24 words"):
        rw.normalise(words[:23])


# Fixed entropy whose words 1 and 2 swapped fail the checksum (checked by hand).
FIXED = bytes(range(32))


def test_swapped_words_caught_by_checksum_fixed_code():
    words = rw._to_words(FIXED)
    swapped = list(words)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    assert swapped != words
    with pytest.raises(BadRecoveryCode, match="don't fit together"):
        rw.normalise(swapped)


def test_swapped_words_never_give_the_same_code():
    """The checksum is only 8 bits, so about 1 random code in 256 still passes it after a
    swap. That is fine: it is then a *different* code, which the vault refuses as the wrong
    one. So the rule that always holds is: caught, or a different code."""
    for _ in range(50):
        words = rw.make_words()
        swapped = list(words)
        swapped[0], swapped[1] = swapped[1], swapped[0]
        if swapped == words:
            continue
        try:
            assert rw.normalise(swapped) != " ".join(words)
        except BadRecoveryCode:
            pass


# --- format 2
def test_new_vault_is_format2_and_pin_works(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.add("I study in Leiden")
    assert meta(p, "format") == "2" and meta(p, "wrap:pin") and meta(p, "salt") is None
    assert v.check_pin("1234") and not v.check_pin("9999")
    v.close()
    assert [m.text for m in Vault(p, "1234").all()] == ["I study in Leiden"]
    with pytest.raises(WrongPin):
        Vault(p, "9999")


def test_recovery_resets_pin_and_old_pin_fails(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.add("secret fact")
    assert not v.has_recovery()
    words = v.new_recovery_code()
    assert v.has_recovery()
    v.close()
    v2 = Vault.open_with_recovery(p, " ".join(w.upper() for w in words), "4321")
    assert [m.text for m in v2.all()] == ["secret fact"]
    assert v2.check_pin("4321") and not v2.check_pin("1234")
    assert not v2.check_pin(" ".join(words))          # the code is never a PIN
    v2.close()
    with pytest.raises(WrongPin):
        Vault(p, "1234")
    assert Vault(p, "4321").all()[0].text == "secret fact"


def test_wrong_or_typo_code_fails(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.new_recovery_code()
    v.close()
    with pytest.raises(WrongRecoveryCode):
        Vault.open_with_recovery(p, rw.make_words(), "0000")    # valid words, other code
    with pytest.raises(BadRecoveryCode):
        Vault.open_with_recovery(p, "about " * 24, "0000")      # checksum
    assert Vault(p, "1234").check_pin("1234")                   # PIN untouched


def test_no_recovery_code_yet_cannot_recover(tmp):
    p = os.path.join(tmp, "vault.db")
    Vault(p, "1234").close()
    with pytest.raises(WrongRecoveryCode):
        Vault.open_with_recovery(p, rw.make_words(), "0000")


def test_new_recovery_code_makes_old_one_fail(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    old = v.new_recovery_code()
    new = v.new_recovery_code()
    v.close()
    with pytest.raises(WrongRecoveryCode):
        Vault.open_with_recovery(p, old, "0000")
    Vault.open_with_recovery(p, new, "0000").close()


def test_change_pin_keeps_rows_and_does_not_reencrypt(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    for t in ("a", "b", "c"):
        v.add(t)
    before = blobs(p)
    with pytest.raises(WrongPin):
        v.change_pin("0000", "5555")
    v.change_pin("1234", "5555")
    assert v.check_pin("5555") and not v.check_pin("1234")
    assert blobs(p) == before
    v.close()
    assert [m.text for m in Vault(p, "5555").all()] == ["a", "b", "c"]


# --- migration (option B)
def test_migrates_format1_vault(tmp):
    p = os.path.join(tmp, "vault.db")
    old_f = make_format1(p, "1234", ["one", "two"])
    v = Vault(p, "1234")
    assert [m.text for m in v.all()] == ["one", "two"]
    assert v.get_setting("x") == "1"
    assert meta(p, "format") == "2" and meta(p, "salt") is None
    assert not os.path.exists(p + ".bak")
    for b in blobs(p):                    # the old PIN-derived key opens nothing any more
        with pytest.raises(InvalidToken):
            old_f.decrypt(b)
    v.close()
    assert [m.text for m in Vault(p, "1234").all()] == ["one", "two"]


def test_migration_wrong_pin_changes_nothing(tmp):
    p = os.path.join(tmp, "vault.db")
    make_format1(p, "1234", ["one"])
    before = blobs(p)
    with pytest.raises(WrongPin):
        Vault(p, "9999")
    assert blobs(p) == before and meta(p, "salt") is not None


def test_migration_failure_rolls_back_and_keeps_working(tmp, monkeypatch):
    p = os.path.join(tmp, "vault.db")
    make_format1(p, "1234", ["one", "two"])
    before = blobs(p)

    def boom(self, *a, **k):
        raise OSError("key pulled out")
    monkeypatch.setattr(Vault, "_set_wrap", boom)
    v = Vault(p, "1234")
    assert [m.text for m in v.all()] == ["one", "two"]
    assert v.check_pin("1234") and not v.check_pin("0000")
    assert blobs(p) == before and meta(p, "format") is None
    assert not os.path.exists(p + ".bak")
    with pytest.raises(RuntimeError):
        v.new_recovery_code()
    v.close()
    monkeypatch.undo()
    assert [m.text for m in Vault(p, "1234").all()] == ["one", "two"]
    assert meta(p, "format") == "2"


# --- rotate
def test_rotate_makes_old_copy_plus_old_pin_useless(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.add("before copy")
    words = v.new_recovery_code()
    v.close()
    with open(p, "rb") as fh:
        stolen = fh.read()                        # someone copies the file...
    v = Vault(p, "1234")
    v.change_pin("1234", "7777")                  # ...the user changes the PIN...
    assert v.rotate_key("7777", words) is None    # ...and rotates, keeping the same code
    v.add("after rotate")
    v.close()
    # the thief: old file + old PIN -> old vault key
    cp = os.path.join(tmp, "copy.db")
    with open(cp, "wb") as fh:
        fh.write(stolen)
    salt, wrap = meta(cp, "salt:pin"), meta(cp, "wrap:pin")
    old_key = Fernet(_derive_key("1234", salt)).decrypt(wrap)
    for b in blobs(p):
        with pytest.raises(InvalidToken):
            Fernet(old_key).decrypt(b)
    # the owner: everything opens with the current PIN and the same recovery code
    assert [m.text for m in Vault(p, "7777").all()] == ["before copy", "after rotate"]
    v = Vault.open_with_recovery(p, words, "8888")
    assert len(v.all()) == 2
    v.close()


def test_rotate_without_code_gives_new_code(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.add("x")
    old = v.new_recovery_code()
    with pytest.raises(WrongPin):
        v.rotate_key("0000")
    new = v.rotate_key("1234")
    assert new and new != old
    with pytest.raises(WrongRecoveryCode):
        v.rotate_key("1234", old)
    v.close()
    with pytest.raises(WrongRecoveryCode):
        Vault.open_with_recovery(p, old, "0000")
    assert Vault.open_with_recovery(p, new, "0000").all()[0].text == "x"


def test_rotate_without_any_recovery_code(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.add("x")
    assert v.rotate_key("1234") is None and not v.has_recovery()
    assert v.all()[0].text == "x"
    v.close()


# --- nothing leaks
def test_no_code_or_vault_key_in_any_file(tmp):
    p = os.path.join(tmp, "vault.db")
    v = Vault(p, "1234")
    v.add("hello")
    words = v.new_recovery_code()
    v.rotate_key("1234", words)
    key = v._key
    v.close()
    code = " ".join(words).encode()
    raw_key = base64.urlsafe_b64decode(key)
    for root, _, files in os.walk(tmp):
        for name in files:
            with open(os.path.join(root, name), "rb") as fh:
                data = fh.read()
            assert code not in data and key not in data and raw_key not in data
            assert words[0].encode() + b" " + words[1].encode() not in data
    assert os.listdir(tmp) == ["vault.db"]

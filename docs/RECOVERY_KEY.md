# Recovery code — design (task 6a)

Status: **approved by the owner (2026-11-22): build it, 24 words, migration option B.** Vault part built (6b-1); window/CLI flows are 6b-2. Task 6b implements it
(security-critical: `keystone/vault.py`, label `needs-owner`).

## The problem

Today the vault key *is* the PIN: `vault.py` runs `scrypt(PIN, salt)` and uses the result as the
Fernet key for every row. That is simple and safe, but it has two weak spots:

1. **Forgot the PIN = everything is gone.** There is no way back in.
2. **Changing the PIN means re-encrypting every row**, because the key changes with it.

We want a way to reset the PIN without making the encryption weaker. "Weaker" would mean, for
example, storing the PIN, storing the vault key in plain text, or letting Enclave open the vault
without the PIN or the recovery code.

## The idea in one picture

```
            random vault key (32 bytes, made once, never written down as-is)
                 │  encrypts every row in the vault (Fernet, like today)
     ┌───────────┴────────────┐
 locked with the PIN     locked with the recovery code
 (wrap:pin)              (wrap:recovery)
```

- The vault gets its own **random vault key**. It encrypts the rows, exactly like today's key.
- The vault key is stored twice, **each copy locked** ("wrapped"):
  once with a key made from the PIN, once with a key made from the recovery code.
- Either the PIN *or* the recovery code can unlock the vault key. Without one of them the file is
  as unreadable as it is today.
- A PIN reset only re-locks the small PIN copy (about 100 bytes). The rows never change.

This is called *envelope encryption*. It is also the base for task 20 (the FIDO2 chip on the key
would just be one more wrapped copy, e.g. `wrap:fido2:<id>`).

## How the code is made and shown

**Format (The owner, 2026-11-22): 24 words from the BIP39 English word list** (2048 words, MIT
licence, the list hardware wallets use). 24 words = 256 bits of randomness plus an 8-bit checksum.
The first 4 letters of each word are unique, so typing `abou` is enough for `about` and typos are
easy to catch.

The list ships as `keystone/wordlist.txt` (~13 KB, no new dependency). Words are picked with
`secrets.randbelow(2048)`; the last word carries the checksum (like BIP39) so a mistyped
code is caught before any slow key work.

**When it is shown:**

- **New vault:** right after the first PIN is set, a full-window card shows the 24 words, numbered,
  with "Write these on paper and keep them away from the key." To continue, the user ticks
  "I wrote them down" and types back two words we ask for (e.g. word 3 and word 17).
- **Existing vault:** after the first unlock with the new version, a card offers "Create a
  recovery code" (needs the PIN again, like other sensitive actions). Skipping is allowed; the
  card comes back once per day until it is done.
- **Later:** "Make a new recovery code" in the memory drawer (needs the PIN). The old code stops
  working at once.

**Rules for the code (product promise 1 and 5):**

- Shown once, never stored in plain text, never logged, never sent anywhere.
- **No copy button and no print button**: the clipboard and the print spooler live on the host PC
  and would leave a trace after unplugging. Paper only.
- The words are cleared from the page (and from memory as far as Python allows) when the card closes.

## What is stored in the vault file (`meta` table)

| key              | value                                                        |
|------------------|--------------------------------------------------------------|
| `format`         | `2` (old vaults have no `format` row = version 1)            |
| `salt:pin`       | 16 random bytes                                              |
| `wrap:pin`       | `Fernet(scrypt(PIN, salt:pin)).encrypt(vault_key)`           |
| `salt:recovery`  | 16 random bytes                                              |
| `wrap:recovery`  | `Fernet(scrypt(code, salt:recovery)).encrypt(vault_key)`     |
| `verify`         | `Fernet(vault_key).encrypt(b"keystone-vault-ok")` (as today) |

`code` is the 24 words, lower-case, joined by single spaces (so "About  ACT" and "about act" give
the same key). scrypt settings stay as today (`n=2**15, r=8, p=1`) for both wraps.

The vault key itself, the PIN and the code are **never** stored. The old `salt` row is removed
after migration.

## Flows

**Unlock with the PIN (every day):** read `salt:pin` + `wrap:pin` → derive the PIN key → unwrap the
vault key → check `verify` → open. A wrong PIN fails at the unwrap step (`WrongPin`, as today).
Same speed as today (one scrypt).

**Forgot PIN → reset:**

1. PIN screen → "Forgot your PIN?" link.
2. User types the 24 words. The checksum catches typos instantly ("Word 7 doesn't look right").
3. Enclave unwraps the vault key with the code. Wrong code → same counter and lock-out as wrong
   PINs (`pin_attempts.json`, 5 tries then 15 min), so the screen can't be used to guess.
4. User picks a new PIN → new `salt:pin`, new `wrap:pin`, all in one SQLite transaction.
5. Vault opens. The recovery code stays the same (the card offers "make a new one" if the old
   paper was seen by someone) and offers "Rotate the vault key" (see below).

**Change PIN (while unlocked):** old PIN again → new PIN → re-wrap only. No rows re-encrypted.

**Check the PIN for sensitive actions** (`check_pin`): unwrap `wrap:pin` with the PIN; true if it
works. Behaviour unchanged. The recovery code is *not* accepted for approval cards.

## What changes in `vault.py`

- `Vault.__init__(path, pin)` keeps its signature. New vault → make a random vault key, write the
  `format 2` rows. Old vault → migrate (below).
- New `Vault.open_with_recovery(path, code, new_pin)` (classmethod): unwrap with the code, set the
  new PIN, return an open `Vault`.
- New `vault.change_pin(old, new)`, `vault.rotate_key()` (shared with the migration),
  `vault.new_recovery_code() -> list[str]` (returns the words
  once, stores only the wrap), `vault.has_recovery() -> bool`.
- `check_pin` unwraps `wrap:pin` instead of re-deriving the row key.
- New small module `keystone/recovery_words.py`: make/normalise/checksum the words.
- Everything else (`add`, `all`, `search`, …) keeps using `self.f` = `Fernet(vault_key)` and does
  not change.
- `web.py` gets `POST /api/recover` and `POST /api/recovery/new` (same token / Host checks as the
  other POST routes, shared wrong-PIN counter). `cli.py` gets a "forgot PIN" prompt.

## Migration of existing vaults

Today's rows are encrypted with `scrypt(PIN, salt)`. Two options:

- **A — keep that as the vault key** and just wrap it twice. Fast, nothing re-encrypted. But the
  vault key stays *derivable from the PIN you had before migration*, forever: anyone with that old
  PIN and an old salt (e.g. a copy of the file made before migration) can rebuild the key and read
  the current file, whatever PIN you pick later.
- **B — make a fresh random vault key and re-encrypt every row** (recommended). The vault is small
  (thousands of rows at most, a few seconds on the laptop). Copies made *before* migration then
  can't open the current file.

**What B does not fix:** after migration, a PIN reset or "Change PIN" only re-wraps the vault key;
the key itself stays the same. So a copy of the file made *after* migration (with its old
`wrap:pin`) plus the PIN that was valid then still unlocks the same vault key, and that key
decrypts the current file. That is what "Rotate the vault key" (below) is for.

## Rotate the vault key

A new random vault key, every row re-encrypted with it, then `wrap:pin` and `wrap:recovery`
rewritten for the new key. Same code path as the B migration (backup on the key, one transaction,
re-open check). Needs the PIN. Re-wrapping for the recovery code needs the code itself (we never
store it): right after a reset it was just typed, so it is reused; from the drawer the user either
types the 24 words again or gets a new code shown.

- **Offered after every PIN reset** with the recovery code: "Someone may know your old PIN. Make
  old copies of the vault useless?" (recommended, takes a few seconds).
- **In the memory drawer** ("Rotate vault key") for when the user thinks someone has an old copy
  of the key's files plus an old PIN.
- After a rotation, an old copy plus the old PIN gives the *old* vault key, which no longer
  decrypts any row in the current file.

Plan for B, run on the first unlock with the new version:

1. Unlock with the PIN the old way (proves the PIN).
2. Copy `vault.db` to `vault.db.bak` **on the key** (never the host PC).
3. In one SQLite transaction: decrypt each row with the old key, encrypt with the new vault key,
   write the `format 2` rows, delete the old `salt` row. Commit.
4. Re-open with the PIN to check, then delete `vault.db.bak`. If anything fails, roll back and keep
   working on the old format; the backup is used only if the file itself is damaged.

The recovery code is *not* forced during migration; the "Create a recovery code" card does that.

## Risks and limits

- **The paper is as good as the PIN.** Whoever finds the 24 words can open the vault and set a new
  PIN. We say this clearly on the card. (Same trade-off as every password manager.)
- **The PIN is still the weak point offline.** A 4-character PIN can be brute-forced by someone who
  copies the vault file, no matter what we do in software; the wrong-PIN counter only protects the
  window. This design doesn't make that worse. The real fix is the secure chip in task 20.
- **Typing the code on a host PC** has the same keylogger risk as typing the PIN.
- **Migration crash** (key pulled out mid-way): covered by the single transaction plus the backup
  copy on the key.
- **Old copies + old PIN.** A PIN change or reset alone doesn't stop an old copy of the file plus
  the PIN that was valid then from opening the current vault; only "Rotate the vault key" does.
  The reset flow offers it, and the card explains why.
- **Deleting `vault.db.bak` doesn't wipe it.** Flash storage keeps old blocks around, so a deleted
  backup may still be readable with special tools. It is encrypted (same keys as the vault at that
  moment), so this is fine, but it counts as an "old copy" in the point above.
- **Lost PIN and lost code** = data gone, by design. We say so on the card.
- **Out of scope:** `calendar.ics` and the files folder are not inside the vault today; this
  design doesn't change that.

## Tests for 6b (with `MockLLM`, no network)

New vault has `wrap:pin` + `format 2`; PIN unlock works; wrong PIN fails; recovery code resets the
PIN and old PIN then fails; wrong code fails and counts toward the lock-out; typo caught by
checksum; new recovery code makes the old one fail; change PIN keeps all rows readable; migration
of a format-1 vault keeps all rows and removes `salt`; the old PIN-derived key no longer decrypts
anything after migration; after "rotate", an old copy of the file plus the old PIN can't decrypt
the new rows, and all rows still open with the current PIN and recovery code; no code or vault key appears in any file other than the vault.

## Decisions (The owner, 2026-11-22)

1. Build it (task 6b).
2. 24 words.
3. Migration option B: a new random vault key, every row re-encrypted once.

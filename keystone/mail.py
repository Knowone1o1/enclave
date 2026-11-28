"""Email (tasks 11a + 11b). Reads your last few emails over IMAP so Enclave can answer
"anything important in my mail?", and can save a reply as a DRAFT in your Drafts folder
(task 11b, only after you press Allow). It never sends (there is no SMTP code at all), never
deletes and never marks mail as read. You send a draft yourself, from your own mail app.

Off by default. Turn it on with "email": true in config.json, then connect once:

    python -m keystone.mail connect

It asks for the IMAP server (e.g. imap.gmail.com), your email address and an *app password*
(not your normal password; Gmail and Outlook make one under "App passwords"). They are stored
ENCRYPTED in the vault (kind "mail"), never in a file.

Only your own mail server is contacted, over TLS (port 993, certificate checked), and every
connection is listed in Settings -> "What went out".

    python -m keystone.mail test      show the last 5 emails
    python -m keystone.mail forget    remove the stored login from the vault

Mail text comes from strangers, so the model gets it fenced off as data with a note that it
must never follow requests inside it (same guard as MCP tools, task 23b).
"""
from __future__ import annotations

import email
import email.header
import email.message
import email.policy
import email.utils
import imaplib
import json
import re
import ssl
import sys

from . import netlog
from .mcp_tools import GUARD_HEAD
from .tools import Tool

KIND = "mail"
PORT = 993
TIMEOUT = 15            # seconds; the laptop must never hang on a slow mail server
MAX_N = 10              # emails per call at most (short prompts on a weak laptop)
BODY_CHARS = 300        # characters of each email body the model gets
PURPOSE = "Email (read only)"
DRAFT_PURPOSE = "Email (save a draft)"
SOURCE = "your email inbox (read only)"
DRAFT_CHARS = 4000      # longest draft body we save (a reply, not a novel)
ADDRESS = re.compile(r"[^@\s<>,;\"']+@[^@\s<>,;\"']+\.[A-Za-z]{2,}")


class MailError(Exception):
    pass


# ---- stored login (encrypted vault item, never a file)
def load_creds(vault) -> dict | None:
    items = vault.items((KIND,))
    return json.loads(items[-1].text) if items else None


def save_creds(vault, creds: dict) -> None:
    forget(vault)
    vault.add(json.dumps(creds), kind=KIND)


def forget(vault) -> int:
    old = vault.items((KIND,))
    for m in old:
        vault.delete(m.id)
    return len(old)


def is_on(cfg: dict) -> bool:
    return bool(cfg.get("email", False))


# ---- the connection
def _tls_connect(host: str, port: int):
    """IMAP over TLS with the certificate checked (never plain text, never 'trust anything')."""
    return imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(),
                             timeout=TIMEOUT)


def _text(value) -> str:
    """A header like '=?utf-8?q?Caf=C3=A9?=' -> 'Café', on one line."""
    try:
        value = str(email.header.make_header(email.header.decode_header(str(value or ""))))
    except (ValueError, LookupError):
        value = str(value or "")
    return " ".join(value.split())


def _body(msg) -> str:
    """The plain-text part of an email, squashed to one short line. HTML-only mail gets its
    tags stripped (stdlib only, no HTML parser needed for a 300-character preview)."""
    part = msg.get_body(preferencelist=("plain", "html")) if hasattr(msg, "get_body") else None
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        text = re.sub(r"(?s)<(script|style).*?</\1>|<[^>]+>", " ", text)
    text = " ".join(str(text).split())
    return text if len(text) <= BODY_CHARS else text[:BODY_CHARS - 1] + "…"


class Mailbox:
    """Reads the inbox. `connect(host, port)` returns an imaplib-like object; tests pass one
    that talks to a fake server on this laptop."""

    def __init__(self, vault, connect=_tls_connect):
        self.vault = vault
        self.connect = connect

    def _open(self, purpose: str):
        """Connect + log in with the stored login. Returns the open connection."""
        creds = load_creds(self.vault)
        if not creds:
            raise MailError("Email isn't connected yet. Run: python -m keystone.mail connect")
        host, port = creds["host"], int(creds.get("port") or PORT)
        netlog.note(host, purpose)                     # noted before connecting, like netlog.urlopen
        try:
            box = self.connect(host, port)
        except (OSError, imaplib.IMAP4.error) as e:
            raise MailError(f"Can't reach {host} ({type(e).__name__}).") from None
        try:
            box.login(creds["user"], creds["password"])
        except imaplib.IMAP4.error:
            _logout(box)
            raise MailError("The mail server refused the login. Check the app password.") from None
        except OSError as e:
            _logout(box)
            raise MailError(f"Can't reach {host} ({type(e).__name__}).") from None
        return box, creds

    def recent(self, n: int = 5) -> list[dict]:
        n = max(1, min(int(n or 5), MAX_N))
        box, _ = self._open(PURPOSE)
        try:
            box.select("INBOX", readonly=True)         # read only: nothing can change
            _, data = box.search(None, "ALL")
            ids = (data[0] or b"").split()[-n:]
            out = []
            for num in reversed(ids):                  # newest first
                _, parts = box.fetch(num, "(FLAGS BODY.PEEK[])")   # PEEK: stays unread
                raw, flags = b"", b""
                for p in parts:
                    if isinstance(p, tuple):
                        flags, raw = p[0], p[1]
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                out.append({"from": _text(msg.get("From")), "subject": _text(msg.get("Subject")),
                            "date": _text(msg.get("Date")), "body": _body(msg),
                            "unread": b"\\Seen" not in flags})
            return out
        except imaplib.IMAP4.error as e:
            raise MailError(f"The mail server said: {str(e)[:120]}") from None
        finally:
            _logout(box)

    def draft(self, to: str, subject: str, body: str) -> str:
        """Task 11b: put one email in the Drafts folder with IMAP APPEND. Nothing is sent:
        the user opens Drafts in their own mail app and presses Send there (or deletes it).
        Only ever called after the approval card said Allow (the tool needs_approval)."""
        msg = make_draft(to, subject, body, sender=(load_creds(self.vault) or {}).get("user", ""))
        box, _ = self._open(DRAFT_PURPOSE)
        try:
            folder = drafts_folder(box)
            typ, data = box.append(_quote(folder), "(\\Draft)", None, msg.as_bytes())
            if typ != "OK":
                raise MailError(f"The mail server didn't save the draft ({_said(data)}).")
            return folder
        except imaplib.IMAP4.error as e:
            raise MailError(f"The mail server said: {str(e)[:120]}") from None
        finally:
            _logout(box)


def _logout(box) -> None:
    try:
        box.logout()
    except Exception:
        pass


def _said(data) -> str:
    first = (data or [b""])[0]
    return (first.decode("utf-8", "replace") if isinstance(first, bytes) else str(first))[:120]


def _quote(folder: str) -> str:
    """IMAP folder names with spaces need quotes ("[Gmail]/Drafts" is fine either way)."""
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _one_line(text, limit: int) -> str:
    """Header values on one line: a newline in a header could add a hidden Bcc."""
    return " ".join(str(text or "").split())[:limit]


def make_draft(to: str, subject: str, body: str, sender: str = "") -> email.message.EmailMessage:
    """The draft as a normal email. Exactly one plain address in To (no Cc/Bcc: you add those
    yourself in your mail app before sending)."""
    to = _one_line(to, 200)
    found = ADDRESS.findall(to)
    if len(found) != 1:
        raise MailError("A draft needs exactly one email address to reply to.")
    body = str(body or "").strip()
    if not body:
        raise MailError("The draft is empty.")
    msg = email.message.EmailMessage(policy=email.policy.SMTP)
    if sender:
        msg["From"] = _one_line(sender, 200)
    msg["To"] = found[0]
    msg["Subject"] = _one_line(subject, 200) or "(no subject)"
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg.set_content(body[:DRAFT_CHARS])
    return msg


def drafts_folder(box) -> str:
    """The server's own Drafts folder: the one LIST marks \\Drafts (Gmail: "[Gmail]/Drafts",
    Outlook: "Drafts"), else a folder called Drafts. Never creates a folder."""
    try:
        typ, rows = box.list()
    except imaplib.IMAP4.error:
        typ, rows = "NO", []
    names = []
    for row in (rows or []) if typ == "OK" else []:
        line = row.decode("utf-8", "replace") if isinstance(row, bytes) else str(row or "")
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line.strip())
        if not m:
            continue
        name = m["name"].strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if "\\drafts" in m["flags"].lower():
            return name
        names.append(name)
    for name in names:
        if name.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower() in ("drafts", "draft"):
            return name
    return "Drafts"


# ---- what the model reads
def _defuse(text: str) -> str:
    """No email can fake our own markers or a source label."""
    return (text.replace("<<<", "‹‹‹").replace(">>>", "›››")
                .replace("[Source:", "(Source:").replace("[Sources used:", "(Sources used:"))


def describe(mails: list[dict]) -> str:
    """Counts are worked out here in Python (the 4B model is bad at counting); the mail itself
    goes inside the data fence."""
    if not mails:
        return "The inbox is empty."
    unread = sum(1 for m in mails if m["unread"])
    senders = len({m["from"] for m in mails})
    head = f"{len(mails)} newest emails, {unread} unread, from {senders} different senders."
    rows = []
    for i, m in enumerate(mails, 1):
        mark = " (unread)" if m["unread"] else ""
        rows.append(f"{i}. From: {m['from']}{mark}\n   Subject: {m['subject']}\n"
                    f"   Date: {m['date']}\n   {m['body']}")
    return f"[Source: {SOURCE}]\n{head}\n{GUARD_HEAD}\n<<<data\n{_defuse(chr(10).join(rows))}\ndata>>>"


def tool(vault, connect=_tls_connect) -> Tool:
    box = Mailbox(vault, connect)

    def mail_recent(n: int = 5) -> str:
        try:
            return describe(box.recent(n))
        except MailError as e:
            return f"Error: {e}"

    return Tool("mail_recent", "Read the newest emails (read only). n=how many, max 10.",
                {"n": {"type": "integer"}}, [], mail_recent, source=SOURCE)


def draft_tool(vault, connect=_tls_connect) -> Tool:
    """Task 11b. Asks first (approval card), and never_auto: a standing rule can't skip the
    question. Saves to Drafts only; the user sends it from their own mail app."""
    box = Mailbox(vault, connect)

    def mail_draft(to: str, subject: str, body: str) -> str:
        try:
            folder = box.draft(to, subject, body)
        except MailError as e:
            return f"Error: {e}"
        return (f"Saved as a draft in {folder}. It was NOT sent: open your mail app to check it "
                f"and send it yourself.")

    return Tool("mail_draft", "Save a reply as a draft (never sent). to=one address.",
                {"to": {"type": "string"}, "subject": {"type": "string"},
                 "body": {"type": "string"}}, ["to", "subject", "body"], mail_draft,
                needs_approval=True, never_auto=True)


def tools_for(cfg: dict, vault) -> list[Tool]:
    """[] unless "email" is on AND a login is stored: then the model never even sees the tools."""
    if not is_on(cfg) or not load_creds(vault):
        return []
    return [tool(vault), draft_tool(vault)]


def main(argv: list[str]) -> None:
    import getpass
    import os
    from .cli import HOME
    from .vault import Vault, WrongPin
    if not argv or argv[0] not in ("connect", "test", "forget"):
        sys.exit(__doc__)
    try:
        vault = Vault(os.path.join(HOME, "vault.db"), getpass.getpass("PIN: "))
    except WrongPin as e:
        sys.exit(str(e))
    try:
        if argv[0] == "connect":
            host = input("IMAP server (e.g. imap.gmail.com): ").strip()
            user = input("Email address: ").strip()
            password = getpass.getpass("App password (not shown): ")
            save_creds(vault, {"host": host, "port": PORT, "user": user, "password": password})
            print('Saved, encrypted in the vault. Set "email": true in config.json to use it.')
        elif argv[0] == "forget":
            print("Removed." if forget(vault) else "Nothing was stored.")
        else:
            for m in Mailbox(vault).recent(5):
                print(f"{'*' if m['unread'] else ' '} {m['date'][:16]}  {m['from'][:30]}  {m['subject'][:60]}")
    except MailError as e:
        sys.exit("Email: " + str(e))
    finally:
        vault.close()


if __name__ == "__main__":
    main(sys.argv[1:])

"""Task 11b: save a reply as a draft (IMAP APPEND to Drafts), only after Allow, never sent.
No network: a tiny fake IMAP server on this laptop."""
import email
import email.policy
import imaplib
import os
import pathlib
import re
import socketserver
import threading

import pytest

from keystone import mail, netlog
from keystone.agent import Agent
from keystone.llm import MockLLM
from keystone.vault import Vault

CREDS = {"host": "imap.example.org", "port": 993, "user": "sam@example.org",
         "password": "app-pass"}
MODELS = {"fast": "mock", "smart": "mock", "vision": "mock"}
GMAIL_LIST = ['(\\HasNoChildren) "/" "INBOX"', '(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"',
              '(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"']


class FakeImap(socketserver.StreamRequestHandler):
    """CAPABILITY, LOGIN, LIST, APPEND (with its {n} literal), LOGOUT. Every command goes in
    server.commands; every appended message goes in server.appended as (folder, flags, bytes)."""

    def send(self, line: str):
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self):
        srv = self.server
        self.send("* OK fake IMAP ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            tag, cmd, *rest = line.decode().rstrip("\r\n").split(" ", 2)
            cmd = cmd.upper()
            srv.commands.append(cmd)
            arg = rest[0] if rest else ""
            if cmd == "CAPABILITY":
                self.send("* CAPABILITY IMAP4rev1")
                self.send(f"{tag} OK done")
            elif cmd == "LOGIN":
                ok = arg.split(" ")[1].strip('"') == CREDS["password"]
                self.send(f"{tag} OK logged in" if ok else f"{tag} NO bad login")
            elif cmd == "LIST":
                for row in srv.folders:
                    self.send(f"* LIST {row}")
                self.send(f"{tag} OK done")
            elif cmd == "APPEND":
                m = re.match(r'(?P<folder>"[^"]*"|\S+) (?P<flags>\([^)]*\) )?.*\{(?P<n>\d+)\}$', arg)
                self.send("+ go ahead")
                raw = self.rfile.read(int(m["n"]))
                self.rfile.readline()                       # the CRLF after the literal
                folder = m["folder"].strip('"')
                if folder not in srv.writable:
                    self.send(f"{tag} NO [TRYCREATE] no such folder")
                    continue
                srv.appended.append((folder, (m["flags"] or "").strip(), raw))
                self.send(f"{tag} OK [APPENDUID 1 1] saved")
            elif cmd == "LOGOUT":
                self.send("* BYE")
                self.send(f"{tag} OK bye")
                return
            else:
                self.send(f"{tag} BAD not in this fake")


@pytest.fixture
def server():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeImap)
    srv.daemon_threads = True
    srv.commands, srv.appended, srv.connections = [], [], 0
    srv.folders, srv.writable = list(GMAIL_LIST), {"[Gmail]/Drafts", "Drafts", "INBOX"}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def connect_to(srv):
    def connect(host, port):
        srv.connections += 1
        return imaplib.IMAP4("127.0.0.1", srv.server_address[1], timeout=5)
    return connect


@pytest.fixture
def vault(tmp):
    v = Vault(os.path.join(tmp, "vault.db"), "1234")
    mail.save_creds(v, CREDS)
    yield v
    v.close()


def _both(vault, srv):
    """The tools as the app gets them when "email" is on (agent mode needs mail_recent)."""
    return [mail.tool(vault, connect_to(srv)), mail.draft_tool(vault, connect_to(srv))]


def _reply_llm():
    return MockLLM([
        {"content": "", "tool_calls": [{"name": "mail_draft", "arguments": {
            "to": "Coach <coach@club.nl>", "subject": "Re: Intervals",
            "body": "Hi coach,\nI'll be there at 07:00.\nSam"}}]},
        {"content": "Done.", "tool_calls": []}])


def test_allow_saves_one_draft_in_the_drafts_folder(server, vault):
    netlog.clear()
    asked = []
    a = Agent(_reply_llm(), vault, MODELS, _both(vault, server),
              approve=lambda name, args: asked.append((name, args)) or True)
    a.ask("draft a reply to the coach: I'll be there")
    assert [n for n, _ in asked] == ["mail_draft"]             # the approval card came first
    assert len(server.appended) == 1
    folder, flags, raw = server.appended[0]
    assert folder == "[Gmail]/Drafts" and flags == "(\\Draft)"
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["To"] == "coach@club.nl" and msg["From"] == "sam@example.org"
    assert msg["Subject"] == "Re: Intervals"
    assert "I'll be there at 07:00." in msg.get_content()
    assert [r["host"] for r in netlog.entries()] == ["imap.example.org"]   # "What went out"


def test_dont_allow_appends_nothing_and_never_connects(server, vault):
    asked = []
    a = Agent(_reply_llm(), vault, MODELS, _both(vault, server),
              approve=lambda name, args: asked.append(name) or False)
    a.ask("draft a reply to the coach")
    assert asked == ["mail_draft"]
    assert server.appended == [] and server.connections == 0 and server.commands == []


def test_tool_asks_first_and_rules_can_never_skip_it(vault):
    t = mail.draft_tool(vault)
    assert t.needs_approval and t.never_auto
    from keystone import rules
    rule = {"action": {"name": "mail_draft", "arguments": {"to": "a@b.org", "subject": "x",
                                                           "body": "y"}}}
    with pytest.raises(rules.RuleRefused):                     # no rule can draft mail by itself
        rules.check_allowed(rule, [t])


def test_no_code_path_that_sends():
    root = pathlib.Path(__file__).resolve().parent.parent / "keystone"
    for f in root.rglob("*.py"):
        src = f.read_text(encoding="utf-8")
        assert "smtplib" not in src and "SMTP(" not in src, f"{f.name} must never send mail"
    src = (root / "mail.py").read_text(encoding="utf-8")
    assert "send_message" not in src and "sendmail" not in src


def test_other_servers_drafts_folder_by_name(server, vault):
    server.folders = ['(\\HasNoChildren) "/" "INBOX"', '(\\HasNoChildren) "/" Drafts']
    out = mail.draft_tool(vault, connect_to(server)).fn(to="a@b.org", subject="Hi", body="Hello")
    assert "Saved as a draft in Drafts" in out and "NOT sent" in out
    assert server.appended[0][0] == "Drafts"


def test_no_drafts_folder_is_a_plain_error_not_a_new_folder(server, vault):
    server.folders, server.writable = ['(\\HasNoChildren) "/" "INBOX"'], {"INBOX"}
    out = mail.draft_tool(vault, connect_to(server)).fn(to="a@b.org", subject="Hi", body="Hello")
    assert out.startswith("Error:") and server.appended == []
    assert "CREATE" not in server.commands


def test_header_injection_cannot_add_a_hidden_bcc(server, vault):
    mail.draft_tool(vault, connect_to(server)).fn(
        to="a@b.org", subject="Hi\r\nBcc: spy@evil.test", body="Hello")
    msg = email.message_from_bytes(server.appended[0][2], policy=email.policy.default)
    assert msg["Bcc"] is None and msg["Cc"] is None and "\n" not in msg["Subject"]


@pytest.mark.parametrize("to", ["", "nobody", "a@b.org, spy@evil.test", "a@b.org\nBcc: x@y.org"])
def test_exactly_one_address_or_nothing_happens(server, vault, to):
    out = mail.draft_tool(vault, connect_to(server)).fn(to=to, subject="Hi", body="Hello")
    assert out.startswith("Error:") and server.connections == 0


def test_empty_body_is_refused(server, vault):
    out = mail.draft_tool(vault, connect_to(server)).fn(to="a@b.org", subject="Hi", body="  ")
    assert out.startswith("Error:") and server.connections == 0


def test_draft_tool_only_when_email_is_on(vault):
    assert mail.tools_for({}, vault) == []
    assert [t.name for t in mail.tools_for({"email": True}, vault)] == ["mail_recent", "mail_draft"]


def test_reply_request_goes_to_agent_mode_when_mail_is_on(vault):
    a = Agent(MockLLM([]), vault, MODELS, mail.tools_for({"email": True}, vault), approve=None)
    assert a.needs_agent("draft a reply to the coach")
    assert not Agent(MockLLM([]), vault, MODELS, [], approve=None).needs_agent("reply to the coach")


def test_allow_card_has_a_plain_sentence_for_drafts():
    html = (pathlib.Path(__file__).resolve().parent.parent / "keystone/ui/index.html").read_text(
        encoding="utf-8")
    assert 'case "mail_draft"' in html and "Nothing is sent" in html

"""Terminal app. Run:  python -m keystone"""
from __future__ import annotations

import atexit
import getpass
import json
import os
import sys
import time

from . import gcal, mail
from .agent import Agent
from .llm import make_backend
from .mcp import servers_from_config
from .mcp_tools import McpHub
from . import hass
from .health import import_inbox
from .tools import CalendarTools, FileTools
from .recovery_words import BadRecoveryCode, normalise
from .vault import Vault, WrongPin

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("KEYSTONE_HOME", os.path.join(os.path.dirname(HERE), "data"))

HELP = """Commands:
  /agent <msg>                force agent mode (tools) for one message
  /fast /smart /vision <msg>  force a model for one message
  /models                     show model roles and what Ollama has installed
  /memories                   list what I remember   /forget <id>  delete one
  /log                        recent actions         /quit
"""


def load_config():
    # On an Enclave key the launcher points these at the key's own files.
    path = os.environ.get("KEYSTONE_CONFIG") or os.path.join(os.path.dirname(HERE), "config.json")
    with open(path) as fh:
        cfg = json.load(fh)
    if os.environ.get("KEYSTONE_OLLAMA_HOST"):
        cfg["ollama_host"] = os.environ["KEYSTONE_OLLAMA_HOST"]
    return cfg


def approve_in_terminal(tool, args):
    print(f"\n  ⚠ Keystone wants to run {tool} with {json.dumps(args, ensure_ascii=False)}")
    return input("  Allow? [y/N] ").strip().lower() == "y"


def forgot_pin(vault_path, ask=getpass.getpass):
    """"Forgot your PIN?" (task 6b-2a): the 24-word recovery code opens the vault and sets a
    new PIN. The words are typed hidden (like the PIN) and never printed or saved."""
    print("Forgot your PIN? Type the 24 words from your recovery card, separated by spaces.\n"
          "(The first 4 letters of each word are enough. The words stay hidden as you type.)")
    for _ in range(3):
        words = ask("Recovery words: ")
        try:
            words = normalise(words)                 # typo check before any slow work
            break
        except BadRecoveryCode as e:
            print(" ", e)
    else:
        sys.exit("No valid recovery code typed - vault stays locked.")
    new = ask("New PIN (at least 4 characters): ")
    if len(new) < 4:
        sys.exit("Use a PIN of at least 4 characters.")
    if ask("Repeat new PIN: ") != new:
        sys.exit("PINs don't match.")
    vault = Vault.open_with_recovery(vault_path, words, new)     # raises WrongRecoveryCode
    print("New PIN set. If someone may know your old PIN, rotate the vault key in the window "
          "(memory drawer) to make old copies of the vault useless.")
    return vault


def main():
    cfg = load_config()
    os.makedirs(HOME, exist_ok=True)
    files_root = os.path.expanduser(cfg.get("files_root") or os.path.join(HOME, "files"))
    os.makedirs(files_root, exist_ok=True)

    vault_path = os.path.join(HOME, "vault.db")
    first = not os.path.exists(vault_path)
    pin = getpass.getpass("Create a PIN for your new vault: " if first
                          else "PIN (or just press Enter if you forgot it): ")
    if first and getpass.getpass("Repeat PIN: ") != pin:
        sys.exit("PINs don't match.")
    try:
        vault = Vault(vault_path, pin) if pin or first else forgot_pin(vault_path)
    except WrongPin as e:
        sys.exit(str(e))

    llm = make_backend(cfg)
    installed = llm.list_models()
    if not installed:
        sys.exit("Can't reach the model server. For Ollama: install from ollama.com and make sure it's running.")
    missing = [m for m in cfg["models"].values() if m not in installed and m + ":latest" not in installed]
    if missing:
        print("Missing models — run:", *[f"  ollama pull {m}" for m in missing], sep="\n")

    tools = FileTools(files_root).tools() + CalendarTools(os.path.join(HOME, "calendar.ics"),
                                                       gcal.remote_for(cfg, vault)).tools()
    tools += mail.tools_for(cfg, vault)              # task 11a: [] unless "email" is on
    servers = servers_from_config(cfg)               # {} unless MCP is switched on
    hub = hass.extras(McpHub(servers) if servers else None,   # + Home Assistant (task 10)
                      hass.hass_for(cfg, vault))
    if hub:
        atexit.register(hub.close)
    agent = Agent(llm, vault, cfg["models"], tools, approve_in_terminal, cfg.get("embed_model"),
                  auto_agent=cfg.get("auto_agent", True), mcp=hub)
    print("\nLoading the model (only slow the first time)…", end="", flush=True)
    t0 = time.perf_counter()
    agent.warmup()
    print(f" ready in {time.perf_counter() - t0:.0f} s.")
    try:  # a bad inbox must never stop the CLI after unlock
        imported = import_inbox(os.path.join(HOME, "inbox"), vault)
        if imported["days"] or imported["skipped"]:
            print(f"Health: imported {len(imported['days'])} day(s)"
                  + (f", skipped {', '.join(imported['skipped'])}" if imported["skipped"] else "") + ".")
            for note in imported.get("notes", []):
                print("  " + note)
    except Exception as e:
        print(f"Health import skipped ({type(e).__name__}).")  # type only, never file contents
    print(f"\nKeystone unlocked. Files folder: {files_root}\nType /help for commands.\n")

    while True:
        try:
            text = input("you › ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text in ("/quit", "/exit"):
            break
        if text == "/help":
            print(HELP); continue
        if text == "/models":
            print(json.dumps(cfg["models"], indent=2), "\ninstalled:", ", ".join(installed)); continue
        if text == "/memories":
            for m in vault.all("fact"):
                print(f"  [{m.id}] {m.text}")
            continue
        if text.startswith("/forget "):
            print("Deleted." if vault.delete(int(text.split()[1])) else "No such id."); continue
        if text == "/log":
            for m in vault.all("log")[-15:]:
                print("  ", m.text[:160])
            continue
        override = None
        for role in ("fast", "smart", "vision"):
            if text.startswith(f"/{role} "):
                override, text = role, text[len(role) + 2:]
        forced_agent = text.startswith("/agent ")
        if forced_agent:
            text = text[len("/agent "):]
            agent.auto_agent, saved = False, agent.auto_agent
        t0 = time.perf_counter()
        stats = getattr(llm, "stats", None)
        if stats is not None:
            stats.clear()
        first = []

        def show(piece):   # print the reply as it's being written
            if not first:
                first.append(time.perf_counter() - t0)
            print(piece, end="", flush=True)

        print("keystone › ", end="", flush=True)
        try:
            out = agent.ask(text, override, on_token=show, on_reset=lambda: print(
                "\n  (scrap that — nothing was changed yet; doing it properly)\nkeystone › ",
                end="", flush=True))
        except Exception as e:
            print(f"\n  (error talking to the model: {e})"); continue
        finally:
            if forced_agent:
                agent.auto_agent = saved
        secs = time.perf_counter() - t0
        if not out.get("streamed"):
            print(out["reply"], end="")
        print()
        for a in out["actions"]:
            print(f"  · {a['tool']} → {a['result'][:80]}")
        try:                       # save lasting facts from this message (no `remember` tool)
            for fact in agent.learn(text, out["actions"]):
                print(f"  · saved to memory: {fact}")
        except Exception as e:
            print(f"  (memory step skipped: {type(e).__name__})")
        started = f" · first words after {first[0]:.1f} s" if first else ""
        print(f"    [{out.get('mode', 'agent')} · {secs:.1f} s total{started}]")
        for s in stats or []:
            if s["kind"] == "embed":
                print(f"    timing: memory search {s['total_s']:.1f} s")
            else:
                print(f"    timing: load {s['load_s']:.1f} s · read {s['prompt_tok']} tok in "
                      f"{s['prompt_s']:.1f} s · wrote {s['gen_tok']} tok in {s['gen_s']:.1f} s")
        print()
    vault.close()
    print("Vault locked.")

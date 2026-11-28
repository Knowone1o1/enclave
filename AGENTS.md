# AGENTS.md — rules for every agent working on Enclave

Enclave is a private personal AI that lives on a USB-C key: local models via Ollama, an
encrypted memory vault, and an agent that asks before it acts. The Python package is
`keystone` (old name, keep it). The owner is the owner, a student and beginner developer;
write code and PR descriptions he can follow.

## Privacy (public repo)
- This repository is **public**. Never write the owner's name, email, location, devices, health numbers or any other personal detail into code, tests, docs, commit messages, PR titles, PR bodies or comments. Call him "the owner"; use made-up people (e.g. "Sam") and made-up numbers in tests and demo data. Real exports and personal data never go into the repo.

## The product promise (never break these)
1. **Only the key can read your data.** The vault (`keystone/vault.py`, SQLite + Fernet,
   key derived from the PIN) is the only place personal data is stored. Never write
   personal data, prompts, or model output to plaintext files, logs, temp files or the host PC.
2. **Nothing runs in the cloud by default.** Models run locally through Ollama. No new
   network calls to third parties unless the backlog task says so, and then only behind
   an explicit config flag that is off by default.
3. **The agent asks before it acts.** Every tool that changes something (writes a file,
   edits the calendar, controls a device, sends anything) must go through the approval
   gate (`App._approve` in `web.py`, `confirm` in `cli.py`). Read-only tools may skip it.
4. **Never automatic, whatever the rules say:** payments, sending messages, deleting data,
   locks, alarms.
5. **Unplug = gone.** The key leaves no trace on the host PC (see `key/start.ps1`).

## Tech constraints
- Python 3.12, standard library first. The only runtime dependency is `cryptography`.
  Adding a dependency needs a one-line justification in the PR and must have wheels for
  Windows ARM64, Windows x64 and macOS arm64.
- Target hardware is weak: a Snapdragon laptop running `qwen3:4b-instruct-2507` on CPU
  (~5–6 s per reply). Keep prompts short and the system prompt + tool list byte-identical
  between calls (prefix caching depends on it). Do heavy lifting (parsing, maths,
  summarising numbers) in plain Python, not in the model.
- The UI is one file, `keystone/ui/index.html`: vanilla JS, Apple-style light theme
  (accent `#0066CC`), strict CSP, no external fonts or scripts.

## How to work
- One backlog task per branch and per pull request. Branch name: `agent/<short-task-name>`.
- Read `BACKLOG.md`, take the top item marked `[ready]`, and mark it `[done]` in `BACKLOG.md`
  inside your own PR (it becomes true when the PR is merged). Planner and Scribe change docs
  through their own small PRs too; nobody pushes to `main` directly.
- Write tests first or alongside. Use `MockLLM` from `keystone/llm.py`; never require a
  real model or network in tests. `python -m pytest -q` must pass before you open a PR.
- Keep PRs small (aim for under ~400 changed lines). Split bigger tasks and add the
  remainder back to the backlog.
- PR description: what changed, why, how to try it on the laptop (exact commands), and
  anything the owner must test by hand on real hardware.
- Never merge your own PR (the Reviewer merges), never push to `main`, never force-push, never touch
  `.github/workflows` unless the task is about CI.
- Agents run every hour. Before starting, list open PRs: never pick a task that already has
  an open PR, and if 3 or more agent PRs are waiting for review, help clear them (fix review
  comments) instead of starting a new task.

## Merging (hourly pace) — speed first (The owner, 2026-11-23)
- The Reviewer merges **every** PR whose tests pass and whose review found no problems,
  security-critical ones included. The owner tests afterwards; he doesn't approve PRs first.
- Security-critical code = `keystone/vault.py`, the PIN/unlock, token, Host-check and CSP
  code in `keystone/web.py`, the approval gate (`_approve`, `confirm`), `key/*.ps1`,
  `make_key.ps1`, and anything that adds a network call or a dependency. Such PRs still get
  the label `needs-owner` (it now means "The owner should test this by hand"), and the
  Reviewer reads every changed line of them against the product promise above. If a PR
  breaks a promise (plaintext personal data, a new third-party call that isn't behind an
  off-by-default flag, a change without the approval gate, weaker encryption), request
  changes instead of merging.
- After merging, the Reviewer adds what the owner should test by hand (exact steps) to the
  "To test" list at the top of `docs/PROGRESS.md` through the next Scribe run, and writes it
  in the PR's merge comment.
- Merge with "squash", then delete the branch.
- If a task is unclear or needs a product decision, don't guess: add a `Questions for
  the owner` entry to `docs/PROGRESS.md` and pick the next task.

## Report to the dashboard (every run, last step)
The owner follows the team on the artifact "Enclave — Agent Team Update"
(slug `fe0e5b9c-4956-49cf-afcd-6669f714d431`). At the end of every run, write to its
database with the `db_write` artifact tool (read a document first with `db_get`/`db_list`
to get its version; existing documents need `ifVersion`):
- `data/status/runs/<YYYYMMDDTHHMMZ>-<agent>` — `{at (ISO UTC), agent, summary (one plain
  sentence), outcome}`; outcome is one of `ok`, `pr-opened`, `merged`, `blocked`,
  `failed`, `nothing-to-do`. Every run writes one, even when there was nothing to do.
- `data/status/prs/pr-<number>` — `{number, title, url, state, tests, updated}`; state is
  `open`, `changes-requested`, `needs-owner`, `merged` or `closed`; tests `pass`/`fail`/`running`.
  Builder writes it when opening a PR, Reviewer updates it.
- `data/status/backlog/task-<NN>` — `{n, task, status, pr}`; status `ready`, `in-progress`,
  `blocked`, `done` or `later`. Keep it in line with `BACKLOG.md`.
- `data/status/questions/<short-id>` — `{asked, question, agent, status}`; status `open` or
  `answered`. Add one whenever you add a question to `docs/PROGRESS.md`.
The Scribe deletes run rows older than 7 days. If the dashboard write fails, still finish
the run; never put secrets, tokens or personal data in these rows.

## Files
- `BACKLOG.md` — ordered task list (Planner owns the order).
- `docs/ROADMAP.md` — feature map and the reasoning behind it.
- `docs/PROGRESS.md` — dated log of what was done, plus open questions (Scribe keeps it tidy).
- `docs/RESEARCH.md` — competitor and model notes (Researcher).

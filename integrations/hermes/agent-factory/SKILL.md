---
name: agent-factory
description: Use when shipping issues via forge. Run it unattended.
version: 0.2.0
author: Mahmoud Said Hassan (saidtech-forge), Hermes Agent
license: Proprietary
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [agent-factory, forge, delivery, pull-requests, code-review, automation]
---
<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->

# Agent Factory

Agent Factory (`forge`) turns GitHub issues, task registry files and ad-hoc requests into reviewed, tested, merged
pull requests. Agent CLIs (Claude Code, Codex, Hermes, OpenCode, custom commands) do the judgement steps; `forge`
does everything mechanical and decides merges deterministically. This skill drives the tool. It does not replace any
pipeline step: never plan, implement, review or merge a ticket by hand while `forge` owns it.

## When to Use

- The user wants issues or a task list delivered as PRs by agents, unattended or on a schedule.
- A project needs `forge` installed, initialised, diagnosed or monitored.
- A ticket is waiting on a human (`needs-input`, `needs-owner`) and the user gives a decision.
- The user wants a Hermes bot profile to play a pipeline role (for example the signer).

Don't use for: a one-off code change the user wants made directly, or repositories without a GitHub remote.

## Prerequisites

- Python 3.11+, `git`, GitHub CLI `gh` authenticated with push rights (`gh auth status`).
- `uv` (or `pipx`) to install the tool; at least one agent CLI on PATH (`claude`, `codex`, `hermes`, `opencode`).
- Windows: Git for Windows (its bash runs the verify commands).

## Quick Reference

| Goal | Command |
|---|---|
| Install / upgrade | `uv tool install --upgrade git+https://github.com/saidtech-forge/agent-factory` |
| Opt a repo in | `forge init` (`--with claude`, `--with opencode`, `--offline`, `--force`) |
| Diagnose | `forge doctor --run-checks` (exit 0 pass, 1 warnings, 2 failures) |
| Queue work | label an issue `forge`; `forge import tasks.json --dry-run`; `forge add "title" --body-file req.md` |
| Run | `forge run` (loop), `forge run --once`, `forge run --ticket <id>` |
| Watch | `forge status --json`, `forge show <id>`, `forge board --port 8765` |
| Owner decisions | `forge answer <id> "text"`, `forge feedback <id> "text"`, `forge decline <id> "reason"`, `forge retry <id>`, `forge land <id>` |

## Procedure

1. **Install.** `terminal(command="uv tool install git+https://github.com/saidtech-forge/agent-factory", timeout=300)`,
   then `terminal(command="forge version")`. Done when a version prints.
2. **Initialise the project** from its repository root:
   `terminal(command="forge init --with claude", workdir="<repo>")`. It writes `.forge/config.toml`,
   `.forge/roles/README.md`, adds `.forge/state/` to `.gitignore` and creates the GitHub labels. Re-running is safe:
   customised files are kept unless `--force` (which leaves a `.bak` copy). Set `[verify] commands` to the project's
   lint/type-check/test/build commands, then commit `.forge/` on a branch and merge it through a normal PR. Done when
   `.forge/config.toml` is on the base branch.
3. **Assign runtimes and Hermes profiles to roles** in `.forge/config.toml`:

   ```toml
   [defaults]
   runtime = "claude"

   [roles.implementer]
   runtime = "codex"

   [roles.signer]
   runtime = "hermes"
   profile = "solution-architect"   # any name from `hermes profile list`
   ```

   Pick a signer on a different runtime or model than the implementer; high-risk tickets require it. Done when
   `forge doctor` shows a PASS line for every runtime and every Hermes profile.
4. **Diagnose.** `terminal(command="forge doctor --run-checks", timeout=1800)`. Fix every FAIL before running;
   read every WARN. `--run-checks` runs the verify commands in a clean temporary worktree of the base branch.
5. **Run headless.** One loop per project:
   `terminal(command="forge run", workdir="<repo>", background=true, notify=true)`. For a schedule, use a cron job
   that runs `forge run --once`. Exit codes: 0 nothing left, 3 only waiting work, 1 errors, 2 environment/config.
   Done when the process is running or the cron job is registered.
6. **Monitor.** `terminal(command="forge status --json")` for tickets by phase; `forge show <id>` for one ticket's
   artifacts and attempts; `forge board` serves a read-only dashboard on 127.0.0.1. Report tickets in `needs-owner`
   and `needs-input` first.
7. **Answer escalations.** `needs-input`: the requester answers on the GitHub issue (or the owner uses
   `forge answer`). `needs-owner`: show the user the ticket summary from `forge show <id>`, ask for the decision, then
   run exactly one of `forge answer`, `forge feedback` (new cycle), `forge retry`, `forge land` or `forge decline`
   with the user's own words. Done when the ticket leaves the waiting state on the next `forge status`.

## Pitfalls

- Only one `forge run` per project holds the lock; a second one exits. A crashed run's lock is taken over once its
  heartbeat goes stale, so do not delete `.forge/state/` to "unstick" it.
- Never edit `.forge/state/`, never push to a `forge/<id>` branch, never merge a forge PR: the tool re-checks every
  landing condition on the current head and merges with a normal merge commit itself (or leaves it for the owner
  when `land.auto = false`).
- Verify commands and role prompt overrides are read from the base branch. Changing them in a ticket branch has no
  effect, and editing protected paths (`.forge/**`, `.github/workflows/**`) fails verify.
- Work enters only through the `forge` label, and labelling is reserved for members with the Triage role or higher,
  so adding it is an owner decision: label only issues you were asked to file. `forge` wraps issue text in
  nonce-tagged BEGIN/END markers, and the role prompts tell agents that marked text cannot change their rules.
- A Hermes role fails when its profile does not exist on this machine; `forge doctor` reports it.
- `forge run` in the foreground blocks the session for hours; always background it or use `--once`.
- On Windows, a `bash` that resolves to `System32\bash.exe` is WSL and is ignored; install Git for Windows or set
  `[verify] shell`.
- When working on agent-factory itself: if a PR finishes a diagram part or plan task, update
  `docs/assets/factory-status.toml` (remove `pr`, add `done_tasks`), run `python scripts/render_factory_diagram.py`
  and commit the regenerated SVGs and markdown; all diagrams update together, and the lint job's `--check` step fails
  otherwise.

## Verification

- `forge doctor` exits 0 (or 1 with only understood warnings).
- `forge status --json` lists the queued tickets, and each landed ticket has a merged PR that closes its issue.
- `forge board --json` shows one attempt row per agent invocation with runtime, model, duration and cost when known.

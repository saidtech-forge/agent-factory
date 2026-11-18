<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Agent Factory

[![test](https://github.com/saidtech-forge/agent-factory/actions/workflows/test.yml/badge.svg)](https://github.com/saidtech-forge/agent-factory/actions/workflows/test.yml)
[![lint](https://github.com/saidtech-forge/agent-factory/actions/workflows/lint.yml/badge.svg)](https://github.com/saidtech-forge/agent-factory/actions/workflows/lint.yml)
[![security](https://github.com/saidtech-forge/agent-factory/actions/workflows/security.yml/badge.svg)](https://github.com/saidtech-forge/agent-factory/actions/workflows/security.yml)

`forge` turns a queue of work items (GitHub issues, a task registry, or ad-hoc requests) into reviewed, tested,
merged pull requests. AI coding agents do the judgement work: triage, planning, implementation, review and sign-off.
Plain code does everything that can be checked mechanically: running your checks, syncing branches, reading CI and
review state, and deciding whether a PR may merge.

Any agent CLI can take any step (Claude Code, Codex CLI, Hermes, OpenCode, or your own command), and steps can mix
runtimes and models: for example Codex implements, Claude reviews and a Hermes profile signs off.

> Status: under construction (v0.x). The specification is [docs/SPEC.md](docs/SPEC.md).

[![Agent Factory overview: work sources, deterministic orchestrator, seven-step ticket lifecycle, any agent CLI per role, deterministic landing gate, state and evidence](docs/assets/agent-factory-overview.png)](docs/assets/agent-factory-overview.png)

<sub>Source: [docs/assets/agent-factory-overview.html](docs/assets/agent-factory-overview.html). Re-export the PNG after editing it.</sub>

## Why

- **Never merge unproven work.** Merging is a deterministic decision on the current PR head: checks green, branch in
  sync by normal merge, verify green after sync, no open review threads, optional review bot clean.
- **Survives crashes and stalls.** State lives in SQLite with a strict transition table; every step can be resumed;
  stalled agents are killed and retried; one runner per project.
- **Runs anywhere.** Windows, macOS and Linux; interactively, from cron, from Hermes, or from CI.
- **Leaves a paper trail.** Every decision writes a readable artifact and an audit event.

## Quick start

```bash
uv tool install git+https://github.com/saidtech-forge/agent-factory   # private repo: run `gh auth setup-git` first
cd your-project && forge init                                         # .forge/ config, labels, .gitignore
forge doctor                                                          # git, gh, agent CLIs, config
forge add "Add a --json flag to export" --body-file request.md        # or label a GitHub issue `forge`
forge run                                                             # drive tickets until done or waiting
forge board                                                           # local read-only dashboard
```

Full walkthrough, `pipx` install and per-stack verify examples: [docs/QUICKSTART.md](docs/QUICKSTART.md).

## Ticket lifecycle

```mermaid
flowchart LR
    T[triage] -->|ACCEPT| P[plan] --> I[implement] -->|READY| V[verify]
    V -->|green| R[review panel] -->|all PASS| S[signoff] -->|APPROVE| L[land] -->|merged| D((landed))
    V -->|red| I
    R -->|CHANGES| I
    L -->|checks failing| I
    L -->|pending| W{{WAIT}} --> L
    T -->|ASK| NI[/needs-input/] --> T
    T -->|DECLINE| X((declined))
    S -->|ESCALATE| NO[/needs-owner/]
    I -->|BLOCKED or max cycles| NO
    NO -->|feedback| I
    NO -->|decline| X
```

Details, data model and safety properties: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Runtime matrix

| Runtime | CLI | Typical use | Adapter facts |
|---------|-----|-------------|---------------|
| `claude` | Claude Code | any role | pending verification |
| `codex` | Codex CLI | any role | pending verification |
| `hermes` | Hermes Agent (role `profile` selects a bot profile) | any role | pending verification |
| `opencode` | OpenCode (`npm install -g opencode-ai`) | any role | pending verification |
| `command` | your own argv template with `{prompt_file}`, `{cwd}`, `{model}`, `{output_file}` | custom tools | pending verification |

Only the implementer may modify files, and only in its own worktree. Every other role is read-only, enforced by the
runtime's own sandbox where it has one and by a before/after git snapshot check in all cases. Verified flags per CLI
are kept in [docs/RUNTIMES.md](docs/RUNTIMES.md).

## Documentation

| Document | For |
|----------|-----|
| [QUICKSTART](docs/QUICKSTART.md) | Install, initialise, first run, verify examples |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Modules, data model, lifecycle, safety properties |
| [RUNBOOK](docs/RUNBOOK.md) | Symptom → diagnosis → fix for day-to-day operation |
| [RUNTIMES](docs/RUNTIMES.md) | Per-CLI adapter facts |
| [CHARTER](docs/CHARTER.md) | Team operating rules for humans and bots |
| [PROVENANCE](docs/PROVENANCE.md) | Clean-room statement and similarity audit |
| [SPEC](docs/SPEC.md) | The binding product specification |

## Development

```bash
uv run pytest -q --cov=agent_factory
uv run ruff check .
```

CI runs tests on Ubuntu, Windows and macOS with Python 3.11 and 3.12, plus lint, security scans, PR quality checks
and release builds (`.github/workflows/`).

## License

Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. Proprietary software; no license is granted to use,
copy, modify or distribute it without prior written permission. See [LICENSE](LICENSE).

<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Agent Factory

[![test](https://github.com/saidtech-forge/agent-factory/actions/workflows/test.yml/badge.svg)](https://github.com/saidtech-forge/agent-factory/actions/workflows/test.yml)
[![lint](https://github.com/saidtech-forge/agent-factory/actions/workflows/lint.yml/badge.svg)](https://github.com/saidtech-forge/agent-factory/actions/workflows/lint.yml)
[![security](https://github.com/saidtech-forge/agent-factory/actions/workflows/security.yml/badge.svg)](https://github.com/saidtech-forge/agent-factory/actions/workflows/security.yml)

[![Agent Factory A to Z: setup, intake, JEV rule-based decisions, team assembly, ticket lifecycle with Council, safety rules, landing gate, state and evidence, orchestrator, Mahmoud OS connector and quality, each with a live status badge](docs/assets/agent-factory-a-to-z.svg)](docs/assets/agent-factory-a-to-z.svg)

<sub>Badges (available / in PR #N / designed, plus plan progress) are computed from
[docs/assets/factory-status.toml](docs/assets/factory-status.toml) and the files on `main` by
`scripts/render_factory_diagram.py`; CI fails when a diagram is out of date. All diagrams: [Diagrams](#diagrams).</sub>

`forge` turns a queue of work items (GitHub issues, a task registry, or ad-hoc requests) into reviewed, tested,
merged pull requests. AI coding agents do the judgement work: triage, planning, implementation, review and sign-off.
Plain code does everything that can be checked mechanically: running your checks, syncing branches, reading CI and
review state, and deciding whether a PR may merge.

Any agent CLI can take any step (Claude Code, Codex CLI, Hermes, OpenCode, or your own command), and steps can mix
runtimes and models: for example Codex implements, Claude reviews and a Hermes profile signs off.

> Status: under construction (v0.x). The specification is [docs/SPEC.md](docs/SPEC.md).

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

<!-- factory-diagram:readme-lifecycle:start -->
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
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class D,I,L,NI,NO,P,R,S,T,V,W,X available
    %% factory-status:end
```

<sub>Live status from [factory-status.toml](docs/assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:readme-lifecycle:end -->

Details, data model and safety properties: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Diagrams

Every diagram is generated or status-annotated from one file,
[docs/assets/factory-status.toml](docs/assets/factory-status.toml), so they all change together when a part ships.

| Diagram | What it shows |
|---------|---------------|
| [A to Z](docs/assets/agent-factory-a-to-z.svg) | The whole factory, sections A-K, with live status and plan progress (top of this page) |
| [Architecture overview](docs/assets/agent-factory-overview.svg) | Work sources, orchestrator, seven-step lifecycle, runtimes, landing gate, state and evidence |
| [Ticket lifecycle](#ticket-lifecycle) | The seven steps and every loop back, coloured by what is built |
| [Module dependencies](docs/ARCHITECTURE.md#31-dependency-picture) | Which module calls which, coloured by status |
| [Lifecycle state machine](docs/ARCHITECTURE.md#5-ticket-lifecycle) | The legal phase transitions enforced by `agent_factory.state` |
| [One step, end to end](docs/ARCHITECTURE.md#6-one-step-end-to-end) | Orchestrator, agent, runtime adapter and gitops for one role attempt |
| [Council personas](docs/assets/council-personas.svg) | How the Council roster is chosen by topic, the seats, the tally and where it sits |
| [Extended lifecycle](docs/design/council-skills-groups-jev.md#4-lifecycle-integration-and-transitions) | The lifecycle with JEV routing, agent groups, skills and the Council |
| [Component layout](docs/design/council-skills-groups-jev.md#10-component-layout) | Core, `ext/*` extensions and the optional Mahmoud OS connector |

## Runtime matrix

| Runtime | CLI | Typical use | Adapter facts |
|---------|-----|-------------|---------------|
| `claude` | Claude Code | any role | pending verification |
| `codex` | Codex CLI | any role | pending verification |
| `hermes` | Hermes Agent (role `profile` selects a bot profile) | any role | pending verification |
| `opencode` | OpenCode (`npm install -g opencode-ai`) | any role | pending verification |
| `command` | your own argv template with `{prompt_file}`, `{cwd}`, `{model}`, `{output_file}` | custom tools | pending verification |

Only the implementer may modify files, and only in its own worktree. Every other role is read-only, enforced by the
runtime's own sandbox where it has one and by a before/after git snapshot check in all cases. Every agent and verify
process starts from an empty environment and receives only the variables `.forge/env.toml` on the base branch lists
for it; Claude Code roles also get only their listed tools. Verified flags per CLI are kept in
[docs/RUNTIMES.md](docs/RUNTIMES.md).

Upgrading: agents and verify commands no longer see `JAVA_HOME`, `ANDROID_HOME`, `VIRTUAL_ENV`, `NODE_OPTIONS`,
proxies or CA bundles unless `.forge/env.toml` lists them (`NODE_OPTIONS` and `PYTHONPATH` for verify only), and
`[runtimes.<name>] env` is no longer accepted. `forge doctor` shows what is held back under `env not passed`. A change
to the repository's or the global git config, hooks or base refs while `forge run` runs pauses the run; `forge doctor`
names it.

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

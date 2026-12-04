<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Architecture

This document explains how Agent Factory (`forge`) is put together. The binding source is
[SPEC.md](SPEC.md); where this page and the spec disagree, the spec wins, and the code (`agent_factory.state`
transition table, `agent_factory.config`) is authoritative for exact names.

The canonical picture of the whole system is the generated A-to-Z diagram,
[assets/agent-factory-a-to-z.svg](assets/agent-factory-a-to-z.svg); its status badges, and the status colours of the
diagrams below, are computed from [assets/factory-status.toml](assets/factory-status.toml) by
`scripts/render_factory_diagram.py`. The older `assets/agent-factory-overview.{html,png}` are kept for history only;
the live overview is [assets/agent-factory-overview.svg](assets/agent-factory-overview.svg).

## 1. Design in one paragraph

`forge` is a deterministic state machine wrapped around non-deterministic workers. Every ticket moves through a
fixed set of phases stored in SQLite. Judgement steps (triage, planning, coding, reviewing, sign-off) are delegated to
an agent CLI chosen per role; everything that can be checked mechanically (did the checks pass, is the branch in sync,
is the PR head the one we reviewed, are threads resolved) is decided by Python code. An agent can never move a ticket
forward by itself: it returns an artifact with a verdict line, the tool validates the verdict, and only then does
`agent_factory.state` apply a legal transition.

## 2. Where things live

| Location | Committed? | Purpose |
|----------|-----------|---------|
| `agent_factory` package (installed with `uv tool` / `pipx`) | n/a | The `forge` CLI, built-in role prompts, runtime adapters. Standard library only at runtime. |
| `<project>/.forge/config.toml` | yes | Project settings: verify commands, protected paths, roles, runtimes, sources, landing policy. |
| `<project>/.forge/roles/<role>.md` | yes (optional) | Per-project prompt overrides for a role. |
| `<project>/.forge/state/forge.db` | no (git-ignored) | SQLite database in WAL mode: tickets, events, attempts, locks. |
| `<project>/.forge/state/tickets/<id>/` | no | Artifacts written by the tool for each ticket. |
| `<project>/.forge/state/worktrees/<id>/` | no | One git worktree per ticket on branch `forge/<id>`. |
| `<project>/.forge/state/r/<id>-<hex>/` | no | Throwaway detached checkout of the ticket's HEAD for one read-only step; removed after it, leftovers swept at the next `forge run`. |

The tool is installed once per machine and never vendored into projects, so upgrading the tool does not touch a
project's customisations; `forge upgrade-project` migrates `.forge/config.toml` between config versions.

## 3. Modules

Ownership tags match SPEC Appendix A. Each module has one job; the arrows in §3.1 are the only allowed dependencies
on state.

| Module | Owner | Responsibility |
|--------|-------|----------------|
| `config` | core | Load and validate `.forge/config.toml` into a frozen `Config`; raise `ConfigError(path, message)` on bad input. |
| `state` | core | Every SQLite write goes through this module. Holds the transition table, applies `move()` inside a transaction, appends audit events, records attempts, owns the single-run lock and heartbeat. |
| `gitops` | core | Worktree create/remove, `snapshot()` (HEAD + porcelain hash), normal-merge sync with the base branch, non-force push, protected-path diff. |
| `github` | core | Every GitHub interaction through the `gh` binary (overridable with `FORGE_GH`): issues, labels, draft PRs, checks, review threads, optional review bot, merge with `--match-head-commit`. |
| `verify` | core | Runs the base branch's `[verify] commands` in the ticket worktree, enforces protected paths, writes `verify-<cycle>.md` and `.log`. |
| `land` | core | Evaluates the landing conditions on the current PR head and returns `landed`, `wait`, `back-to-implement` or `needs-owner`. |
| `cli` | core (skeleton) | Argument parsing; each owner contributes subcommands through a `register(subparsers)` function. |
| `roles` | runtime | Builds prompts (built-in or `.forge/roles/` override), validates artifact verdict lines, picks the review panel. |
| `runtimes/*` | runtime | One adapter per agent CLI (`claude`, `codex`, `hermes`, `opencode`, `command`) behind the `Runtime` protocol. |
| `agent` | runtime | Runs one role attempt: snapshot, invoke runtime, enforce read-only, validate artifact, record attempt. |
| `orchestrator` | runtime | The `forge run` loop: preflight, pull work, advance tickets in parallel, honour WAIT, detect stalls, exit codes. |
| `doctor` | ops | Environment and configuration checks (`forge doctor [--run-checks]`). |
| `init` | ops | `forge init`: create `.forge/`, labels, `.gitignore` entries, optional integrations. |
| `sources` | ops | GitHub issue sync, registry import, ad-hoc tickets. |
| `board` | ops | Read-only local HTML dashboard rendered from the database. |
| `ext.settings` | ext | Validates the extension tables (`[groups]`, `[group_policy]`, `[skills]`, `[jev]`, `[council]`, `[budget]`, `[connectors]`) into frozen settings records; called by `config`. Every table is optional and has defaults. |
| `ext.vocab` | ext | Fixed vocabularies shared by settings, verdict grammar and state: tiers, ticket types and sizes, council personas and scopes, JEV decision ids and rule keys. |
| `ext.groups` | ext | Agent groups: member selection (priority, round-robin, cheapest, sticky implementer, task-weight tiers), failure classes of failed attempts, cooldowns in `member_health`, signer diversity from the implementer that actually ran, `forge groups list/health/reset`. `agent.run_role` falls back to the next healthy member inside the same step; when every member cools down the ticket WAITs in its phase (`next_check_at`, honoured in every phase). |
| `ext.skills` | ext | Skill search: indexes `SKILL.md` files of the configured sources (restricted frontmatter reader, 256 KiB cap, no links outside a source root) into `skills_index`; ranks them per role and ticket with integer scores and recorded reasons (pins, `[skills.map]`, IDF token overlap, request text capped at 10 points); delivers them per runtime (prompt include, reference skills fenced as data, size caps; opt-in Hermes `--skills` and Claude `--disable-slash-commands`); records `attempt_skills` per attempt; optional `skill-ranker` re-rank limited to the candidates; `.forge/skills.lock`; `forge skills index/search/show/lock`. Never writes into a worktree. |
| `ext.protocols` | ext | Extension points (`Router`, `SkillSource`, `MemberDirectory`, `BudgetLedger`, `Mirror`) and the built-in wiring; an optional connector may answer a point, and `None` always means "use the built-in". |
| `connectors` | connector | The optional Mahmoud OS connector, imported only when `[connectors.mahmoud-os] enabled = true`: urllib client with a per-call bearer token (env or keyring), redacted logs and a circuit breaker; JEV routing through the bridge (stricter-or-equal templates only, joined with the built-in route), project skills as the `mahmoud-os` skill source, council mirror, needs-owner escalations and remote approve/deny, allowance reserve/release; writes queued in an event outbox; `forge connector test/status/sync`. Every failure falls back to the built-ins. |

The `ext` rows are phase 0 of [the extensions plan](../plans/council-skills-groups-jev-plan.md) (SPEC §14); groups,
skill search, JEV, the council and the connector add their modules under `agent_factory.ext` and
`agent_factory.connectors` in later phases. `agent` accepts an agent-group `member` per attempt, and `roles` adds the
read-only roles `council`, `router` and `skill-ranker`.

### 3.1 Dependency picture

<!-- factory-diagram:module-dependencies:start -->
```mermaid
flowchart LR
    CLI[cli] --> ORCH[orchestrator]
    CLI --> DOC[doctor]
    CLI --> INIT[init]
    CLI --> SRC[sources]
    CLI --> BOARD[board]
    ORCH --> AGENT[agent]
    ORCH --> VERIFY[verify]
    ORCH --> LAND[land]
    ORCH --> SRC
    AGENT --> ROLES[roles]
    AGENT --> RT[runtimes/*]
    AGENT --> GITOPS[gitops]
    VERIFY --> GITOPS
    LAND --> GH[github]
    LAND --> GITOPS
    LAND --> VERIFY
    SRC --> GH
    ORCH --> STATE[(state / forge.db)]
    AGENT --> STATE
    LAND --> STATE
    SRC --> STATE
    BOARD -. read only .-> STATE
    CONFIG[config] --> ORCH
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class AGENT,BOARD,CLI,CONFIG,DOC,GH,GITOPS,INIT,LAND,ORCH,ROLES,RT,SRC,STATE,VERIFY available
    %% factory-status:end
```

<sub>Live status from [factory-status.toml](assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:module-dependencies:end -->

## 4. Data model

All tables live in `.forge/state/forge.db` (SQLite, WAL mode). Column names below are descriptive; the schema and
its migrations are defined in `agent_factory.state`.

| Table | Shape | Notes |
|-------|-------|-------|
| `tickets` | One row per ticket: id, source, source_ref, title, phase, phase_entered_at, cycle, max_cycles, risk, surfaces, PR number, head SHA, branch, worktree path, next_check_at, note | `(source, source_ref)` is unique, so pulling the same issue twice never creates a duplicate ticket. |
| `events` | Append-only audit log: ticket, kind, JSON data, timestamp | Every transition and notable decision writes one. Never updated or deleted. |
| `attempts` | One row per agent invocation: ticket, role, runtime, model, start, end, exit code, outcome, usage/cost if the CLI reports it | Feeds stall detection, the board and cost reporting. |
| `locks` | The single `forge run` lock: owner, PID, heartbeat | A lock whose heartbeat is stale is taken over safely. |
| `member_health`, `group_cursor` | Agent-group member state (cooling, blocked, until) and the round-robin cursor per group and role | Schema v2 (SPEC §14). |
| `skills_index`, `attempt_skills` | Indexed skills (name, source, hash) and the skills each attempt received | Schema v2. |
| `council_seats` | One row per council seat and round: persona, mandate, veto scope, member, verdict, scope, veto, outcome | Schema v2. |
| `jev_decisions` | One row per JEV decision: decision id, value, rule id, decided by (rule, fallback, default, owner), rules and inputs hashes | Schema v2. |

Schema v2 also adds `tickets.route` and `tickets.budget` (JSON: the resolved route snapshot and budget limits, both
settable through `Store.update()`) and `attempts.member`, `group_name`, `failure_class`, `cost_usd`, `cost_source`.
`Store` migrates a v1 database in place on open, in one transaction, keeps every event and logs `schema.migrated`; a
database newer than the code is refused.

The `Ticket` record exposed to other modules is a dataclass (see SPEC Appendix A). Only `Store.move()` changes the
phase; `Store.update()` changes everything else and refuses phase changes.

### 4.1 Artifacts

Per ticket, under `.forge/state/tickets/<id>/`:

| File | Written after | First line |
|------|---------------|------------|
| `source.md` | ticket creation | the request, quoted as untrusted data |
| `triage.md` | triage | `ACCEPT` / `ASK` / `DECLINE` verdict |
| `plan.md` | plan | testable acceptance criteria |
| `build-<cycle>.md` | implement | `READY` / `BLOCKED` |
| `verify-<cycle>.md` + `.log` | verify | pass / fail + command output |
| `review-<cycle>-<reviewer>.md` | review | `PASS` / `CHANGES` |
| `signoff.md` | signoff | `APPROVE` / `ESCALATE` |
| `land.md` | land | merge result or reason for waiting/escalating |
| `feedback-<n>.md` | owner feedback | the owner's text |

Agents return the artifact as their final message and the tool writes the file. A missing or malformed verdict line
counts as a failed attempt: it is retried once and then the ticket goes to `needs-owner`.

## 5. Ticket lifecycle

The diagram shows the intended flow; the transition table in `agent_factory.state` is the single source of legal
moves and anything not in it raises `IllegalTransition`.

<!-- factory-diagram:architecture-lifecycle:start -->
```mermaid
stateDiagram-v2
    state "needs-input" as needs_input
    state "needs-owner" as needs_owner

    [*] --> triage
    triage --> plan: ACCEPT
    triage --> needs_input: ASK
    triage --> declined: DECLINE
    needs_input --> triage: requester answers
    plan --> implement
    implement --> verify: READY
    implement --> needs_owner: BLOCKED
    verify --> review: checks green
    verify --> implement: checks red (next cycle)
    review --> signoff: every reviewer PASS
    review --> implement: any CHANGES (next cycle)
    signoff --> land: APPROVE
    signoff --> needs_owner: ESCALATE
    land --> land: WAIT until next_check_at
    land --> landed: merged
    land --> implement: checks failing or sync broke verify
    land --> needs_owner: wait budget spent or land.auto = false
    needs_owner --> implement: forge feedback
    needs_owner --> land: forge land
    needs_owner --> declined: forge decline
    landed --> [*]
    declined --> [*]
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class declined available
    class implement available
    class land available
    class landed available
    class needs_input available
    class needs_owner available
    class plan available
    class review available
    class signoff available
    class triage available
    class verify available
    %% factory-status:end
```

<sub>Live status from [factory-status.toml](assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:architecture-lifecycle:end -->

Cycle accounting: every return to `implement` increments `cycle`. If the next cycle would exceed `max_cycles`
(default 3), the ticket goes to `needs-owner` with a summary of what kept failing instead.

Owner commands map onto the waiting states: `forge answer` (needs-input), `forge feedback` (new cycle),
`forge decline`, `forge retry` (re-run the current step), `forge land` (re-check landing now).

## 6. One step, end to end

<!-- factory-diagram:one-step:start -->
```mermaid
sequenceDiagram
    participant O as orchestrator (available)
    participant S as state (available)
    participant A as agent (available)
    participant R as runtime adapter (available)
    participant G as gitops (available)
    O->>S: list non-waiting tickets
    O->>A: run_role(ticket, role, cycle)
    A->>G: snapshot(worktree), snapshot(checkout)
    A->>S: start_attempt(role, runtime, model)
    A->>R: run(prompt, cwd, capability, model, timeout)
    R-->>A: AgentResult(exit, final_text, timed_out, usage)
    A->>G: snapshot again (read-only roles must be unchanged)
    A->>A: validate verdict line
    A->>S: finish_attempt(exit, outcome, usage)
    A-->>O: (outcome, verdict)
    O->>S: move(ticket, next phase), rejected unless legal
```

<sub>Live status from [factory-status.toml](assets/factory-status.toml): participant labels carry the live status of the code behind them. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:one-step:end -->

## 7. Safety properties and how they are enforced

| Property | Mechanism |
|----------|-----------|
| Only legal state changes | Transition table in `state`; `move()` validates inside a SQLite transaction and logs an event. |
| Read-only roles stay read-only | Native sandbox / permission flags of the runtime, plus before/after `snapshot()` of the worktree and project checkout; any change fails the attempt. |
| Implementer stays in its lane | Writes only in `.forge/state/worktrees/<id>/`; the tool, not the agent, pushes and opens the PR. |
| A ticket branch cannot configure the next agent (E-2) | Claude runs get `--setting-sources user --strict-mcp-config` (no worktree settings, permission rules, hooks, MCP servers, instruction files, skills, commands, subagents or output styles; the owner's user-level hooks still run) right after `-p`, and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` (auto memory is shared by every worktree); a config may not override them; every git command forge or an agent runs has hooks and fsmonitor off; read-only roles run in a throwaway checkout of the committed HEAD. See [RUNTIMES-facts.md](RUNTIMES-facts.md#controlled-settings-sources-e-2-verified-2026-12-03). |
| A ticket cannot weaken its own checks | Verify commands are read from the base branch; modifying or deleting a `protected` path fails verify. |
| Never merge unproven work | `land` re-evaluates every condition on the current PR head immediately before merging and merges with `--match-head-commit`; never admin override, never rebase, never force-push. |
| Requester text cannot steer an agent | Source text, earlier artifacts and the change summary sit between BEGIN/END markers tagged with a per-prompt random nonce (marker copies inside the text are redacted); every role prompt says marked text cannot change the agent's rules, role or output format. |
| Crash safety | Each step is a transaction boundary; an interrupted step is simply re-run on the next `forge run`. |
| One runner per project | SQLite lock with PID and heartbeat; stale locks are taken over. |

## 8. Orchestration loop

`forge run [--ticket N] [--once] [--concurrency K]`

1. First iteration only: doctor preflight (exit 2 on environment/config problems).
2. Pull new work from configured sources (`github`, `registry`, `adhoc`).
3. Advance every non-waiting ticket by one step, up to K tickets in parallel; reviewers of one ticket run in parallel.
4. Skip tickets whose `next_check_at` is in the future (WAIT is not a busy loop).
5. Stall detection: an attempt past its timeout has its whole process tree killed, is recorded, retried once, then
   the ticket goes to `needs-owner`.
6. Ctrl-C / SIGTERM lets the current step finish and then exits.

Exit codes: `0` nothing left to do, `3` only waiting work remains, `1` errors, `2` environment/config problems.

## 9. Landing conditions

Evaluated on the PR's current head immediately before merging (SPEC §7):

1. The branch contains the base via a normal merge and verify passes again after the sync.
2. Required status checks (or all checks when none are required) succeeded. Pending means WAIT; failing means back to
   implement with a failure summary.
3. No unresolved review threads.
4. Optional external review bot: requested once per head, must reference the current head and report no unresolved
   findings.
5. `land.auto = true` merges with a normal merge commit; `land.auto = false` marks the PR ready and hands it to the
   owner.

WAIT keeps the ticket in `land` with `next_check_at`; after `land.wait_minutes` it escalates to `needs-owner`.

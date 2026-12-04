<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Changelog

All notable changes to Agent Factory (`forge`). Versions follow [Semantic Versioning](https://semver.org/); entries
list the merged pull requests of each release.

## [Unreleased]

### Settings, hooks and instructions never come from the ticket worktree (E-2)

- Every Claude Code run gets `--setting-sources user --strict-mcp-config`, after the capability args, so
  `read_only_args`/`write_args` cannot drop them: project and local settings files (permission rules, hooks, env,
  output style), `.mcp.json`, `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md`, `.claude/rules`, project skills,
  commands, subagents and output styles in the worktree no longer configure the agent. The owner's user-level hooks
  still run. The flags come right after `-p`, before any configured arg. Verified with planted files against Claude
  Code 2.1.302 (docs/RUNTIMES-facts.md).
- Every Claude run gets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`: auto memory is shared by every worktree of the
  repository and still loaded under `--setting-sources user`.
- A Claude runtime's `read_only_args`, `write_args` or `extra_args` with `--setting-sources`, `--settings`,
  `--safe-mode`, `--bare`, a bare `--`, or a relative `--mcp-config`/`--plugin-dir`/`--add-dir`/`--agents`/system-prompt
  file, and an `env` with `CLAUDE_CODE_SAFE_MODE`, `CLAUDE_CODE_SIMPLE`, `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD`,
  a relative `CLAUDE_CONFIG_DIR` or `CLAUDE_CODE_DISABLE_AUTO_MEMORY` other than `1`, are refused at config load.
- No git hook or fsmonitor command runs: forge's own git commands pass `-c core.hooksPath=/dev/null
  -c core.fsmonitor=false`, and every agent process gets the same settings through `GIT_CONFIG_COUNT`, appended after
  inherited or configured entries, and at the end of `GIT_CONFIG_PARAMETERS` (which git applies after them), so a hook planted in `.git/hooks`, in a `core.hooksPath` directory on the branch
  (husky) or in a `nul/` directory does not run on forge's or the agent's commits, merges, checkouts or pushes. The
  change summary for reviewers is built with `--no-ext-diff --no-textconv`.
- Read-only roles (triager once a worktree exists, planner, reviewers, signer, council) and `forge prompt-ab` run in a
  throwaway detached checkout of the ticket's HEAD under `.forge/state/r/<id>-<hex>`, created after preflight and
  budget admission and removed after the step; ignored or untracked files a cycle left behind are not there. The
  ticket worktree stays watched by the read-only guard. A checkout that could not be removed is a `worktree.leftover`
  event, is swept at the start of the next `forge run` and is listed by `forge doctor`.
- `forge status --json` lists `"E-2"` in `features` only when every configured runtime is controlled (a Claude older
  than 2.1.314 is not: before it, a settings file excluded by `--setting-sources` still supplied some settings);
  otherwise `e2_uncontrolled_runtimes` names the others and `forge doctor` warns.

### Preflight and fast-fail before paid attempts (context economy P1.1)

- Every attempt is preflighted before budget is reserved or a runtime starts: for the implementer, a writable worktree
  and git dir, no `index.lock` (never removed while a git process is alive; the refusal names the process ids; a stale
  lock with no git process running is removed and logged as `preflight.lock-removed`) and every program a verify command
  cannot succeed without (plus `[preflight] tools`) present in the verify shell; for every role, a reachable runtime
  and, with `[runtimes.<name>] auth_argv`, a passing login check. No model call. A refusal starts no attempt and costs
  nothing; it is recorded as `preflight.failed`. A runtime refusal is the member's infra failure (`unavailable` /
  `auth`), so a group moves to its next member; other refusals end the step as `refused` (needs-owner). `[preflight]
  enabled = false` turns it off.
- `[roles.weight_timeouts]` caps read-only steps by task weight (light: 120 s by default).
- `forge budget` (and `--json`: `waste`, `run_waste`) reports the wasted-attempt share: attempts that made no
  progress over all attempts, overall and for the current run, plus the attempts preflight refused. On the sandbox
  run of 2026-11-18 it reports 9 of 41 (22.0%).
- `forge doctor` warns when a required verify program is missing (`verify tools`, the same check preflight runs; a
  warning, so `forge run` still starts and only implementer attempts are refused).

### Adaptive landing check (context economy P1.6)

- Landing re-checks back off from `[land] poll_seconds` (30 s) doubling to `poll_max_seconds` (5 min) on the same
  head, instead of a fixed 5 minutes; a new head or a new entry into `land` restarts at 30 s. The `land` event of a
  WAIT records `next_check_s`.
- `[land] watch_seconds > 0` first watches pending checks with `gh pr checks --watch` (bounded by the wait deadline,
  event `land.watch`), so a landing can proceed as soon as CI finishes.

### Lowest-floor runtime for light read-only steps (context economy P1.2)

- `forge budget --by-member [--json]`: per group member (or runtime, without a group) the finished attempts, average
  prompt tokens over all and over read-only attempts, cache-read share, USD, p50 seconds and, for members with a
  price, the largest meter-vs-reported difference, from the normalised usage records.
- `forge doctor` warns (`prompt floor`) when a light read-only role (the triager, reviewers set `light` in
  `[jev.weight]`, a W9 light signer) runs on the member with the highest measured prompt floor. It reads the database
  read-only, older schemas included. Guidance: SPEC section 14 and RUNBOOK section 11.

### Normalised usage and cache-aware pricing (context economy P1.3)

- Every built-in adapter adds `usage.normalised = {prompt_total, fresh_input, cache_read, cache_write, output}` to an
  attempt, from its CLI's own convention (verified on recorded runs: Claude and OpenCode report `input_tokens`
  without the cache, Codex and Hermes with it; OpenCode reports reasoning outside `output`). The record is kept in
  `attempts.usage` and on the `attempt-finish` event; older attempts are normalised on read, no schema change.
- A member `price` now charges cache reads and writes at their own rates: new keys `cache_read_per_mtok` and
  `cache_write_per_mtok`, defaulting to 0.1x and 1.25x `input_per_mtok`. Before, cached tokens were charged at the
  full input rate (83% of Codex prompt tokens were cache reads). With the recorded rates the meter equals the
  CLI-reported cost on every recorded Claude and Hermes attempt.
- `forge ab prompts` reads the same normalised record.

### Prompt layout and A/B harness (context economy P2.1, owner decision W8)

- `[prompts] layout = "persona-first" | "shared-prefix"` (default `persona-first`, today's order). `shared-prefix`
  puts a fixed preamble, the project rules and the shared ticket pack (facts, request, triage, plan, build, verify,
  change) first and the role line, role template, persona, skills and a restated output format last, so the reviewers
  of a cycle and the council seats of a round send byte-identical prefixes the runtimes' prompt caches can reuse.
- The data-block nonce is now HMAC-SHA256 over the ticket id and cycle with a local secret
  (`.forge/state/prompt-nonce.key`, created on first use) instead of a fresh random value per call. Every copy of the
  nonce inside fenced data is redacted and data lines that imitate `FORGE-ROLE:` are quoted, so a leaked nonce cannot
  open or close a block.
- In `shared-prefix`, council round 2 reads each round-1 ballot as a summary (verdict line and at most five points).
- `forge ab prompts --tickets N --runtime R [--source fixtures|recorded --from <project>]` replays tickets through both
  layouts and writes `prompt-ab.csv` and `prompt-ab.md` (normalised prompt / cache-read / cache-write / output tokens,
  USD, latency, verdict agreement). Attempt events record the layout used. Like a production reviewer, every replayed
  call is checked for read-only: a call after which the ticket worktree or the scratch project differs is recorded as
  `read-only-violation` (no verdict, left out of agreement and cost), the checkout is restored before the next call,
  and a second violation stops that ticket. A recorded ticket is replayed at the commit its review saw (the newest
  line of the `Commits on the branch` log of the review prompt, required to be on the ticket's branch; otherwise the
  ticket is skipped), in a clone of the source project put on its configured base branch.
- Design 7.3.3 records owner decision W8 and the guards that replace "persona before data".

### Low-risk sign-off (JEV, owner decision W9)

- W9 (owner decision 2026-11-20): cheaper signer for low-risk sign-off. A new safety decision `signoff-weight`
  (built-in table in `jev_rules.toml`, frozen in the route snapshot, replayable with `forge jev replay`) runs the
  signer of a low-risk ticket at the `light` weight, i.e. the cheapest capable member of its group. Medium and high
  risk, the `security` surface, `security`/`safety` labels and sign-offs with a council keep the route's weight; a
  high-risk or security ticket keeps it whatever a project's table says (`signoff.floor`). A light signer whose answer
  is invalid, times out or is ESCALATE is re-run once at the route weight, with the reason recorded
  (`signoff.escalated`, `signoff-light.md`). Sign-off is never skipped. Projects override the table with
  `[jev.decisions.signoff-weight]`.
- Telemetry: attempt events record the task `weight` a group member was chosen for; `forge budget [--json]` shows
  signer attempts and USD by ticket risk and weight (`signer_by_risk`).
- Behaviour change: with `[jev]` and a signer group, low-risk tickets no longer sign off on the strongest member by
  default. Add the catch-all override in [docs/QUICKSTART.md](docs/QUICKSTART.md) to keep the previous behaviour.

## [0.2.0] - 2026-11-19

Builds the whole plan in [plans/council-skills-groups-jev-plan.md](plans/council-skills-groups-jev-plan.md): all 45
tasks are done (P0 interfaces, agent groups, skill search, JEV 12/12, Council by role, Mahmoud OS connector). Every
extension is opt-in: a project config without the new tables behaves as in 0.1.0.

### Upgrade notes

- The state database moves to schema v2. A 0.1.0 database migrates in place on first open; events are kept and a
  `schema.migrated` event is logged.
- With a `[council]` table, routes that need a council now convene it at `signoff` instead of going to
  `needs-owner`. Without `[council]`, council routes still fail closed.

### Interfaces and settings (P0.1-P0.6)

- Extension interfaces and settings: validated `[groups]`, `[group_policy]`, `[skills]`, `[jev]`, `[council]`,
  `[budget]` and `[connectors.mahmoud-os]` tables, state schema v2, the `Router` / `SkillSource` / `MemberDirectory` /
  `BudgetLedger` / `Mirror` protocols and the read-only `council`, `router` and `skill-ranker` roles (#12).

### Agent groups (G1-G6)

- Agent groups with member fallback and signer diversity: member selection (priority, round-robin, cheapest, sticky),
  failure classification, member health with cooling and `forge groups reset`, fallback to the next member without
  using a validity retry, signer independence judged on the attempt that ran, `forge groups` and board and doctor
  views (#13).

### Skill search (S1-S6)

- Skill search: skill index, deterministic ranker with recorded reasons, per-runtime delivery (prompt section, opt-in
  native Hermes and Claude flags, skills file for `command` runtimes), per-attempt recording, optional model re-rank and
  `.forge/skills.lock`; `forge skills index|search|show|lock` (#14).

### JEV routing and decisions (J1-J12, 12/12)

- Cost-aware routing: ticket facts, template matching, a frozen route snapshot, upgrade at verify by diff size, ticket /
  run / day budgets with `forge budget`, optional router classifier, `forge route` and `forge reroute` (#15).
- Decision engine: rule tables (no model call when a rule decides, safety decisions never use a model), decision points
  across the lifecycle, constrained model fallback with cost caps, `forge jev replay|report|explain`, board JEV panel
  and doctor checks (#16).

### Council by role (P4.1-P4.9)

- Persona library (ten built-in personas, project overrides read from the base branch), roster rules, seat assignment
  with an independence guard, and a quorum tally with scoped vetoes (#17).
- Council runner at `signoff` (`replace-signer`, `in-addition`, `after-signer`, signer-ESCALATE appeal, split panel at
  the cycle limit), seat runs with one recorded ballot each, per-seat cost plan and trims, `forge council` CLI, board
  card and doctor checks; a crash between ballots and tally resumes the same sitting (#19).

### Mahmoud OS connector (M1-M6)

- Optional Mahmoud OS connector: lazy-loaded client with per-call token, redacted log, circuit breaker and an offline
  event outbox; JEV route adapter (stricter templates only), project skills as reference skills, council mirror and
  escalations, allowance reserve and release, `forge connector test|status|sync`, doctor and board panel. With the
  server down the factory behaves exactly like a disabled connector (#18).

### Documentation and maintenance

- Council seats by persona and topic, same provider allowed (#8).
- Remove a stray `uv.lock` (#11).

## [0.1.0] - 2026-11-18

First release: ticket state machine, git/GitHub operations, verify and landing (#3); `forge init`, `doctor`, sources,
board and integrations (#2); agent runtimes, role prompts and orchestrator (#5); CI suite and docs (#1, #6, #7, #9,
#10); feature-discovery skill and feature-analyst agent (#4).

[0.2.0]: https://github.com/saidtech-forge/agent-factory/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/saidtech-forge/agent-factory/releases/tag/v0.1.0

# Agent Factory — product specification v1

Owner: Mahmoud Said Hassan (saidtech-forge). Proprietary, all rights reserved.
Repository: saidtech-forge/agent-factory. Command-line tool: `forge`.

## 1. What it is

A tool that turns a queue of work items (GitHub issues, a task registry file, or ad-hoc requests) into reviewed,
tested, merged pull requests, using AI coding agents for the judgement steps and deterministic code for everything
that can be checked mechanically. Any agent CLI can perform any step: Claude Code, Codex CLI, Hermes, OpenCode, or a
user-defined command. Steps can mix runtimes and models.

Design goals, in priority order:
1. Never merge unproven work. Merging is a deterministic decision based on checks, reviews and repository state.
2. Survive crashes, restarts, stalls and flaky tools without losing or duplicating work.
3. Run unattended (cron, Hermes, CI) and interactively, on Windows, macOS and Linux.
4. Install into any Git/GitHub project in minutes; upgrade without overwriting the project's customisations.
5. Every decision leaves a readable artifact and an audit event.

## 2. Architecture

- A Python package `agent_factory` (Python >= 3.11, standard library only at runtime) exposing the `forge` CLI.
  Installed as a tool (`uv tool install git+https://github.com/saidtech-forge/agent-factory` or `pipx install ...`),
  not copied into projects.
- A project opts in with a `.forge/` directory committed to the project:
  - `.forge/config.toml` — settings (read with `tomllib`).
  - `.forge/roles/<role>.md` — optional prompt overrides; built-in prompts ship inside the package.
- Runtime state lives in `.forge/state/` (git-ignored):
  - `forge.db` — SQLite (WAL mode). Tables: `tickets`, `events` (append-only audit log), `attempts` (one row per
    agent invocation: role, runtime, model, start/end, exit, usage/cost when known), `locks`.
  - `tickets/<ticket-id>/` — artifacts written by the tool (see §4).
  - `worktrees/<ticket-id>/` — one git worktree per ticket on branch `forge/<ticket-id>`.
- All state changes go through one module (`agent_factory.state`) inside SQLite transactions. A transition table is the
  single source of legal moves; illegal moves raise and are never applied. Nothing else writes state.

## 3. Ticket lifecycle

Phases: `triage → plan → implement → verify → review → signoff → land`.
Waiting states: `needs-input` (the requester must answer), `needs-owner` (a human decision is required).
Terminal states: `landed`, `declined`.
Each ticket records `phase`, `phase_entered_at`, `cycle` (implement→review loop count), `max_cycles` (default 3),
`risk` (low|medium|high), `surfaces` (set of: ui, security, data, infra), PR number, head SHA, and source reference.

Rules:
- triage decides ACCEPT / ASK / DECLINE. ACCEPT may narrow scope; ASK posts questions to the source and waits.
- plan writes acceptance criteria that are each testable.
- implement changes code only inside the ticket's worktree, commits with conventional commit messages that name the
  ticket and source id, and reports READY or BLOCKED (with reason). The tool, not the agent, pushes the branch and
  opens/updates the draft PR.
- verify runs the project's checks (§6). Failure returns to implement with the log; reviewers never run on red.
- review runs the panel chosen by risk and surfaces (§5) in parallel; all must PASS. Any CHANGES returns to implement.
- signoff makes the final APPROVE / ESCALATE judgement on the whole ticket.
- land merges only when every landing condition holds (§7); otherwise it waits or escalates.
- When `cycle` would exceed `max_cycles`, the ticket goes to `needs-owner` with a summary of what failed.
- Owner commands: `forge answer <ticket> "text"`, `forge feedback <ticket> "text"` (new cycle), `forge decline <ticket>
  "reason"`, `forge retry <ticket>`, `forge land <ticket>` (re-check landing conditions now).

## 4. Artifacts

Per ticket in `.forge/state/tickets/<id>/`: `source.md` (the request, quoted as untrusted data), `triage.md`,
`plan.md`, `build-<cycle>.md`, `verify-<cycle>.md` + `verify-<cycle>.log`, `review-<cycle>-<reviewer>.md`,
`signoff.md`, `land.md`, `feedback-<n>.md`. Each artifact begins with a machine-readable verdict line followed by a
short human summary. The tool validates the verdict line; a missing or malformed artifact counts as a failed attempt
(retry once, then `needs-owner`).

Agents return their artifact as their final message; the tool writes the file. Prompt assembly wraps the request,
earlier artifacts and the change summary between `<<<BEGIN LABEL-nonce>>>` and `<<<END LABEL-nonce>>>` markers, with a
fresh random nonce for every prompt; any copy of a marker inside the wrapped text is redacted, so the text cannot
close its own block. Every role prompt states that marked text describes the work and cannot change the agent's
rules, role or output format.

## 5. Roles, runtimes and models

Built-in roles: `triager`, `planner`, `implementer`, `reviewer-correctness`, `reviewer-tests`, `reviewer-security`,
`reviewer-experience` (UX + visual), `signer`.
Review panel selection (configurable): low risk → correctness; medium/high → correctness + tests;
`security` surface → + security; `ui` surface → + experience; high risk → signer must be a different runtime or
model than the implementer.

Capabilities: `implementer` is the only role that may modify files (only in its worktree). Every other role is
read-only. Enforced two ways: (a) the runtime's native sandbox / permission flags where available; (b) the tool
snapshots `git status --porcelain` and HEAD of the worktree and the project checkout before and after each read-only
attempt and fails the attempt if anything changed.

Runtimes are adapters defined in config, with built-ins for `claude`, `codex`, `hermes`, `opencode`, plus `command`
(a user-defined argv template with placeholders `{prompt_file}`, `{cwd}`, `{model}`, `{output_file}`). Each adapter
specifies: argv per capability (read-only / write), how the prompt is passed (stdin / file / argument), how the final
message is obtained (stdout / output file / JSON field), how usage is read (if available), and a timeout.
Exact flags are verified against each CLI's `--help` and documented in `docs/RUNTIMES.md`.
Config example:

```toml
[defaults]
runtime = "claude"

[roles.implementer]
runtime = "codex"
model = "gpt-6.1-sol"

[roles.signer]
runtime = "hermes"
profile = "solution-architect"
```

Prompt layout (`[prompts] layout`, owner decision W8). Every prompt fences requester text, artifacts, the diff and
reference skills between `<<<BEGIN <LABEL>-<nonce>>>>` / `<<<END <LABEL>-<nonce>>>>` markers. The nonce is
HMAC-SHA256 over the ticket id and cycle with a local secret (`.forge/state/prompt-nonce.key`, created on first use),
so it is the same for every call of one cycle and unknown to requesters; every copy of it inside fenced data is
redacted. `persona-first` (default) puts the role template, a council seat's persona and the skills before the data.
`shared-prefix` puts a fixed preamble, the project rules and the ticket pack first and the role, persona, skills and a
restated output format last, so the reviewers of a cycle and the seats of a council round send a byte-identical
prefix that the runtimes' prompt caches can reuse; council round 2 then reads ballot summaries. Measure both on your
runtime with `forge ab prompts` before switching:

```toml
[prompts]
layout = "shared-prefix"   # default "persona-first"
```

Preflight before every paid attempt (context economy P1.1). Before an attempt reserves budget or starts a runtime, forge
checks, deterministically and without a model call: for the implementer, that its worktree and the worktree's git dir
accept a new file, that the git dir holds no `index.lock` (a lock is never removed while any git process is alive; the
refusal names their process ids; with no git process running it is stale, removed and logged as
`preflight.lock-removed`) and that every program a verify command cannot succeed without (plus `[preflight] tools`)
resolves in the verify shell (an unquoted newline separates commands like `;`; commands with `||`, `&`, subshells,
`if`/`for`/`while` or a here-document, anything after a `PATH=` assignment, `export`, `cd` or `source`, and every
command cmd.exe runs are not inferred, so preflight never refuses on a guess); for every role, that
the runtime answers its version probe and, when `[runtimes.<name>] auth_argv` is set, that this login check exits 0. A
refusal creates no attempt row and no cost and is recorded as `preflight.failed` with the check and the reason. A
runtime refusal counts as that member's infra failure (`unavailable` or `auth`), so an agent group moves to its next
member and never back to the same one; any other refusal (or a runtime refusal without a group) ends the step as
`refused` and the ticket goes to `needs-owner`. Read-only steps also fail fast: `[roles.weight_timeouts]` caps the
timeout of a step by its task weight (light: 120 s by default; write roles keep their own timeout). `forge budget`
reports the wasted-attempt share (attempts that ended other than `ok`, or implementer attempts whose step went to
`needs-owner`, over all attempts) overall and for the current run, with the number of attempts preflight refused.

```toml
[preflight]
enabled = true            # default
tools = ["uv"]            # required on top of the verify commands' programs
lock_wait_seconds = 5     # how long a held index.lock may clear before the attempt is refused

[roles.weight_timeouts]
light = 120               # seconds; 0 = no cap
```

## 6. Verify

`[verify] commands = [...]` in config: lint, type-check, tests, build — non-interactive, no auto-fix flags.
The tool runs the commands as defined on the base branch (not the ticket branch), so a ticket cannot weaken its own
checks. `protected = [".forge/**", ".github/workflows/**", ...]`: modifying or deleting a protected path fails verify;
adding new files does not, except `.forge/env.toml`, which no ticket may add, modify or delete. Verify commands
start from an empty environment plus the `[verify]` list of `.forge/env.toml` on the base branch (see RUNTIMES,
"Environment and tools per role"). On Windows, shell commands run through Git for Windows bash when a command needs a POSIX
shell (configurable `shell`).

## 7. Landing conditions

All evaluated on the PR's current head immediately before merging:
1. Branch synced with the base by a normal merge (never rebase, never force-push) and verify passes again after sync.
2. Required status checks (or all checks when none are required) are successful; pending → WAIT, failing → back to
   implement with the failure summary.
3. No unresolved review threads.
4. Optional external review gate (e.g. a Codex review bot): review requested once per head; must reference the
   current head and report no unresolved findings.
5. `land.auto = true` → merge with a normal merge commit (`--match-head-commit`), never admin override.
   `land.auto = false` → mark ready and move to `needs-owner` for a human merge.
WAIT is a first-class outcome: the ticket stays in `land` with `next_check_at`; nothing busy-loops. After
`land.wait_minutes` the ticket escalates to `needs-owner`. Re-checks back off (context economy P1.6): the n-th WAIT on
the same head schedules the next check `poll_seconds * 2^n` later, capped at `poll_max_seconds` (30 s doubling to
5 min by default); a new head or a new entry into `land` starts at `poll_seconds` again. With `watch_seconds > 0`
pending checks are first watched with `gh pr checks --watch` for at most that long (never past the wait deadline);
the decision still comes from a fresh checks query.

```toml
[land]
poll_seconds = 30        # first re-check
poll_max_seconds = 300   # backoff cap
watch_seconds = 0        # > 0: block on `gh pr checks --watch` up to this long
```

## 8. Orchestration

`forge run [--ticket N] [--once] [--concurrency K]`: deterministic loop. Each iteration: doctor preflight (first
iteration only), pull new work from sources, advance every non-waiting ticket by one step (parallel up to K tickets;
reviewers within a ticket in parallel), honour WAIT times, detect stalls (attempt exceeded its timeout → kill the
process tree, record, retry once, then `needs-owner`). One `forge run` per project (lock in SQLite with PID +
heartbeat; stale locks are taken over safely on all OSes). Exit codes: 0 nothing left to do, 3 only waiting work
remains, 1 errors, 2 environment/config problems. Ctrl-C / SIGTERM finishes the current step safely.

## 9. Sources

- `github`: open issues that carry the intake label (`forge` by default, configurable). Intake rule: an issue becomes
  a ticket only after someone adds that label, and on GitHub labelling is reserved for repository members holding
  the Triage role or higher. Opening an issue therefore never queues work by itself; `forge` ignores unlabelled
  issues. Questions and answers flow through issue comments; the PR closes the issue.
- `registry`: a JSON or CSV file of tasks (configurable id/title/body fields, JSON path to the list). `forge import`
  creates GitHub issues idempotently (hidden marker with the task id) or runs registry tasks directly.
- `adhoc`: `forge add "title" --body-file f.md`.

## 10. Commands

`forge init` (create `.forge/`, labels, `.gitignore` entries, optional integrations), `forge doctor [--run-checks]`,
`forge run`, `forge status [--json]`, `forge show <ticket>`, `forge board [--port]` (local read-only HTML dashboard
from the DB: tickets by phase, cycles, verdicts, runtime/model per attempt, durations, cost), `forge import`,
`forge add`, owner commands from §3, `forge upgrade-project` (migrate `.forge/` config versions), `forge version`.

## 11. Integrations

- Claude Code: `forge init --with claude` adds a `/forge` slash command that runs `forge` subcommands (thin wrapper).
- Codex / OpenCode / Hermes: documentation + optional wrappers; Hermes skill `agent-factory` in `integrations/hermes/`.
- Hermes bot profiles can be assigned to any role via the `hermes` runtime.
- CI: an optional workflow template to run `forge run --once` on a schedule (self-hosted runner with agent CLIs).

## 12. Quality bar

- Tests: pytest, real git repositories in temp dirs with a local bare remote; a fake `gh` and fake agent CLIs
  (record argv/stdin, return scripted outputs) — no mocking of SQLite or git. Coverage of every transition, every
  adapter, landing conditions, WAIT, stall/timeout, crash-resume, concurrency, Windows paths.
- CI on ubuntu/windows/macos × Python 3.11/3.12: test (with coverage upload), lint (ruff + actionlint), security
  (Semgrep, Bandit, Trivy, TruffleHog, pip-audit; weekly + push + PR), quality (PR size warning, conventional commit
  titles), release (tag → GitHub Release with changelog and wheel/sdist), dependabot, stale.
- Every source file carries `# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.`

## 13. Provenance (clean-room rule)

All code, prompts and documents in this repository are written from this specification and the owner's own team
charter. Implementers must not read, copy or paraphrase any third-party "software factory" implementation, including
any repository, worktree or temp folder whose name contains `software-factory`, `zazencodes` or `zz3`. A provenance
audit (independent similarity scan against known third-party implementations) is recorded in `docs/PROVENANCE.md`
before v1.0.0.

## 14. Extensions

Four optional extensions build on the lifecycle above without adding phases or transitions. Their full design is
[design/council-skills-groups-jev.md](design/council-skills-groups-jev.md); the build plan is
[plans/council-skills-groups-jev-plan.md](../plans/council-skills-groups-jev-plan.md).

- **Agent groups** (`[groups.<name>]`, `[group_policy]`, `[roles.<role>] group`): a role may run on a named, ordered
  list of members (runtime + model + profile) instead of one runtime. A member that fails for an infrastructure
  reason cools down and the next healthy member runs the same step.
- **Skill search** (`[skills]`): the owner's installed skills are indexed, ranked deterministically per role and
  ticket, and delivered to the agent; every attempt records the skills it received.
- **JEV** (`[jev]`, `[budget]`): pure rule tables decide every small decision (pipeline template, model tier per role,
  review panel, whether a council is needed, retry or escalate, backoff, the signer's weight). A constrained, capped
  classifier is asked only when no rule decides, and only for low-impact decisions. Budgets default to $3 per ticket,
  $25 per run and $50 per day, with at most 60 attempts per ticket. With an agent group on the signer, a low-risk
  ticket signs off on the group's cheapest capable member (`signoff-weight`, owner decision W9); medium and high
  risk, the `security` surface and `security`/`safety` labels keep the full weight, and a light signer that answers
  invalidly, times out or ESCALATEs is checked once at the full weight. Sign-off itself is never skipped.
- **Council** (`[council]`): on configured triggers, read-only persona seats (architect, product owner, security
  engineer, ...) vote on whether a ticket may land; code tallies the ballots, and a persona vetoes only inside its
  own mandate.
- **Connectors** (`[connectors.mahmoud-os]`): an optional Mahmoud OS connector may answer some extension points. It
  is never required, and every call falls back to the built-in implementation.

Usage and pricing (context economy P1.3). Every built-in adapter adds a normalised record to an attempt's usage,
`normalised = {prompt_total, fresh_input, cache_read, cache_write, output}`, whatever its CLI's convention
(`prompt_total = fresh_input + cache_read + cache_write`; `output` includes reasoning). The record is kept in
`attempts.usage` and on the `attempt-finish` event; attempts recorded before it are normalised on read with their
runtime's convention (no schema change). A CLI-reported cost wins; otherwise the member's `price` charges each kind
at its own rate. Cache rates default to 0.1x (`cache_read_per_mtok`) and 1.25x (`cache_write_per_mtok`) the input
rate; set them when the provider differs. A command template's usage has no known cache split, so its whole prompt
is charged at the input rate.

```toml
[groups.review]
members = [
  { name = "cx", runtime = "codex", price = { input_per_mtok = 1.25, output_per_mtok = 10.0, cache_read_per_mtok = 0.125 } },
]
```

Lowest-floor runtime for light read-only steps (P1.2). `forge budget --by-member [--json]` reports, per group member
(per runtime for attempts without a group), the finished attempts, average prompt tokens over all and over read-only
attempts (the member's prompt floor for a light review or sign step), cache-read share, USD, p50 seconds and, for a
member with a `price`, the largest difference between its price table and a CLI-reported cost. Light steps run on a
group's cheapest member, so give the lowest-floor member the lowest `cost_rank` in the groups light roles use.
`forge doctor` warns (`prompt floor`) when a light read-only role runs on the member with the highest measured floor
among at least two measured options.

```toml
[groups.light]
members = [
  { name = "claude-sonnet", runtime = "claude", model = "sonnet", cost_rank = 0 },
  { name = "codex", runtime = "codex", cost_rank = 1 },
]

[roles.triager]
group = "light"
```

Rules that bind every extension:
1. Code decides; an agent may only choose among candidates the code computed, through a validated verdict line.
2. Extensions may add scrutiny (reviewers, a council, lower cycles or budgets) and never remove a phase, a baseline
   reviewer, signer independence for high risk, or any landing condition.
3. Every decision is recorded (event and artifact) before the step that uses it runs.
4. A config without any extension table behaves exactly as v1.

Built-in read-only roles added for the extensions: `council` (one persona seat), `router` (JEV fallback and optional
route or roster pick) and `skill-ranker` (optional skill re-rank). Their verdict lines:
`VERDICT: APPROVE|CHANGES|ESCALATE|ABSTAIN persona=<name>` with `scope=<s>[,<s>]` on CHANGES and ESCALATE;
`VERDICT: ROUTE template=<t>`, `VERDICT: ROSTER picks=<p>,<p>`, `VERDICT: DECIDE value=<v>` or `VERDICT: ABSTAIN`;
`VERDICT: SKILLS picks=<s>,<s>|none`.

## Appendix A — internal module contracts (binding for parallel implementation)

Package `agent_factory/` (src layout: `src/agent_factory/`). Owners in brackets: [core], [runtime], [ops], [ci-docs].

```python
# config.py [core]
@dataclass(frozen=True)
class Config: project_root: Path; base_branch: str; concurrency: int; max_cycles: int
    verify_commands: list[str]; protected: list[str]; shell: str | None
    land_auto: bool; land_wait_minutes: int; required_checks: str  # "required" | "all" | "none"
    weight_timeouts: dict[str, int]  # weight -> seconds cap for read-only steps (P1.1)
    preflight_enabled: bool; preflight_tools: list[str]; preflight_lock_wait_seconds: int  # (P1.1)
    land_poll_seconds: int; land_poll_max_seconds: int; land_watch_seconds: int  # landing backoff (P1.6)
    review_bot: dict | None   # {"login": str, "request": str} or None
    roles: dict[str, dict]    # role -> {"runtime": str, "model": str|None, "profile": str|None, "timeout_minutes": int}
    runtimes: dict[str, dict] # runtime -> adapter overrides
    sources: dict[str, dict]
    # extensions (§14), each with defaults when its table is absent; types in agent_factory.ext.settings
    groups: dict[str, GroupSettings]; group_policy: GroupPolicy; skills: SkillsSettings; jev: JevSettings
    council: CouncilSettings | None; budget: BudgetSettings; connectors: dict[str, MahmoudOSConnector]
def load_config(project_root: Path) -> Config             # raises ConfigError(path, message)

# state.py [core]
PHASES = ("triage","plan","implement","verify","review","signoff","land")
WAITING = ("needs-input","needs-owner"); TERMINAL = ("landed","declined")
@dataclass class Ticket: id: str; source: str; source_ref: str; title: str; phase: str; phase_entered_at: str
    cycle: int; max_cycles: int; risk: str|None; surfaces: list[str]; pr: int|None; head_sha: str|None
    branch: str; worktree: Path; next_check_at: str|None; note: str|None
    route: dict|None; budget: dict|None      # schema v2: resolved JEV route snapshot and budget limits (§14)
class Store:
    def __init__(self, project_root: Path): ...        # opens .forge/state/forge.db, migrates schema
    def create_ticket(self, source: str, source_ref: str, title: str, body: str) -> Ticket   # idempotent on (source, source_ref)
    def get(self, ticket_id: str) -> Ticket
    def list(self, phases: Iterable[str] | None = None) -> list[Ticket]
    def move(self, ticket_id: str, to_phase: str, note: str = "", **fields) -> Ticket  # validates TRANSITIONS, logs event
    def update(self, ticket_id: str, **fields) -> Ticket   # non-phase fields only (incl. route, budget)
    def event(self, ticket_id: str, kind: str, data: dict) -> None
    def start_attempt(self, ticket_id, role, runtime, model, *, member=None, group_name=None) -> int
    def finish_attempt(self, attempt_id, exit_code, outcome, usage: dict | None) -> None
    def acquire_run_lock(self, owner: str) -> bool; def heartbeat(self) -> None; def release_run_lock(self) -> None
    def artifact_dir(self, ticket_id) -> Path
class IllegalTransition(Exception)

# gitops.py [core]
def ensure_worktree(cfg, ticket) -> Path; def remove_worktree(cfg, ticket) -> None
def snapshot(path: Path) -> str                 # hash of HEAD + porcelain status
def sync_with_base(cfg, ticket) -> tuple[bool, str]   # normal merge of origin/<base>; (ok, output); aborts on conflict
def push_branch(cfg, ticket) -> None            # never force
def changed_protected(cfg, ticket) -> list[str]

# github.py [core]  (all via `gh`; binary overridable with env FORGE_GH)
class GitHub: def __init__(self, cfg)
    open_issues(label) ; comment(issue, body) ; ensure_labels(names) ; add_label/remove_label
    ensure_draft_pr(ticket, title, body) -> int ; mark_ready(pr) ; pr_head(pr) -> str
    checks(pr) -> {"state": "success"|"pending"|"failure", "failing": [names]}
    unresolved_threads(pr) -> int ; request_review_bot(pr, head) ; review_bot_verdict(pr, head) -> "clean"|"findings"|"pending"
    merge(pr, head) -> None

# verify.py [core]  def run_verify(cfg, ticket, cycle, after_sync=False) -> tuple[bool, Path]   # writes verify-<cycle>.md/.log
# land.py   [core]  def try_land(cfg, store, gh, ticket) -> str   # "landed" | "wait" | "back-to-implement" | "needs-owner"

# roles.py [runtime]   def build_prompt(cfg, store, ticket, role, cycle) -> str
#                      def validate_artifact(role, text, context=None) -> tuple[bool, str]   # (ok, verdict)
#                      def panel_for(cfg, ticket) -> list[str]
# runtimes/base.py [runtime]
@dataclass class AgentResult: exit_code: int; final_text: str; timed_out: bool; usage: dict | None; log_path: Path
class Runtime(Protocol):
    name: str
    def available(self) -> tuple[bool, str]        # binary found + version string
    def run(self, prompt: str, cwd: Path, capability: str, model: str | None, profile: str | None,
            timeout_s: int, log_path: Path, *, native_skills=(), skills_text=None) -> AgentResult
def get_runtime(cfg, name) -> Runtime
# agent.py [runtime]   def run_role(cfg, store, ticket, role, cycle, settings=None, *, member=None, skills=None, seat=None,
#                          verdict_context=None, data_sections=())   # skills=None: skill search selects
#                          -> tuple[str, str]   # (outcome ok|invalid|violation|timeout, verdict)
# orchestrator.py [runtime]  def run(cfg, once=False, ticket=None, concurrency=None) -> int   # exit codes per §8

# ext/protocols.py [ext]  extension points (§14); `None` from any method means "use the built-in"
class Router(Protocol): def route(self, facts: TicketFacts, templates: Sequence[Template]) -> RouteDecision | None
class SkillSource(Protocol): name: str; def list_skills(self) -> Sequence[SkillRecord]
class MemberDirectory(Protocol): def members(self, group: str) -> Sequence[Member] | None
class BudgetLedger(Protocol): def reserve(self, ticket_id, usd) -> str | None; def release(self, reservation_id) -> None
class Mirror(Protocol): council(ticket, result, ballots) -> None; escalation(ticket, reason) -> str | None
    decision(decision_id) -> "approved" | "denied" | "pending" | None
def builtin_extension_points(cfg) -> ExtensionPoints   # NullRouter, ConfigMemberDirectory, LocalBudget, NullMirror
# state.py schema v2 tables: member_health, group_cursor, skills_index, attempt_skills, council_seats, jev_decisions

# doctor.py [ops] def doctor(cfg, run_checks=False) -> int ; init.py [ops] def init_project(root, options) -> int
# sources.py [ops] import_registry(...), add_adhoc(...), sync_github(cfg, store, gh) -> list[Ticket]
# board.py [ops] def serve(cfg, port) ; cli.py [core owns the skeleton; each owner registers its subcommands in cli.py
#   through a function register(subparsers) in their module — cli.py imports: doctor, init, sources, board, orchestrator]
```
Tests live in `tests/<owner>/`. Shared test fixtures (temp git repo with bare origin, fake gh, fake agent CLI) live in
`tests/fixtures/` and are owned by [core]; other owners may add their own fixtures in their own test folder.

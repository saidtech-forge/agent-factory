<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Design: Council, Skill search, Agent groups and JEV routing

Status: proposed (design only, no code). Owner: Mahmoud Said Hassan.
Binding inputs: [SPEC.md](../SPEC.md) (v1, Appendix A contracts), the owner's two decisions recorded below, and the
open integration PRs #2 (ops), #3 (core), #5 (runtime) read at heads `fb233d4`, `259b3e4` and `32f582c`.

Owner decisions this design implements:

1. All four extensions are designed together in this one document, then built in phases (section 11).
2. Agent Factory ships its **own lighter versions** of the four capabilities inside the `agent_factory` package. Mahmoud
   OS is reachable only through an **optional connector** (section 9). Agent Factory must work fully without Mahmoud OS;
   the connector is never a hard dependency, never imported unless enabled, and every connector call falls back to the
   built-in implementation.
3. The owner's answers of 2026-11-18 to this design's open questions are recorded as decisions D1-D7 (section 11.2)
   and proposed defaults P1-P10 (section 11.3); every section below already implements them. D6 (council seats are
   personas chosen by the ticket's topic, same provider allowed) revises the council of the first revision, and D7 (JEV
   is the deterministic decision engine for every small decision) extends section 6; 11.2 lists what they supersede.
4. Owner decision W8 of 2026-11-20 (context-economy design, issue #20) adds the `shared-prefix` prompt layout: shared
   ticket data first and the persona after it, behind `[prompts] layout`. It revises 7.3.3's "persona before data";
   11.2 records it with its guards.
5. Owner decision W9 of 2026-11-20 (same cost review) makes sign-off cheaper for low-risk tickets: their signer runs on
   the cheapest capable member of its group through the `signoff-weight` decision, with a floor and an escalation
   guard; 6.9.8 specifies it and 11.2 records it.

Clean-room note: this design is written from SPEC.md, the Agent Factory PR heads listed above, and the owner's own
Mahmoud OS repository read only for concepts and API surfaces (cited as `MOS path:line` at commit `08c89ca`). No Mahmoud
OS code is copied; the built-in versions here are new, smaller designs. No third-party software-factory material was
read.

Notation: `AF pr3:state.py:31` means `src/agent_factory/state.py` line 31 at the head of PR #3. `MOS bridge/routes.py:155`
means `services/api/src/dynamic_factory/bridge/routes.py` line 155 in Mahmoud OS unless another path prefix is given.

---

## 1. Goals, non-goals and why each extension pays for itself

### 1.1 Goals

- Raise the quality of what lands, measured by fewer owner escalations that turn out to be avoidable, fewer cycles per
  landed ticket and fewer post-merge fixes.
- Lower cost per landed ticket by sending small, low-risk work to cheaper members and by stopping waste early (budget
  caps, no retries against an exhausted provider).
- Keep the control loop deterministic (SPEC §1 goal 1, ARCHITECTURE §1). Every new decision (route, member, skill set,
  council outcome) is a pure function of config, ticket fields, recorded artifacts, recorded attempts and the clock. An
  agent can only pick among candidates the code already computed, through a validated verdict line.
- Stay standard-library only at runtime (SPEC §2): no YAML, HTTP or vector libraries.
- Leave every SPEC safety property intact: legal transitions only, read-only roles stay read-only, verify on base-branch
  commands, landing gate on the current head, WAIT instead of busy loops, request text as data.

### 1.2 Non-goals

- No hosted service, daemon, web API or database server. State stays in `.forge/state/forge.db`.
- No agent ever decides a phase transition directly; no agent can merge, skip verify or relax the landing gate.
- No step skipping. A route may add scrutiny or change *who* performs a step; it can never remove a SPEC-mandated
  phase or shrink the review panel below the SPEC §5 baseline ("monotone scrutiny", section 6.6).
- No automatic installation, editing or download of skills. Skill search reads what the owner already installed.
- No embeddings or semantic search in v1; ranking is lexical and explainable.
- No learning loop that rewrites config from outcomes. The board shows outcome data; the owner changes config.
- No execution of Mahmoud OS workflows. The connector exchanges classification, catalog, mirror and budget data only.

### 1.3 Value and the failure mode each extension prevents

| Extension | Raises quality by | Lowers cost by | Failure mode prevented |
|---|---|---|---|
| Agent groups | Signer and council independence is checked against the member that actually implemented, not the configured one | Cheapest-capable member per role; no wasted retries on a provider that is rate-limited or out of credit | A run stops with every ticket in `needs-owner` because one subscription hit its cap (OpenCode keeps retrying "Insufficient balance" until killed by timeout: AF pr5:docs/RUNTIMES-facts.md:88-91); a high-risk ticket is "independently" signed by the same model that wrote it after a silent fallback |
| Skill search | Each role gets the owner's relevant procedures (TDD, security review, framework rules) instead of none or all | Only the top few skills are included, under a character budget, instead of whole libraries | Agents ignore project conventions that already exist as skills; prompts bloated with 40+ skill bodies; the owner cannot tell which guidance an attempt received |
| JEV routing | High-risk or unexpectedly large changes get the stricter template; templates can add reviewers or a council; decisions that need a heavy thinker get the strongest model | Low-risk docs/chore tickets run on the cheapest members with a small budget and fewer cycles; small actions and monitoring get the cheapest capable model | One pipeline for everything: expensive models on typo fixes, or cheap models on security changes; runaway spend on a ticket that loops |
| Council | Several focused perspectives (personas such as architect, product owner, security engineer, QA lead, chosen by the ticket's topic) vote on high-risk or contested tickets; each persona vetoes only inside its mandate; dissent is recorded | Used only on configured triggers and under a cost cap; the same subscription may fill several seats; replaces, rather than adds to, an escalation the owner would otherwise have to read in full | A single signer's mistake lands a risky change, or a single signer's caution escalates a sound change; a risk outside the signer's focus (an irreversible migration, an unmet acceptance criterion) is never examined; split review panels at the cycle limit all land on the owner's desk |

---

## 2. Baseline this design extends (facts from the PR heads)

| Fact | Evidence |
|---|---|
| Legal moves come from one table; `needs-owner` and `declined` are reachable from every active phase; `review → signoff` and `signoff → implement` already exist | AF pr3:state.py:30-43 |
| `move()` increments `cycle` on entering `implement` and diverts to `needs-owner` with `resume_phase=implement` past `max_cycles` | AF pr3:state.py:409-421 |
| `update()` may only change `UPDATE_FIELDS`; schema version 1 is created in one step | AF pr3:state.py:45-50, 267-275 |
| Config rejects unknown top-level tables and unknown role keys; roles must be built-in | AF pr3:config.py:42-50, 166-172 |
| Verdict line grammar `^VERDICT: ([A-Z]+)((?: [a-z]+=[^\s=]+)*)$`; triager ACCEPT carries exactly `risk=` and `surfaces=` | AF pr5:roles.py:36, 101-108 |
| Default panel by risk + surfaces; `panel_for()` dedupes; signer independence compares *configured* implementer vs signer `(runtime, model)` | AF pr5:roles.py:42-48, 152-184 |
| Request text and artifacts enter prompts inside nonce-delimited data blocks | AF pr5:roles.py:202-205, 296-311 |
| `run_role()` retries invalid/timeout once (`MAX_ATTEMPTS = 2`), never retries a read-only violation, takes an optional `settings` override | AF pr5:agent.py:17, 43-85 |
| `AgentResult` has exit code, final text, timeout flag, usage and the log path (stdout/stderr live in the log) | AF pr5:runtimes/base.py:30-36, 124-133 |
| A missing binary returns exit code 127 | AF pr5:runtimes/base.py:203-206 |
| Orchestrator honours `next_check_at` only in `land` | AF pr5:orchestrator.py:159-168 |
| Review: any CHANGES returns to implement; signoff: ESCALATE goes to `needs-owner`; high risk without an independent signer goes to `needs-owner` | AF pr5:orchestrator.py:299-326 |
| Usage per CLI: Claude reports tokens and USD; Codex tokens only; Hermes `-z` tokens and cost, `--query-file` none; OpenCode tokens and cost | AF pr5:docs/RUNTIMES-facts.md:11-16, 61-66 |
| Board reads `tickets` and `attempts` and tolerates missing tables | AF pr2:board.py:86-92 |

Integration gap found while reading (not introduced by this design): `roles.panel_for()` reads `cfg.roles["panel"]`
and `signer_settings()` reads `cfg.roles["signer"]["alternate"]` (AF pr5:roles.py:164, 175), but `config.py` rejects a
role named `panel` and the key `alternate` (AF pr3:config.py:49, 168-172). Phase 0 task P0.2 reconciles this.

---

## 3. Cross-cutting design rules

1. **Code decides; agents only choose among computed candidates when the rules cannot decide (D7, 6.9).** Every optional agent step (skill re-rank, router
   classifier, council seat) receives an enumerated candidate list and must answer with a verdict line naming members
   of that list. Anything else is an invalid artifact and the deterministic answer is used.
2. **Pure deciders.** Each extension has one pure function at its core: `route(facts, cfg) -> RouteDecision`,
   `select_member(group, role, weight, ticket, health, cursor) -> Member`, `rank_skills(index, query, cfg) -> list[Hit]`,
   `tally(ballots, rule) -> CouncilOutcome`. They take the clock as an argument. Tests drive them table-first.
3. **Record before acting.** The decision is written as an artifact and an event before the step that uses it runs, so
   a crash between deciding and acting replays the same decision (ARCHITECTURE §7 "crash safety").
4. **No new waiting states and no new phases.** All four fit inside existing phases and existing transitions (section
   4). The only orchestrator change is honouring `next_check_at` in every active phase, not just `land`.
5. **Monotone scrutiny.** Routing, groups and the connector can add reviewers, add a council, lower `max_cycles` or
   lower budgets. They cannot remove a phase, drop a baseline reviewer, relax signer independence or touch landing.
6. **Untrusted text stays data.** Ticket bodies feed deterministic matchers only with capped weight, and reach agents
   only inside the existing nonce data blocks (AF pr5:roles.py:296-301).
7. **Fail closed toward the owner, open toward the built-in.** An extension that cannot decide safely sends the ticket
   to `needs-owner` with a reason. A connector that fails falls back to the built-in implementation silently except for
   an event.

---

## 4. Lifecycle integration and transitions

No new phases and no new transitions are required. The table maps each hook to an existing transition in
`TRANSITIONS` (AF pr3:state.py:31-43).

| Hook | Phase | Existing transition used | What changes |
|---|---|---|---|
| JEV route decided | `triage` (ACCEPT branch) | `triage → plan` | Before moving, compute facts, the route (template and per-role task weight); store `tickets.route`, write `route.md`, event `route.decided` |
| JEV route upgrade | `verify` (green) | `verify → review` | Diffstat checked against template thresholds; upgrades repeat until the resulting template has no exceeded threshold, before the panel is chosen (6.4) |
| Budget exhausted | any active phase | `<phase> → needs-owner` | Preflight in `run_role` refuses to start an attempt over the ticket or run budget |
| Group fallback | any agent phase | none (stays in phase) | Next healthy member tried inside the same step; if none is healthy the ticket WAITs with `next_check_at` |
| All members need credentials | any agent phase | `<phase> → needs-owner` | Reason names the members and failure classes |
| Skills selected | every agent step | none | Prompt section and/or native flag; recorded per attempt |
| Council: high risk / surface trigger | `signoff` | `signoff → land`, `signoff → implement`, `signoff → needs-owner` | Persona roster chosen from the ticket's facts (7.3); council runs in place of or in addition to the signer (7.4) |
| Council: signer ESCALATE appeal | `signoff` | same | With `[council] appeal = true` (default), a signer that actually ran and returned ESCALATE is appealed to the council instead of going straight to `needs-owner`, in every `mode` (7.4) |
| Council: split panel at cycle limit | `review` | `review → signoff` (exists) | When the next cycle would exceed `max_cycles` and the panel is split (at least one PASS and one CHANGES), the ticket moves to `signoff` with note `council:review-split` instead of to `needs-owner` |
| Council: owner request | `needs-owner` | `needs-owner → signoff` (exists, `needs-owner` may enter any phase) | `forge council <ticket>` |

Orchestrator change: `actionable()` skips any active ticket whose `next_check_at` is in the future (today only `land`,
AF pr5:orchestrator.py:165). `Store.move()` already clears `next_check_at` on every move (AF pr3:state.py:426).

<!-- factory-diagram:ticket-lifecycle:start -->
```mermaid
stateDiagram-v2
    state "needs-input" as needs_input
    state "needs-owner" as needs_owner
    [*] --> triage
    triage --> plan: ACCEPT + JEV route decided (route.md)
    triage --> needs_input: ASK
    triage --> declined: DECLINE
    needs_input --> triage: requester answers
    plan --> implement
    implement --> verify: READY (member from group; skills recorded)
    verify --> review: green + route upgrades to a fixed point (diffstat)
    verify --> implement: red
    review --> signoff: every reviewer PASS
    review --> signoff: split panel at cycle limit (council trigger)
    review --> implement: any CHANGES (cycles left)
    signoff --> land: signer APPROVE or persona council APPROVE (incl. appeal)
    signoff --> implement: council CHANGES or in-scope CHANGES veto (cycles left)
    signoff --> needs_owner: unappealed ESCALATE, council ESCALATE, tie or no quorum, unseatable persona, cost cap
    land --> land: WAIT (next_check_at)
    land --> landed: merged
    land --> implement: checks failing
    land --> needs_owner: wait budget spent
    triage --> triage: group WAIT (all members cooling down)
    implement --> implement: group WAIT
    review --> review: group WAIT
    signoff --> signoff: group WAIT
    needs_owner --> signoff: forge council
    needs_owner --> implement: forge feedback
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

<sub>Live status from [factory-status.toml](../assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:ticket-lifecycle:end -->

Every active phase can also move to `needs-owner` on budget exhaustion; those arrows are omitted for readability (they
are the existing `_ANY_ACTIVE` moves).

---

## 5. Agent groups

### 5.1 Concept

A **group** is a named, ordered list of **members**. A member is one concrete way to run an agent: runtime + model +
profile (+ provider label for diversity, + cost hints). A role is assigned to a group instead of a single runtime. The
orchestrator asks the group for a member each time it starts an attempt; when a member fails for an infrastructure
reason (rate limit, credits, auth, binary missing) the group cools that member down and the attempt moves to the next
healthy member. Roles without a group keep today's single `runtime/model/profile` (an implicit one-member group).

Mahmoud OS has no backend concept for this (section 9.6): its `agents` catalog is project-scoped free-form config
(MOS catalog/models.py:14-36) and "teams" exist only in the web client and as a package resource kind
(MOS library/schemas.py:71). The Hermes bot-council practice of "every bot has a fallback on a different provider"
(skill `mahmoud-os-bot-council`, references/model-and-tooling-assignment.md) is the operational idea this generalises.

### 5.2 Config schema

```toml
[groups.coders]
policy = "priority"            # priority | round-robin | cheapest
sticky = true                  # implementer keeps the same member across cycles while it is healthy
max_fallbacks = 2              # extra members tried within one attempt slot
members = [
  { name = "codex-sol",   runtime = "codex",    model = "gpt-6.1-sol",                       provider = "openai",    cost_rank = 3, tier = "heavy" },
  { name = "claude-opus", runtime = "claude",   model = "opus",                              provider = "anthropic", cost_rank = 4, tier = "heavy" },
  { name = "oc-free",     runtime = "opencode", model = "opencode/deepseek-v4.1-flash-free", provider = "opencode",  cost_rank = 0, tier = "light" },
]

[groups.reviewers]
policy = "cheapest"
members = [
  { name = "hermes-sonnet", runtime = "hermes", profile = "claude-sonnet", provider = "anthropic", cost_rank = 2, tier = "standard" },
  { name = "codex-mini",    runtime = "codex",  model = "gpt-6.1-mini",   provider = "openai",    cost_rank = 1, tier = "light" },
]

[groups.signers]
policy = "priority"
diversity = "provider"         # model | runtime | provider: how "different from the implementer" is judged
members = [
  { name = "hermes-architect", runtime = "hermes", profile = "solution-architect", provider = "openai",    tier = "heavy" },
  { name = "claude-sonnet",    runtime = "claude", model = "sonnet",               provider = "anthropic", tier = "heavy" },
]

[roles.implementer]
group = "coders"

[roles.signer]
group = "signers"

[group_policy]                 # settings shared by all groups
rate_limit_minutes = 60
credit_hours = 24

[group_policy.signatures.opencode]  # optional: extend the built-in failure signatures for one runtime
credit = ["Insufficient balance"]
rate_limit = ["usage limit reached"]
```

Validation (config load, fail with `ConfigError`): member names unique across all groups; `runtime` known
(`BUILTIN_RUNTIMES` or `[runtimes.<name>]`, AF pr3:config.py:153); a role may set `group` or `runtime/model/profile`,
not both; `policy`, `diversity` from the enums; signature patterns compile as regular expressions; `max_fallbacks` 0-5.
`provider` defaults to the runtime name. `tier` is the member's capability, `light | standard | heavy` (default
`standard`), used with the route's task weight (5.3, 6.4). `cost_rank` is an integer, lower is cheaper; an optional
`price = { input_per_mtok = 3.0, output_per_mtok = 15.0 }` feeds the budget meter (section 6.7).

### 5.3 Selection policy (deterministic)

Inputs: group, role, ticket, `member_health` rows, `group_cursor` row, implementer member of this ticket, clock.

1. Candidates = members in listed order, minus members whose health is `blocked` (auth, until an owner reset), minus
   members whose health is `cooling` with `until > now`, minus members failing the diversity rule for this role
   (signer only, 5.5; council seats use the persona rules of 7.3.3 instead).
   Task weight from the route (6.4) then narrows the choice: `heavy` defines the **tier-eligible pool** as the group's
   members of the highest `tier` among those that pass the diversity rule (healthy or not), and keeps only candidates
   from that pool, so the strongest model is used. The no-candidate checks of 5.4 then apply to that pool, never to
   the whole group: a weaker tier is never used silently. `light` replaces the group's policy with
   `cheapest` (lowest `cost_rank`), so small actions and monitoring run on the lowest-cost member. `standard` changes
   nothing.
2. `sticky` (implementer only): if the ticket's last `ok` implementer attempt used a member that is still a candidate,
   pick it. Context continuity across cycles matters more than spreading load.
3. Policy:
   - `priority`: first candidate.
   - `round-robin`: first candidate after `group_cursor(group, role).last_member` in list order, wrapping. The cursor is
     updated in the same transaction as `start_attempt`, so restarts continue the rotation.
   - `cheapest`: lowest `cost_rank`, ties broken by list order.
4. No candidate → section 5.4 (WAIT or `needs-owner`).

The chosen member is written to `attempts.member` and event `group.selected {role, group, weight, member, policy, skipped:[...]}`.

### 5.4 Failure classification and fallback

Classification runs only when an attempt failed (`exit_code != 0`, `timed_out`, or empty final text). A successful run
is never classified, so an agent reviewing rate-limiting code cannot trigger a fallback by mentioning "429".
The classifier reads the exit code and the stdout/stderr sections of the attempt log (AF pr5:runtimes/base.py:124-132)
and matches per-runtime signatures (built-in defaults below, extendable in `[group_policy.signatures.<runtime>]`).

| Class | Built-in signals | Member state | Cooldown |
|---|---|---|---|
| `unavailable` | exit 127 (binary not found, AF pr5:runtimes/base.py:203-206) | `cooling` | until next `forge run` preflight finds the binary |
| `rate_limit` | `429`, `rate limit`, `usage limit reached`, `provider_rate_limit`; `resets in <N>h/<N>m` parsed when present | `cooling` | parsed reset time, else `[group_policy] rate_limit_minutes` (default 60) |
| `credit` | `Insufficient balance`, `insufficient_quota`, `credit balance is too low`, `billing` | `cooling` | `[group_policy] credit_hours` (default 24) or `forge groups reset` |
| `auth` | `401`, `unauthorized`, `not logged in`, `invalid api key`, `run .* login` | `blocked` | until `forge groups reset <member>` |
| (none) | anything else | unchanged | normal SPEC retry rules apply |

OpenCode's "keeps retrying until killed" behaviour (AF pr5:docs/RUNTIMES-facts.md:88-91) arrives as `timed_out` with a
credit or rate-limit signature in stdout; the signature wins over plain timeout.

Fallback inside `run_role` (AF pr5:agent.py:55-83):

- An infra-class failure records the attempt with `outcome = "infra"` and `failure_class`, updates `member_health`, and
  immediately starts the next candidate. It does **not** consume one of the role's `MAX_ATTEMPTS` (validity retries).
- At most `max_fallbacks` extra members per attempt slot; read-only snapshot checks run for every member exactly as
  today, and a `violation` still stops everything (never retried, AF pr5:agent.py:78-79).
These checks run on the eligible pool: the whole group after diversity filtering, or for a `heavy` role the
tier-eligible pool (5.3).

- No healthy candidate left and at least one pool member is `cooling` → the step returns `wait`; the orchestrator sets
  `next_check_at` = earliest `until` and the ticket stays in its phase (no transition). Event `group.wait`.
- No candidate and every pool member is `blocked` (auth), or the pool is empty after diversity filtering →
  `needs-owner` with reason, e.g. `signers: no member differs from implementer codex-sol by provider` or
  `signers: every heavy-tier member is blocked (auth); lower tiers not used`.

### 5.5 Diversity constraint for signer and council

SPEC §5 requires a high-risk signer on a different runtime or model than the implementer. Today the check compares
configuration (AF pr5:roles.py:152-170). With fallback, the implementer may have run on a different member than the
configured one, so the check must use the **actual** implementer: the `(runtime, model, provider)` of the last attempt
with `role = implementer` and `outcome = ok` for this ticket. Rules:

- `diversity = "model"` (default, equals SPEC): differ in `(runtime, model)`.
- `diversity = "runtime"`: differ in runtime.
- `diversity = "provider"`: differ in provider label (strongest; avoids two models from one vendor).
- Council seats are not pairwise diverse by default (D6): they are chosen by persona, with one independence guard for
  decisive seats plus the SPEC §5 floor (7.3.4); `[council] require_distinct_providers = true` restores pairwise
  distinct providers.
- `[roles.signer] alternate` remains supported as a one-member fallback group for configs without groups.

### 5.6 Interactions

| With | Behaviour |
|---|---|
| Roles / capabilities | Capability comes from the role, never from the member: a member in a read-only role gets its runtime's read-only flags and the snapshot check (SPEC §5). |
| Review panel | Each reviewer role resolves its own group; reviewers of one ticket may use different members. |
| Signer rule | Section 5.5; checked on actual attempts. |
| Landing gate | Unaffected. |
| `max_cycles` | Unaffected; infra fallbacks are not cycles. |
| WAIT / `needs-owner` | New WAIT reason `group-cooling` in any phase; `needs-owner` only for credentials or impossible diversity. |

### 5.7 Data model, events, artifacts

- `attempts` + columns: `member TEXT`, `group_name TEXT`, `failure_class TEXT`, `cost_usd REAL`, `cost_source TEXT`
  (`reported | priced | estimated`).
- New table `member_health(member TEXT PRIMARY KEY, group_name TEXT, state TEXT, failure_class TEXT, until TEXT,
  last_attempt_id INTEGER, updated_at TEXT)`.
- New table `group_cursor(group_name TEXT, role TEXT, last_member TEXT, updated_at TEXT, PRIMARY KEY (group_name, role))`.
- Events: `group.selected`, `group.fallback {from, to, failure_class}`, `member.cooldown {member, class, until}`,
  `member.reset`, `group.wait {until}`.
- No new artifact; the attempt log already holds the evidence.

### 5.8 Security

- Signatures are matched only on failed attempts and only change *which* member runs next; they cannot change phase,
  capability or verdicts. A hostile request that makes an implementer print "usage limit reached" and exit non-zero can
  at most cost one fallback per slot (`max_fallbacks` cap) and is visible as `group.fallback` events.
- Credentials are never read by Agent Factory; each CLI uses its own login (AF pr5:docs/RUNTIMES-facts.md:79-80).
- `forge groups reset` is an owner command, logged as an event.

### 5.9 Observability and CLI

- Board: a "Groups" panel: members, state, failure class, `until`, attempts and cost per member over the last 7 days;
  each attempt row shows its member.
- `forge groups list` (resolved groups and role assignments), `forge groups health [--json]`,
  `forge groups reset <group>[/<member>]`.
- `forge doctor`: every member's runtime available (`Runtime.available()`), signatures compile, every high-risk-capable
  configuration has at least one signer candidate that can satisfy diversity for each implementer member (warn), and
  every persona that can be decisive has a candidate that passes the independence guard for each implementer member
  (warn).

---

## 6. JEV: cost-aware routing (ticket → pipeline template + model tier), budgets and the decision engine

### 6.1 Concept

JEV is the owner's cost-aware router (decision D5). In the owner's words: "JEV is for small rules and pre-defined
rules; for decisions that need a heavy thinker it selects the best (strongest) model; for a small action or monitoring
something it selects the lowest-cost one to save money." The owner defines JEV by this function rather than as an
acronym. The Mahmoud OS request router has the same shape: deterministic rules first, a bounded model fallback only for
real ambiguity, an explanation, and escalation instead of guessing (MOS plans/mahmoud-os-master-blueprint-v2.1.2.md:248-262;
implementation MOS bridge/classifier.py:65-117).

Owner decision D7 extends JEV to every small decision in the lifecycle (whether a council is needed, which skills,
which reviewers, ask or proceed, retry or escalate, how long to wait, ...): pure rule tables, no model calls, a
constrained fallback only when the rules cannot decide (6.9). Sections 6.2-6.8 describe the routing decisions; 6.9
the engine they and all other decisions run on.

Agent Factory's lighter version classifies each **ticket** after triage into **facts** (type, size, risk, surfaces,
labels) and, from pre-defined rules only, produces two outputs:

1. A **pipeline template**: which group runs each role, which extra reviewers join the baseline panel, how signoff is
   done (signer, council, both), how many skills each role gets, `max_cycles`, and the ticket's budget.
2. A **model tier per role by task weight**: `heavy` for decisions that need a heavy thinker (planning, signoff,
   council seats), which selects the strongest member of the role's group; `light` for small actions and monitoring
   (triage, the router, the skill ranker; implementation on tiny tickets in the `lean` template), which selects the
   cheapest member; `standard` for the rest, which keeps the group's own policy (5.3).

Differences from the Mahmoud OS router, on purpose:

| Mahmoud OS bridge | Agent Factory JEV |
|---|---|
| Routes free-text requests to workflow versions by keyword (MOS bridge/routes.py:180-194) | Routes accepted tickets to pipeline templates by structured facts |
| Several matches → `assisted`, no match → LLM fallback or `human` (MOS bridge/classifier.py:95-116) | Several matches → most specific template, then strictest by declared order; high risk or `security` → strictest; no match → `default` template; classifier agent optional and constrained to tied candidates |
| LLM prompt interpolates the raw request (MOS bridge/classifier.py:125-131) | Classifier sees facts and the request only inside the nonce data block |

### 6.2 Facts (deterministic first)

| Fact | Sources in precedence order | Values |
|---|---|---|
| `risk`, `surfaces` | triager ACCEPT line (exists, AF pr5:roles.py:101-108) | `low|medium|high`; subset of `ui,security,data,infra` |
| `type` | issue label mapping (`[jev.labels]`), conventional prefix of the title (`fix:`, `docs:` ...), triager optional field `type=`, else `feature` | `feature|fix|docs|refactor|test|chore|ci|perf` |
| `size` | issue label mapping (`size/S` ...), triager optional field `size=`, else `m` | `xs|s|m|l|xl` |
| `labels` | source labels (GitHub) or registry tags | strings |
| `paths` | file paths named in plan.md acceptance criteria (after plan) and the diffstat (after implement) | globs |

The triager verdict grammar gains two **optional** fields: `VERDICT: ACCEPT risk=low surfaces=none type=docs size=xs`.
`validate_artifact()` keeps requiring `risk` and `surfaces` and rejects unknown keys or values (change to
AF pr5:roles.py:102-108). Labels and title prefixes come from the requester and are untrusted: they may only select
among templates whose `trust_labels = true`, and they can never lower `risk` below the triager's value.

### 6.3 Config schema

```toml
[jev]
default_template = "standard"
on_ambiguous = "strictest"       # strictest | classifier (applies only to equally specific matches)
classifier = false               # optional router agent, only used when on_ambiguous = "classifier"

[jev.labels]
"type/bug" = { type = "fix" }
"documentation" = { type = "docs" }
"size/XS" = { size = "xs" }
"size/L" = { size = "l" }

[jev.weight]                     # task weight per role → model tier (6.4); templates may override with `weight`
triager = "light"
router = "light"
skill-ranker = "light"
planner = "heavy"
implementer = "standard"
"reviewer-*" = "standard"
signer = "heavy"
council = "heavy"

[jev.templates.lean]
order = 20                       # lower = stricter; duplicate orders are a config error
trust_labels = true
match = { risk = ["low"], size = ["xs", "s"], type = ["docs", "chore", "test", "fix"], surfaces = [] }
groups = { implementer = "coders", planner = "reviewers", "reviewer-*" = "reviewers" }   # light weight → cheapest member
panel_extra = []
signoff = "signer"               # signer | council | signer+council
weight = { implementer = "light", "reviewer-*" = "light" }
skills_max = 2
max_cycles = 2
budget = { usd = 1.00, attempts = 12 }
upgrade_if = { lines_changed = 300, files_changed = 15, paths = ["src/**/auth/**", ".github/**"] }
upgrade_to = "standard"

[jev.templates.standard]
order = 10
match = { risk = ["low", "medium"] }
groups = { implementer = "coders", "reviewer-*" = "reviewers", signer = "signers" }
signoff = "signer"
skills_max = 4
budget = { usd = 3.00, attempts = 30 }
upgrade_if = { lines_changed = 800 }
upgrade_to = "critical"

[jev.templates.critical]
order = 0
match = { risk = ["high"] }
any_surface = ["security", "data"]   # also matches medium risk touching these surfaces
groups = { implementer = "coders", "reviewer-*" = "reviewers" }
panel_extra = ["reviewer-security", "reviewer-tests"]
signoff = "council"
weight = { implementer = "heavy", "reviewer-*" = "heavy" }
skills_max = 5
budget = { usd = 3.00, attempts = 60 }
```

JEV is on when the config has a `[jev]` table (even an empty one); without it forge behaves exactly as before and no
ticket is routed. With `[jev]` and no templates every ticket gets a pass-through route named after `default_template`
(no extra reviewers, `signer` signoff, `[jev.weight]` weights). Budgets (6.7) are enforced when the config has a
`[jev]` or a `[budget]` table.

Validation: template names unique, `order` unique, groups exist, `panel_extra` names known reviewers, `upgrade_to` names a
template with a lower `order` (the termination measure of 6.4; scrutiny is preserved by the join in 6.6), budgets positive, `usd` ≤ `[budget] ticket_usd` and `attempts` ≤ `[budget] ticket_attempts` (6.7), `weight` values in
`light | standard | heavy` for known roles, `skills_max` 0-10, `max_cycles` ≤ `[defaults] max_cycles`.

### 6.4 Deterministic routing rule

1. A template matches when every key in `match` contains the fact's value (`surfaces = []` means "no surfaces"), or when
   `any_surface` intersects the ticket's surfaces.
2. Exactly one match → that template, `source=rules`.
3. Several matches → the most **specific** one wins, `source=rules-specific`. Specificity = number of keys in `match`,
   plus one when `any_surface` is set. Narrow templates (such as `lean`) can therefore coexist with broad catch-alls
   (such as `standard`) without being shadowed.
4. Several matches with equal top specificity → the lowest `order` (strictest), `source=rules-strictest`; or, with
   `on_ambiguous = "classifier"`, the router agent picks among those tied matches (6.5).
5. Safety override: a `high` risk ticket, or one whose surfaces include `security`, always gets the strictest matching
   template regardless of specificity.
6. No match → `default_template`, `source=default`.
7. Task weight per role = `[jev.weight]` overlaid by the template's `weight`. Safety floor: on a `high` risk ticket,
   or one whose surfaces include `security`, no role is below `standard`, and `planner`, `signer` and `council` are
   `heavy`. A requester label can never lower a weight. Triage, the router and the skill ranker run before or outside
   the route, so they always use their `[jev.weight]` value. Weight keys name built-in roles (`triager`, `planner`,
   `implementer`, `reviewer-*`, `signer`, and the P0.5 roles `council`, `router`, `skill-ranker`); an unknown key is a
   config error, never silently ignored.
8. The result is written to `route.md`, event `route.decided {template, weights, source, facts, candidates}`, and a
   **resolved route snapshot** in `tickets.route` (JSON): for the chosen template and for every template on its
   `upgrade_to` chain, the name, `order`, role `groups`, `panel_extra`, `signoff`, `weights`, `skills_max`, `budget`,
   `max_cycles`, `upgrade_if` and `upgrade_to`, plus a SHA-256 of that JSON. The current template's budget and
   `max_cycles` are also copied to `tickets.budget` and `tickets.max_cycles`. From then on every decision for the
   ticket (panel, signoff mode, groups, weights, skills, upgrades) reads the snapshot, never the live template
   definitions, so editing or removing a template (for example `signer+council` → `signer`) cannot change an in-flight
   ticket. Only `forge reroute` re-resolves a ticket against the current config (event `route.override` with the old
   and new hashes). Groups are referenced by name; if a snapshotted group no longer exists, the step goes to
   `needs-owner` naming the group.

With the example in 6.3: a low-risk `xs` docs ticket matches `lean` (specificity 4) and `standard` (1) → `lean`; a
medium-risk ticket touching `security` matches `standard` and `critical` → `critical` (override); a high-risk ticket
matches only `critical`. The `lean` ticket runs triage, the implementer and its reviewers at `light` (cheapest
member) and the planner and signer at `heavy` (strongest member); the `critical` ticket runs the planner, implementer,
reviewers and council at `heavy`, while triage, the router and the skill ranker stay `light`.

**Upgrade at verify → review.** After a green verify, the tool computes `git diff --stat origin/<base>...HEAD` (the
same data reviewers get, AF pr5:roles.py:216-226). A threshold of template `T` is exceeded when the diff's changed
lines are greater than `T.upgrade_if.lines_changed`, its changed files are greater than `T.upgrade_if.files_changed`,
or any changed path matches a glob in `T.upgrade_if.paths`. The upgrade is applied repeatedly against that one
diffstat until it reaches a fixed point, and only then does `panel_for()` run:

```
R = ticket's current effective route, T = its template (both from the route snapshot)
while T has upgrade_if and any threshold of T is exceeded by the diffstat:
    T = T.upgrade_to                     # from the snapshot; event route.upgraded {from, to, threshold, value}
    R = join(R, T)                       # 6.6: scrutiny is combined, never replaced
use R for panel, signoff, groups, weights, skills_max, budget and max_cycles
```

Termination: config validation (6.3) requires every `upgrade_to` to have a strictly lower `order` than its source, and
`order` values are unique, so each hop strictly decreases `order` and no template is visited twice. The loop therefore
stops after at most (number of templates − 1) hops; the implementation also asserts that bound. Once the loop stops,
the final template and the joined route `R` become the snapshot's current template and effective route in one
`update()` (`tickets.route`, `tickets.budget`, `max_cycles`); spend and the cycle count so far still count against the
new limits. Upgrades only go to lower-order templates and every hop is a join, so there is no downgrade path. The check runs after every green verify, so a ticket that grows in a later
cycle is upgraded then.

Example with the 6.3 config: a `lean` ticket whose diff changes 900 lines exceeds `lean`'s 300-line threshold →
`standard`; 900 also exceeds `standard`'s 800-line threshold → `critical`; `critical` has no `upgrade_if` → stop. The
ticket gets the joined route: the `critical` extra reviewers, council signoff and `heavy` implementer and reviewers,
with two `route.upgraded` events. The
same ticket with a 400-line diff stops at `standard` (400 ≤ 800).

### 6.5 Optional router classifier

A read-only built-in role `router`. Prompt: the candidate template names with their `match` blocks, the facts, and the
request inside the nonce data block. Verdict: `VERDICT: ROUTE template=critical` or `VERDICT: ABSTAIN`. The tool
accepts the pick only if it is one of the matched candidates; otherwise (or on ABSTAIN, invalid output, timeout) it
uses the strictest of the tied candidates. The classifier never runs when rules give one answer, so most tickets cost
nothing extra. Under D7 this is the `llm` fallback of the `route-template` decision (6.9.4); the same role answers
every other JEV fallback with `VERDICT: DECIDE value=<allowed>`.

### 6.6 Monotone scrutiny (what a template may and may not change)

| May | May not |
|---|---|
| Choose the group and task weight for any role (above the high-risk floor, 6.4) | Skip triage, plan, verify, review, signoff or land |
| Add reviewers (`panel_extra`) on top of `panel_for()` | Remove a reviewer that `panel_for()` returns for the ticket's risk and surfaces |
| Choose `signer`, `council` or `signer+council` | Remove signer independence for high risk |
| Lower `max_cycles` and budgets | Raise `max_cycles` above `[defaults]`, change verify commands or landing settings |
| Raise `skills_max` | Change role capabilities |

`panel_for()` becomes `baseline_panel(cfg, ticket) ∪ template.panel_extra`; a property test asserts the result always
contains the baseline.

**Join.** A lower `order` alone does not guarantee more scrutiny, so whenever a decided route changes (a diffstat
upgrade, 6.4; a connector route, 9.2; `forge reroute` without `--force`, 6.8) the new effective route is
`join(old, new)`: `panel_extra` is the union; `signoff` is the stricter under `signer` < `council` < `signer+council`;
each role's weight is the higher under `light` < `standard` < `heavy`; `groups`, `skills_max`, `budget` and
`max_cycles` come from the new template. Required approvals, reviewers and model tiers therefore never disappear on
a route change, whatever the custom templates say. A property test asserts that panel, signoff and weights never
decrease across any sequence of route changes.

### 6.7 Budgets

Two meters per ticket, both computed from `attempts` (no separate ledger, nothing stored twice):

- `attempts`: count of attempts for the ticket (always known), including validity retries and infra fallbacks (5.4),
  whether priced or not.
- `usd`: sum of `attempts.cost_usd`, where `cost_usd` is the CLI-reported cost when present (Claude, OpenCode, Hermes
  `-z`), else tokens × the member's configured `price` (Codex reports tokens only). Forge ships no built-in price table
  and never guesses a price (P6). An attempt with neither (Hermes `--query-file` reports nothing,
  AF pr5:docs/RUNTIMES-facts.md:66) is `unpriced`: it counts at `[budget] unknown_attempt_usd` only when the owner
  sets that key (it has no default); otherwise it adds no USD, the board shades it as unpriced, the attempt meter is
  its bound, and `forge doctor` warns for every member that can produce unpriced attempts. `cost_source` records
  `reported | priced | estimated | unpriced`.

```toml
[budget]                          # these values are the defaults (D4); each project overrides them in its own config
ticket_usd = 3.0                  # per ticket; a template's budget.usd may only be lower
ticket_attempts = 60              # design default (not an owner decision); a template's budget.attempts may only be lower
run_usd = 25.0                    # per `forge run` invocation
daily_usd = 50.0                  # rolling 24 h across runs, from attempts.ended_at
reserve_per_attempt_usd = 0.25    # preflight estimate used before an attempt starts
# unknown_attempt_usd = 0.25      # optional; unset means unpriced attempts add no USD (no built-in guess)
```

The defaults apply when a key is absent: $3 per ticket, $25 per run, $50 per day (owner decision D4). A project
changes them in its own `.forge/config.toml`. A ticket's USD limit is its template's `budget.usd` when set (validation
keeps it ≤ `ticket_usd`), else `ticket_usd`.

Preflight runs in `run_role` before **every** `start_attempt`, including validity retries and each infra fallback to
another member (5.4). The attempt is not started when any of these holds: the ticket's attempt count is already at its
attempt limit (the template's `budget.attempts`, else `[budget] ticket_attempts`); `spent + reserve > limit` for the
ticket's USD limit; or the run or day USD meter would be exceeded. The attempt check is separate from the USD check, so
it binds even when every attempt is unpriced. Ticket limit → `needs-owner` with `budget exhausted: $2.90 of $3.00` or
`budget exhausted: 12 of 12 attempts`.
Run or daily limit → no new attempts this run; tickets stay where they are and `forge run` exits 3 (only waiting work),
SPEC §8. The owner raises a ticket budget with `forge budget <ticket> --add 2.00` (event `budget.raised`) and resumes
with `forge retry`. Subscription-billed CLIs report notional USD; the attempt meter is the hard bound there.

### 6.8 Interactions, security, observability, CLI

- Roles: the template supplies the group and task weight per role; roles without an entry keep their
  `[roles.<role>]` setting and the `[jev.weight]` default.
- Review panel and signer rule: 6.6; council via `signoff`. Until the council is built (Phase 4, P4.5-P4.6) a route
  whose effective signoff is `council` goes to `needs-owner` at `signoff` instead of landing, and `signer+council`
  runs the signer first and then goes to `needs-owner` on APPROVE: both fail closed toward the owner (section 3 rule 7).
- Group per role: the route snapshot's `groups` entry (`reviewer-*` covers every reviewer) wins over
  `[roles.<role>] group`; a snapshotted group missing from the config sends the step to `needs-owner` naming it.
- Labels: `forge run` records an issue's labels as event `source.labels` when it creates the ticket; facts read them
  from there.
- Landing gate: unchanged. `max_cycles`: may be lowered per template; the cap still lives in `Store.move()`.
- WAIT / `needs-owner`: budget exhaustion → `needs-owner`; run/day caps → exit 3 with tickets untouched.
- Security: facts come from the triager (a read-only role) and labels gated by `trust_labels`; requester text never
  lowers risk; the classifier is constrained to matched candidates; the route is recorded before use.
- Board: route column with source (`rules`, `rules-specific`, `rules-strictest`, `classifier`, `default`,
  `override`), upgrade marker, budget bar (USD and attempts, with `estimated` share shaded).
- CLI: `forge route <ticket> [--explain]` (facts, candidates, rule that fired), `forge reroute <ticket> --template T`
  (owner override: without `--force` only to a lower-order template, applied as a join (6.6); `--force` replaces the
  route; event `route.override`; a ticket in `signoff` or `land`, or waiting in `needs-owner` to resume one of them,
  goes back to `review` when the new route changes its panel, signoff or reviewer and signer weights, because
  approvals given under the old route do not count for the new one; a landed or declined ticket cannot be
  rerouted), `forge budget [<ticket>] [--add USD]`.
- Data model: `tickets.route TEXT` (JSON resolved route snapshot, 6.4 rule 8), `tickets.budget TEXT` (JSON limits), both added to
  `UPDATE_FIELDS`. Artifact `route.md`: `VERDICT: ROUTE template=lean source=rules` + facts, per-role weights and the
  matching rule. Events `route.decided`,
  `route.upgraded`, `route.override`, `budget.blocked`, `budget.raised`.

### 6.9 JEV as the deterministic decision engine (D7)

Owner decision D7 widens JEV from "route a ticket" to "make every small decision": in the owner's words, "use JEV to
decide if we need the Council or not, also in skills, and in many parts that need small decisions based on input —
there should be NO LLM calls for these decisions, only in case it can't be decided." Each small decision is a named
**decision** with a declarative rule table in TOML, evaluated by one pure Python function with zero model calls. A
model is consulted only when the rules cannot decide, and then only as a constrained, capped classifier (6.9.4).

<!-- factory-diagram:jev-decision:start -->
```mermaid
flowchart LR
    J9["J9 decision points call JEV: council-needed, panel, skills, ask, failure, wait, ..."] --> J8
    J8["J8 rule engine: pure evaluation of rule tables, zero model calls"] -->|a rule decides| REC
    J8 -->|"no rule matches, or an unresolved tie"| MODE{"fallback mode of the decision"}
    MODE -->|"llm (low-impact decisions only)"| J10["J10 constrained classifier: allowed outputs only, cheapest tier, hard cost cap"]
    MODE -->|strict-default| DEF["strict default: the stricter allowed value"]
    MODE -->|needs-owner| OWNER["needs-owner with the decision and its inputs"]
    J10 -->|valid answer| REC
    J10 -->|"invalid, abstain, timeout or over cap (no retry)"| DEF
    DEF --> REC
    REC["decision record: value, rule_id, decided_by, rules hash"] --> J11["J11 deterministic replay and zero-LLM check"]
    REC --> J12["J12 forge jev report and board metrics"]
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class J10,J11,J12,J8,J9 available
    %% factory-status:end
```

<sub>Live status from [factory-status.toml](../assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:jev-decision:end -->

Node ids are the Phase 3 task ids (section 11).

#### 6.9.1 Decision inventory

Every decision point in the lifecycle. "Impact" decides which fallback modes are allowed (6.9.4): a **safety**
decision changes how much scrutiny a ticket gets and may only add it; a **low**-impact decision changes cost or
convenience, never scrutiny.

| Decision id | Where | Inputs | Outputs | Default rule (semantics) | Impact | Fallback (default mode → strict default) |
|---|---|---|---|---|---|---|
| `ask-or-proceed` | before triage | title, body length, issue-template headings present, labels | `proceed`, `ask` (with the missing items) | first-match: body under `min_body_chars` (40), or a heading the source's template marks required (e.g. "Acceptance criteria") missing → `ask`; catch-all `proceed` (the triager still runs and may ASK, SPEC §3) | low | `llm` → `ask` |
| `ticket-type`, `ticket-size` | 6.2 | labels, title prefix, triager `type=`/`size=` | type and size enums | first-match in the 6.2 precedence; catch-all `feature` / `m` | low | `llm` → `feature` / `l` |
| `risk-bump` | after plan and after every implement | touched paths (plan.md and diffstat), labels | added `surfaces`, raised `risk` | union, raise only: `.github/**`, `.forge/**`, `deploy/**` → `+infra`, risk at least `medium`; `**/auth/**`, `**/secrets*`, `**/*permission*` → `+security`, risk `high`; `**/migrations/**`, `**/*.sql` → `+data` | safety | n/a: a union with no matching rule adds nothing (recorded as rule `risk-bump.none`) |
| `route-template` | 6.4 | facts | template names | most-specific; tie → strictest (`order`); safety override | low (the safety floor and join of 6.4/6.6 apply after) | `strict-default` → strictest tied template; `on_ambiguous = "classifier"` sets `llm` among the tied templates (6.5) |
| `role-tier` | 6.4 rule 7 | role, template, risk, surfaces | `light`, `standard`, `heavy` | first-match: template `weight`, then `[jev.weight]`, catch-all `standard`; high-risk floor after | low | `llm` → `heavy` |
| `budget` | 6.7 | template, `[budget]` | USD and attempt limits | minimum of the template value and the caps | safety (may only lower) | `strict-default` → `[budget]` caps |
| `upgrade` | 6.4, verify → review | diffstat lines, files, paths; template | next template or stay | thresholds, repeated to a fixed point | safety (only stricter) | `strict-default` → stay on the stricter template |
| `review-panel` | 6.6 | risk, surfaces, touched paths, template | reviewer set | union: `baseline_panel` ∪ `panel_extra` ∪ path rules (e.g. `**/*.tsx` → `reviewer-experience`) | safety (only add) | n/a: a union with no matching path rule is the baseline ∪ `panel_extra` |
| `council-needed` | 7.2, 7.4 | risk, surfaces, touched paths, template `signoff`, signer verdict, review split at limit | `signer`, `council`, `signer+council` | strictest-match over the rules of 6.9.3: template `signer+council`; risk high; `security` surface; protected paths; schema/data migration paths; money paths; signer ESCALATE appeal; split panel at the cycle limit; catch-all `signer` | safety | `strict-default` → `council` |
| `council-roster` | 7.3.2 | facts, touched paths, route, persona library | deciding, decisive, label and advisory personas | union of rosters + surface floor + default-roster fill, rules order | safety (required seats only add) | `strict-default` → rules order; `pick = "agent"` is an owner opt-in `llm` among the optional candidates only |
| `skills` | 8.4 | role, query tokens, map, pins, deny/allow | skill list | ranking: top `max_per_role` with score ≥ `min_score`, ties by name | low | `strict-default` → pins only (no agent re-rank by default); `rerank = true` sets `llm` among the top `2 × max_per_role` candidates |
| `member` | 5.3 | group, policy, task weight, health, cursor, implementer | member, `wait`, `needs-owner` | policy order after the tier and diversity filters; no candidate → WAIT or `needs-owner` (5.4) | low | `strict-default` → WAIT |
| `failure-action` | 5.4, SPEC §4 | outcome kind (invalid, timeout, violation, infra), failure class, attempt number, role, cost so far | `retry`, `next-member`, `wait`, `needs-owner` | first-match: violation → `needs-owner`; infra class with a healthy member → `next-member`, else `wait`; invalid or timeout on attempt 1 and spend below 80 % of the ticket budget → `retry`; catch-all `needs-owner` | safety | `strict-default` → `needs-owner` |
| `wait-backoff` | 5.4, `land` | failure class, parsed reset time, consecutive waits, phase | `next_check_at` | first-match: parsed `resets in` → that time; `rate_limit` → `rate_limit_minutes × 2^(n−1)`, at most 240 min; `credit` → `credit_hours`; `land` → the existing land poll; catch-all 15 min | low | `llm` → 15 min |
| `signoff-weight` | 6.9.8 (W9), `signoff` | risk, surfaces, labels, template, signoff mode, the route's signer weight | `light`, `route` | first-match: `security`/`safety` label, `security` surface, risk medium/high, council signoff → `route`; risk low → `light`; catch-all `route`. In code, whatever the table says: high risk or `security` surface → `route` (`signoff.floor`); a light signer that is invalid, times out or ESCALATEs → `route` once (`signoff.escalate.*`) | safety (replaced wholesale, values fixed) | `strict-default` → `route` |

`ask` moves the ticket `triage → needs-input` (the transition a triager ASK uses) with a tool-written question listing
the missing items, so an obviously incomplete request costs no model call; `proceed` never skips the triager.

With the built-in tables every decision has a catch-all or a resolving tie rule, so **a default install makes zero
fallback calls**. The fallback modes matter when a project's own tables (6.9.2) leave a gap or set `tie = "fallback"`;
`forge doctor` lists every decision that can fall back and why.

#### 6.9.2 Rule tables

Built-in tables ship as package data (`agent_factory/jev_rules.toml`). A project overrides a decision by defining
`[jev.decisions.<id>]` in its config. For low-impact decisions the project table replaces the built-in rules
wholesale (no silent merge). For safety decisions with `strictest` or `union` semantics the project rules are added
to the built-in ones, so a project can add scrutiny but not remove it; `failure-action` (`first-match`) is replaced
wholesale, but validation requires its first rule to send `outcome = ["violation"]` to `needs-owner` (SPEC §4: a
violation is never retried) and its `default` to be `needs-owner`. Existing keys stay the short form of their decision: `[council] triggers` and `appeal` compile into
`council-needed` rules (`council.trigger.risk-high`, `council.appeal`, ...), `[jev.templates]` is the
`route-template` table, `[jev.weight]` the `role-tier` table, `[skills]` the `skills` table.

```toml
[jev.engine]
fallback_weight = "light"          # the fallback classifier always runs on the cheapest capable member (5.3)
fallback_max_usd = 0.05            # hard cap per fallback call (preflight estimate); over the cap -> strict default
fallback_daily_usd = 1.00          # all fallback calls in a rolling 24 h; over -> strict default
text_rules_max = 1                 # keyword features from request text may match at most this many rules per decision

[jev.decisions.ask-or-proceed]
impact = "low"
semantics = "first-match"          # first-match | most-specific | strictest | union
values = ["proceed", "ask"]        # least to most strict
default = "ask"                    # the strict default
fallback = "llm"                   # llm | strict-default | needs-owner

[[jev.decisions.ask-or-proceed.rules]]
id = "ask.short-body"
when = { body_chars = { lt = 40 } }
then = "ask"

[[jev.decisions.ask-or-proceed.rules]]
id = "ask.missing-ac"
when = { template_missing = ["Acceptance criteria"] }
then = "ask"

[[jev.decisions.ask-or-proceed.rules]]
id = "ask.missing-heading"
when = { template_missing = ["*"] }        # any heading the source requires
then = "ask"

[[jev.decisions.ask-or-proceed.rules]]
id = "ask.proceed"
when = {}
then = "proceed"

[jev.decisions.failure-action]
impact = "safety"
semantics = "first-match"
values = ["retry", "next-member", "wait", "needs-owner"]
default = "needs-owner"
fallback = "strict-default"

[[jev.decisions.failure-action.rules]]
id = "failure.violation"
when = { outcome = ["violation"] }
then = "needs-owner"

[[jev.decisions.failure-action.rules]]
id = "failure.infra"
when = { failure_class = ["rate_limit", "credit", "auth", "unavailable"], healthy_members = { gt = 0 } }
then = "next-member"

[[jev.decisions.failure-action.rules]]
id = "failure.infra-wait"
when = { failure_class = ["rate_limit", "credit", "unavailable"] }
then = "wait"

[[jev.decisions.failure-action.rules]]
id = "failure.retry-once"
when = { outcome = ["invalid", "timeout"], attempt = { lt = 2 }, budget_used = { lt = 0.8 } }
then = "retry"

[[jev.decisions.failure-action.rules]]
id = "failure.escalate"
when = {}
then = "needs-owner"
```

Semantics, stated per decision in the inventory and fixed by `semantics`:

- `first-match`: rules in file order; the first whose `when` holds decides.
- `most-specific`: the matching rule with the most `when` keys; a tie is resolved by `tie = "strictest" | "first" |
  "fallback"` (default `strictest`).
- `strictest`: every matching rule is evaluated and the strictest `then` under `values` wins; the reported `rule_id` is
  the first rule giving that value. Order-independent, so adding a rule can only add scrutiny.
- `union` (set-valued decisions): the union of every matching rule's `then`.

`when` keys (a rule holds when every key holds; a list means "any of"): `labels` (only in tables with
`trust_labels = true`, as in 6.2), `surfaces`, `risk`, `type`, `size`, `paths` and `protected` (globs over touched
paths), `lines_changed`, `files_changed`, `failure_class`, `outcome`, `attempt`, `cycle`, `phase`, `role`,
`cost_usd`, `budget_used` (fraction of the ticket's USD limit), `healthy_members`, `signer_verdict`, `review`,
`signoff`, `template`, `body_chars`, `template_missing` and `text_any` (6.9.5). Numbers take `{ lt | le | gt | ge = n }`.
`template_missing` lists required headings (case-insensitive); `"*"` matches when any heading the source requires is
missing.
An empty `when` is a catch-all. Validation: unknown keys, values outside `values`, a `then` outside `values`, duplicate
rule ids, or a safety table whose `fallback = "llm"` raise `ConfigError`.

#### 6.9.3 Council-needed and other safety decisions

Council-needed is a JEV decision; no model takes part in choosing whether a council sits or who sits on it. The
built-in table (values `signer < council < signer+council`, semantics `strictest`, catch-all `signer`):

```toml
[jev.decisions.council-needed]
impact = "safety"
semantics = "strictest"
values = ["signer", "council", "signer+council"]
default = "council"
fallback = "strict-default"

[[jev.decisions.council-needed.rules]]
id = "council.template-both"
when = { signoff = ["signer+council"] }
then = "signer+council"

[[jev.decisions.council-needed.rules]]
id = "council.template"
when = { signoff = ["council"] }
then = "council"

[[jev.decisions.council-needed.rules]]
id = "council.protected"
when = { paths = [".github/**", ".forge/**"] }
then = "council"

[[jev.decisions.council-needed.rules]]
id = "council.migration"
when = { paths = ["**/migrations/**", "**/alembic/**", "**/*.sql"] }
then = "council"

[[jev.decisions.council-needed.rules]]
id = "council.money"
when = { paths = ["**/billing/**", "**/pricing/**", "**/payments/**", "**/invoice*"] }
then = "council"

[[jev.decisions.council-needed.rules]]
id = "council.none"
when = {}
then = "signer"
```

The `[council] triggers` entries compile into further rules of this table: `risk:high` → `council.trigger.risk-high`
(`when = { risk = ["high"] }`), `surface:security` → `council.trigger.surface-security`, `review:split-at-limit` →
`council.trigger.split-at-limit` (`when = { review = ["split-at-limit"] }`); `[council] appeal = true` adds
`council.appeal` (`when = { signer_verdict = ["ESCALATE"] }`). How a `council` value is run (instead of, after or in
addition to the signer) is still the `mode` of 7.4. The roster is the `council-roster` decision of 7.3.2, rules only by
default. **Scrutiny decisions** (`risk-bump`, `review-panel`, `upgrade`, `council-needed`, `council-roster`) are
monotone per ticket: the value is the stricter of the new result and the ticket's previous value for that decision,
so a council once needed for a ticket stays needed in later cycles, a reviewer once added stays, and a risk once
bumped never falls. `failure-action` and `budget` are safety decisions too, but they are evaluated afresh against
the current attempt, member health and spend: after a `wait`, a later failure can still choose a now-healthy
`next-member`, and an owner's `forge retry` or `forge budget --add` takes effect. Their safety comes from the strict
default and from never using a model, not from persistence.

#### 6.9.4 Fallback: only when the rules cannot decide

A fallback runs only when no rule matches (a table without a catch-all) or a `most-specific` tie has
`tie = "fallback"`. Modes, per decision:

- `strict-default`: the decision's `default` (`decided_by = "default"`). Validation requires it to be at least as
  strict as the table's catch-all value and never the least strict of `values`. For `council-needed` it is `council`:
  `signer+council` also demands a signer approval and is reached only through its own template rule.
- `needs-owner`: the ticket goes to `needs-owner` with the decision id, the inputs and the allowed values.
- `llm` (low-impact decisions only): one call of the read-only `router` role (6.5) at `[jev.engine] fallback_weight`
  (`light` → cheapest capable member, 5.3). The prompt lists the decision id, the allowed values with one line each,
  the structured inputs, and the request only inside the nonce data block. The answer must be
  `VERDICT: DECIDE value=ask` (a value from the computed allowed set; set-valued decisions use a comma list or `none`)
  or `VERDICT: ABSTAIN`. Preflight refuses the call when its estimate exceeds `fallback_max_usd`, the rolling
  `fallback_daily_usd`, or the ticket, run or day budget (6.7). An invalid answer, ABSTAIN, timeout or refused
  preflight gives the strict default; there is no retry (the role's `MAX_ATTEMPTS` is 1). The record has
  `decided_by = "fallback"`, the prompt SHA-256, the attempt id and its cost.

Safety decisions never accept `llm`: any model answer below the strict default would lower scrutiny, and one at the
strict default adds nothing. Defaults: `llm` for `ask-or-proceed`, `ticket-type`, `ticket-size`, `role-tier`,
`wait-backoff`; `strict-default` for `risk-bump`, `budget`, `upgrade`, `review-panel`, `council-needed`,
`council-roster`, `failure-action`, `member`, `route-template` and `skills` (the last two are low-impact, but the owner
asked for no agent re-rank by default and the 6.5 classifier stays opt-in).

#### 6.9.5 Safety, audit and deterministic replay

- **Request text.** Title and body never select a rule directly. They feed only `text_any` keyword features
  (lower-case tokens, 8.4 tokeniser), allowed only in safety tables and only in rules whose `then` adds scrutiny,
  and matching at most `text_rules_max` rules per decision; and the capped 10-point skill feature (8.4). A request
  can therefore only ever make JEV stricter.
- **Monotone scrutiny decisions** (6.9.3); routes are joined (6.6); rosters only add seats (7.3.2).
- **Audit.** Every decision writes event `jev.decided {decision, value, rule_id, decided_by, rules_sha256,
  inputs_sha256}` and one line in the tool-written artifact `decisions.md` of the ticket, e.g.
  `- council-needed = council (rule council.migration, by rule, rules 3f2a9c1b)`, before the step that uses it runs
  (section 3 rule 3).
- **Replay.** At triage the resolved rule tables of every decision are added to the route snapshot (6.4 rule 8) with
  `rules_sha256` (SHA-256 of their canonical JSON plus the package version). The same inputs and the same rules
  version always give the same decision: the evaluator reads only the recorded inputs and the snapshot, and the clock
  is an argument. `forge jev replay <ticket>` recomputes every rule decision of a ticket from its records and reports
  any difference; fallback decisions replay to their recorded value and are never re-asked.

#### 6.9.6 Learning loop without auto-learning

`forge jev report [--since 30d] [--decision <id>]` groups `fallback`, `default` and `needs-owner` decisions by
decision and normalised input pattern (the inputs the table can match on, with paths reduced to their first two
segments), shows the count, the values chosen, the fallback cost, and prints a proposed rule per group. The output is a whole table
per decision, so it parses as it is: a table that replaces the built-in one (low impact, `failure-action`) is printed
with its current rules and the proposals placed before its catch-all, and pasting a proposal over an additive safety
table adds to it (6.9.2), so only the project's own rules and the proposals are printed there. A table whose rules
match on `labels` comes with `trust_labels = true`, because validation stays strict (6.9.2) and refuses `labels`
without it:

```toml
[jev.decisions.ask-or-proceed]
impact = "low"
semantics = "first-match"
values = ["proceed", "ask"]
default = "ask"
fallback = "llm"
trust_labels = true                   # printed because a proposed rule below matches on labels

[[jev.decisions.ask-or-proceed.rules]]
id = "ask.short-body"
when = { body_chars = { lt = 40 } }
then = "ask"

[[jev.decisions.ask-or-proceed.rules]]
id = "proposed.ask-or-proceed.7c1e"   # 9 undecided in 30 days, 8 answered "proceed"
when = { labels = ["question"], body_chars = { ge = 40, le = 900 } }
then = "proceed"
```

The owner reviews and pastes what he wants into `.forge/config.toml`. Forge never edits rules, config or snapshots by
itself; the report is read-only.

#### 6.9.7 Data model, board and metrics

- Table `jev_decisions(id, ticket_id, cycle, phase, decision, value, rule_id, decided_by, rules_sha256,
  inputs_sha256, inputs, allowed, prompt_sha256, attempt_id, cost_usd, created_at)`; `decided_by` is
  `rule | fallback | default | owner`. Artifact `decisions.md` per ticket; events `jev.decided`, `jev.fallback
  {decision, mode, reason}`.
- Board: a JEV panel with, per decision type over the last 7 and 30 days, the share decided by rule, fallback and
  default, the number sent to `needs-owner`, and fallback cost; each ticket card lists its decisions with rule ids.
- CLI: `forge jev explain <ticket> [--decision <id>]` (inputs, matching rules, winner), `forge jev replay <ticket>`,
  `forge jev report`.

#### 6.9.8 Low-risk sign-off weight (W9, owner decision 2026-11-20)

The owner's choice of 2026-11-20 (W9): **"Cheaper model for low-risk sign-off; full model for medium/high risk."**
Context: in the sandbox cost review (issue #20), 6 signer calls (15 % of attempts, $0.28 = 13 % of the reported cost)
re-judged tickets that a single reviewer had already passed as low risk; a read-only review or sign step measured
13,107 prompt tokens on claude, 26,280 on hermes and 86,994 on codex.

- **Decision.** `signoff-weight` (6.9.1) is a built-in rule table in `jev_rules.toml`, values `light < route`. It is
  decided at `signoff`, before a **grouped** signer runs, with inputs risk, surfaces, labels, template, the signoff
  mode (`council-needed`: `signer`, `council` or `signer+council`) and the route's signer weight. Built-in rules
  (first-match): `signoff.labelled` (a `security` or `safety` label), `signoff.security` (`security` surface),
  `signoff.risk` (risk `medium` or `high`) and `signoff.council` (a council also signs off) keep `route`;
  `signoff.low-risk` gives `light`; the catch-all `signoff.default` keeps `route`. `light` runs the signer at the
  `light` task weight, i.e. the cheapest capable member of the signer's group (5.3, `cost_rank`); `route` keeps the
  weight frozen in the ticket's route (6.4 rule 7). The route snapshot itself is not changed.
- **Never skipped.** Only the member changes; the signer always runs, and the council, appeals (7.4) and council seats
  are never affected (a seat is the `council` role, not the signer).
- **Floor in code.** Whatever a project's table says, a ticket that is high risk or has the `security` surface, now
  or in the facts it was routed with (the templates whose weights got the 6.4 high-risk floor), keeps `route`; the
  decision is recorded with rule `signoff.floor`.
- **Escalation guard.** When a light signer's step ends `invalid` or `timeout` (after its validity retry) or it
  answers `ESCALATE` (it disagrees with the review panel that passed the ticket), sign-off runs once more at the route
  weight. Before that run the reason is recorded: decision `signoff-weight = route` with rule
  `signoff.escalate.invalid`, `signoff.escalate.timeout` or `signoff.escalate.verdict`, event `signoff.escalated
  {reason, member, from, to, detail}`, and an ESCALATE answer is kept as `signoff-light.md`. A violation is never
  re-run (it goes to the owner as before). The route-weight verdict is final: APPROVE lands, ESCALATE goes on to the
  appeal or the owner as before. The state is read from the events since the ticket last entered `signoff`, so a
  crash, group wait or budget hold between the two runs neither repeats the light signer nor loses the escalation.
- **Owner override.** A project replaces the table wholesale with its own `[jev.decisions.signoff-weight]`; validation
  keeps `semantics = "first-match"` and `values = ["light", "route"]`. To turn W9 off, give it only a catch-all
  `then = "route"`; to widen it, add rules that give `light` (the floor still applies).
- **Replay and audit.** The table is frozen in the route snapshot with the other rules, so `forge jev replay`
  recomputes the decision from its recorded inputs; the floor and escalation rows are recorded (`by rule`, no rules
  hash). A ticket routed before W9 has no such table in its snapshot and keeps `route` (`signoff.not-in-route`) until
  `forge reroute`.
- **Telemetry.** `attempt-start` and `attempt.<outcome>` events carry the `weight` a group member was chosen for (with
  the member); `forge budget [--json]` adds `signer_by_risk`, signer attempts and USD per ticket risk and weight.
- **Limit.** If the cheapest member is also the one the route weight picks (for example a group whose every member has
  the same tier), W9 saves nothing and an escalation asks the same member again.

---

## 7. Council

[![Council seats are personas chosen by the ticket's topic](../assets/council-personas.svg)](../assets/council-personas.html)

Owner-approved overview of this section, generated with live status by `python scripts/render_factory_diagram.py`
from [scripts/diagram_templates/council_personas.py](../../scripts/diagram_templates/council_personas.py) (layout
source: [docs/assets/council-personas.html](../assets/council-personas.html)). It shows the 7.2 example config on a
high-risk API + schema ticket.

### 7.1 Concept

A council is a single, bounded vote on one question about one ticket at one head: "should this change land as it
is?". Each seat is a **persona**: a perspective with a responsibility (solution architect, product owner, security
engineer, QA lead, ...), defined by a prompt, a mandate, the evidence it needs and a **veto scope**. A persona seat runs
the read-only role `council` on any agent-group member. Seats are defined by perspective, not by provider (owner
decision D6): the same provider, and even the same model, may fill several seats, each with its own persona prompt.
Which personas sit is decided per ticket by deterministic **roster rules** over the ticket's facts and its JEV route
(7.3.2). Each seat votes independently; the tool tallies the ballots with a fixed rule in which a persona's veto
counts only inside its own mandate (7.5). There is no agent "chair" and no agent-written synthesis: the outcome and
the dissent summary are produced by code.

Why perspective rather than provider: the failures a council exists to catch are changes that are right in one
dimension and wrong in another (a correct migration that cannot be rolled back, a working screen that misses an
acceptance criterion, a pricing change that breaks a business rule). A seat with a narrow mandate looks for exactly
that; a second vendor asked the same generic question mostly repeats the first. Provider diversity is still
available as an option (`require_distinct_providers = true`), and the one independence guard of 7.3.4 covers the case
where shared blind spots matter most.

Mahmoud OS has a council record with seats, modes `perspectives|models`, stages
`opinions → critiques → synthesis → complete`, a budget and a free-text synthesis (MOS workspace/models.py:40-66,
workspace/schemas.py:13-16, workspace/routes.py:43, 189-236). Its backend makes no model calls (the web client labels
backend councils "no provider call", MOS apps/web-mahmoud-os/src/workspace-live.ts:85) and has no voting, quorum, tie
or veto rule. Agent Factory's council is the `perspectives` kind with bounded calls per seat and recorded history, plus
the decision rule it needs to gate a ticket.

### 7.2 Config schema

```toml
[council]
group = "council"                   # default members for persona seats without an [council.assign] entry
personas_dir = ".forge/council/personas"   # project personas, read from the base branch (7.3.1)
default_roster = "general"          # roster used when no roster rule matches (7.3.2)
baseline = []                       # personas required on every council, e.g. ["qa-lead"]; empty = topic rosters decide
min_seats = 3                       # deciding seats; a roster may require more
max_seats = 7                       # hard cap on deciding seats
pick = "rules"                      # rules | agent: the router may pick among optional personas (7.3.2)
require_distinct_providers = false  # D6: one provider, even one model, may fill several seats
allow_implementer_model = false     # P7: independence guard for decisive seats on high-risk tickets (7.3.4)
rounds = 1                          # 1 = independent vote; 2 = seats see anonymised round-1 ballots and may revise
quorum = 2                          # valid non-abstaining deciding ballots required; every required seat must answer too
approve_threshold = "2/3"           # fraction of valid ballots that must APPROVE (integer comparison)
scoped_veto = true                  # a CHANGES or ESCALATE inside the persona's veto scope is a veto (7.5)
tie = "escalate"                    # escalate | changes   (changes only while cycles remain)
advisory_seats = 1                  # 0-3 non-deciding seats for free/low-tier members (D3); default 0
max_usd = 1.50                      # council cost cap, estimate rule in 7.6
on_unaffordable = "escalate"        # escalate | signer
triggers = ["risk:high", "surface:security", "review:split-at-limit"]
mode = "replace-signer"             # replace-signer | after-signer | in-addition (directly triggered councils only)
appeal = true                       # a signer that ran and returned ESCALATE is appealed to the council (7.4)
post_dissent = true                 # comment the dissent summary on the PR (does not create review threads)

[council.rosters.sensitive]
order = 5                           # listing and optional-fill order; unique
when = { risks = ["high"], surfaces = ["data", "security"] }
required = ["security-engineer"]
lead = "security-engineer"

[council.rosters.api-schema]
order = 10
when = { surfaces = ["data"], paths = ["**/api/**", "**/migrations/**", "**/alembic/**", "**/*.sql", "**/openapi*.json"] }
required = ["solution-architect", "db-engineer", "qa-lead"]
optional = ["product-owner"]
lead = "solution-architect"

[council.rosters.ui-journey]
order = 20
when = { surfaces = ["ui"] }
required = ["ux-designer", "product-owner", "qa-lead"]
optional = ["solution-architect"]
lead = "ux-designer"

[council.rosters.pricing-billing]
order = 30
trust_labels = true                 # requester labels may select this roster (they can only add seats)
when = { labels = ["billing", "pricing"], paths = ["src/**/billing/**", "src/**/pricing/**"] }
required = ["business-analyst", "project-manager", "security-engineer", "cost-finops"]
optional = ["product-owner"]
lead = "business-analyst"

[council.rosters.infra]
order = 40
when = { surfaces = ["infra"], paths = [".github/**", "**/Dockerfile", "deploy/**"] }
required = ["devops-sre", "security-engineer", "solution-architect"]
optional = ["cost-finops"]
lead = "devops-sre"

[council.rosters.general]
order = 90                          # the default roster; no `when`, so it is used only when nothing else matches
required = ["solution-architect", "qa-lead"]
optional = ["product-owner", "project-manager", "business-analyst"]
lead = "solution-architect"

[groups.council]
policy = "priority"
members = [
  { name = "c-opus",  runtime = "claude",   model = "opus",        provider = "anthropic", tier = "heavy" },
  { name = "c-codex", runtime = "codex",    model = "gpt-6.1-sol", provider = "openai",    tier = "heavy" },
  { name = "c-oc",    runtime = "opencode", model = "opencode/deepseek-v4.1-flash-free", provider = "opencode", tier = "light", cost_rank = 0 },
]
```

Personas backed by Hermes bot profiles. The profiles below exist on the owner's host under
`%LOCALAPPDATA%/hermes/profiles` (2026-11-18); `provider` is each profile's configured provider, used only for display
and for `require_distinct_providers`. A Hermes member runs as `hermes -p <profile>` (AF pr5:runtimes/hermes.py:49-55),
so the bot's own system prompt, tools and model apply, and the persona prompt arrives as the task.

```toml
[groups.bots]
policy = "priority"
members = [
  { name = "h-architect", runtime = "hermes", profile = "solution-architect", provider = "openai-codex", tier = "heavy" },
  { name = "h-security",  runtime = "hermes", profile = "security-engineer",  provider = "openai-codex", tier = "heavy" },
  { name = "h-db",        runtime = "hermes", profile = "db-engineer",        provider = "openai-codex", tier = "heavy" },
  { name = "h-qa",        runtime = "hermes", profile = "qa-tester",          provider = "openai-codex", tier = "heavy" },
  { name = "h-devops",    runtime = "hermes", profile = "devops-engineer",    provider = "opencode-go",  tier = "heavy" },
  { name = "h-ux",        runtime = "hermes", profile = "ui-ux-designer",     provider = "opencode-go",  tier = "heavy" },
  { name = "h-pm",        runtime = "hermes", profile = "project-manager",    provider = "ollama-cloud", tier = "heavy" },
]

[council.assign]                    # persona (or alias) -> preferred members in order; then the [council] group
solution-architect = ["h-architect"]
security-engineer = ["h-security"]
db-engineer = ["h-db"]
qa-lead = ["h-qa"]
devops-sre = ["h-devops"]
ux-designer = ["h-ux"]
project-manager = ["h-pm"]
pa = ["c-opus"]                     # alias of product-owner (7.3.1)
# business-analyst and cost-finops are not assigned: they use the [council] group
```

Validation (config load, `ConfigError`): every persona named in `rosters`, `assign` or `baseline` resolves to a loaded persona or
alias (7.3.1); a persona and its alias may not both appear as `assign` keys; `assign` names existing members;
`when` keys are `surfaces`, `paths`, `types`, `risks`, `labels`, `routes`; `labels` requires `trust_labels = true`;
`surfaces` values are from SPEC §5; `routes` name JEV templates; `lead` is one of the roster's `required`; `order` is
unique; `default_roster` exists; `3 <= min_seats <= max_seats <= 7`; `2 <= quorum <= min_seats`. The previous
revision's `[council] seats`, `[council] diversity` and `[council] escalate_is_veto` keys no longer exist (D6) and are
rejected as unknown keys.

**Advisory seats (owner decision D3).** A free or low-tier member (`tier = "light"` or `cost_rank = 0`, e.g. OpenCode
free) may sit on the council only as an advisory seat. Up to `advisory_seats` such seats are filled after the deciding
seats, from those members only, in policy order; deciding seats never use them. Each advisory seat takes a roster
persona: first the optional candidates that were not seated, then the decisive personas (7.3.2), so a free model adds
a perspective the roster could not afford, or a second opinion on the riskiest one. An
advisory ballot is validated and recorded (`council_seats.advisory = 1`, event `council.ballot {advisory: true}`) and
shown in `council-<cycle>.md`, on the board card and in the PR dissent comment, but it never counts toward `V`,
`quorum` or `approve_threshold` and is never a veto. Advisory seats are exempt from the independence guard and the
`heavy` weight filter (5.3), which apply to deciding seats only; an empty or failed advisory seat never blocks a
council. With the example above and implementer `codex-sol` on a high-risk `data` ticket (the diagram at the top of
this section), `sensitive` and `api-schema` match; the deciding seats are `solution-architect` on `h-architect`,
`db-engineer` on `h-db`, `security-engineer` on `h-security` and `qa-lead` on `h-qa`, all four on one provider, and
`c-oc` is the advisory seat with the `product-owner` persona (optional, not seated because the four required seats
already exceed `min_seats`).

A template's `signoff` is a per-ticket rule that the global `mode` cannot weaken:

- `signer`: adds nothing; the global `triggers`, `mode` and `appeal` still apply to the ticket.
- `council`: the ticket is directly triggered (as if it matched `risk:high`); the global `mode` decides how.
- `signer+council`: the ticket is directly triggered **and** always handled as `in-addition`, whatever the global
  `mode` and whether or not another trigger also fired: the signer and the council both run at `signoff` and both
  must APPROVE. A signer ESCALATE goes to `needs-owner` without appeal (the council cannot overrule a required
  signer), and a high-risk ticket with no signer independent of the implementer (5.5) goes to `needs-owner` as today.
  The council is required, so `on_unaffordable = "signer"` does not apply: an unaffordable council → `needs-owner`.

Whether a council is needed is the JEV decision `council-needed` (6.9.3): pure rules, no model call. `triggers` is
its short form, and the built-in table adds protected, migration and money paths. `triggers` accepts `risk:<level>`,
`surface:<s>` and `review:split-at-limit`; the signer appeal is not a trigger but
the separate `appeal` key, and config validation rejects `signer:escalate` in `triggers` with a message naming
`appeal`. Without a `[council]` table there is no council at all and a signer ESCALATE goes to `needs-owner` exactly
as today; config validation rejects a template with `signoff = "council"` or `"signer+council"` when no `[council]`
table exists.

### 7.3 Personas, rosters and seats

<!-- factory-diagram:council-flow:start -->
```mermaid
flowchart TD
    FACTS["ticket facts, diffstat paths, JEV route"] --> P4_5
    P4_5{"P4.5 council-needed (JEV rule, no model call) and mode"} -->|council runs| P4_2
    P4_1["P4.1 persona library: package data + base-branch personas"] --> P4_2
    P4_2["P4.2 roster rules: union, surface floor, default-roster fill"] --> P4_7
    P4_7{"P4.7 cost estimate within limit?"} -->|"over: drop advisory, then optional"| P4_7
    P4_7 -->|required seats still over| OWNER["needs-owner, or signer when allowed"]
    P4_7 -->|within limit| P4_3["P4.3 seat each persona: same provider allowed, independence guard"]
    P4_3 -->|required persona unseatable| OWNER
    P4_3 --> P4_6["P4.6 read-only persona ballots in parallel"]
    P4_6 --> P4_4["P4.4 pure tally: required seats, scoped veto, 2/3, tie"]
    P4_4 --> OUT["APPROVE, CHANGES, ESCALATE, tie or no quorum"]
    P4_4 --> P4_8["P4.8 board card, PR dissent, forge council"]
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class P4_1,P4_2,P4_3,P4_4,P4_5,P4_6,P4_7,P4_8 available
    %% factory-status:end
```

<sub>Live status from [factory-status.toml](../assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:council-flow:end -->

The flow above is the textual counterpart of the overview image; node ids follow the Phase 4 task ids (section 11).

#### 7.3.1 Persona library

A persona is one Markdown file: a TOML front matter block between `+++` lines (parsed with `tomllib`, standard
library) and a prompt body. Built-in personas ship as package data in `agent_factory/council_personas/<name>.md`.
A project adds or overrides personas with files in `[council] personas_dir` (default `.forge/council/personas/*.md`):
a project file whose `name` equals a built-in replaces that persona entirely, any other name adds a persona. Nothing
in code maps topics to personas; personas, their mandates and the roster rules are all data.

```markdown
+++
name = "security-engineer"
title = "Security engineer"
aliases = []
mandate = "Threats this change introduces or leaves open: authn/authz, injection, secrets, supply chain, data exposure."
checks = [
  "new inputs are validated and encoded wherever outside data enters",
  "authorisation is checked on every new route, command or action",
  "no secret reaches code, logs, artifacts or the PR",
  "new dependencies are pinned and free of known CVEs",
  "error paths do not leak data",
]
evidence = ["diff", "plan.md", "verify log", "reviewer-security artifact", "dependency manifest diff"]
veto_scope = ["security"]
decisive_for = ["security"]
skills = ["security-review"]
+++
You are the security engineer on an Agent Factory council. Judge only whether this change may land as it is ...
```

Rules: `name` equals the file stem; `title`, `mandate`, `checks`, `evidence` and `veto_scope` are required and
non-empty; `decisive_for` is a subset of the SPEC §5 surfaces `ui, security, data, infra` (default empty); `skills`
are pinned for that seat (8.4); `aliases` are unique across every name and alias; the body is non-empty and at most
16 KiB. The scope vocabulary is the union of every loaded persona's `veto_scope`, so a project persona can add a new
scope word. A malformed file is a `ConfigError` naming the file; `forge doctor` shows the resolved library with the
source (`builtin` or `project`) and SHA-256 of each persona. A file may start with one HTML comment (the built-ins
carry the copyright line there) before the `+++` line; the SHA-256 covers the whole file.

Project persona files are read from `origin/<base>` (`git show`), never from the ticket worktree. SPEC §6 makes the
same choice for verify commands, and `.forge/**` is protected only against modification, not against new files, so a
ticket branch could otherwise add or edit a persona that reviews itself. Without an `origin/<base>` ref the local
`<base>` branch is used; without either, only the built-ins load. Config validation (P0.1) checks persona names
against the built-ins and the file names in `personas_dir`; when the ticket is routed, every persona named by the
rosters, `baseline` or `assign` must also resolve in the base-branch library, else the snapshot records the error and
the council fails closed toward the owner with it (a persona only in the working tree is not pushed yet).

Built-in persona library (each file states its mandate, checks, evidence and veto scope as below):

| Persona | Title | Mandate (what it owns) | Must check | Evidence it needs | Veto scope | Decisive for |
|---|---|---|---|---|---|---|
| `solution-architect` | Solution architect | Structure: module boundaries, contracts between components, coupling, consistency with recorded architecture decisions | public interfaces and contracts stay compatible or are versioned; no new cross-layer dependency; the design in `plan.md` is what was built | diff, `plan.md`, `docs/ARCHITECTURE.md`, API/schema diffs | `architecture` | — |
| `product-owner` (aliases `product-analyst`, `pa`) | Product owner / product analyst | **What** is built and **why**: the problem statement, user value, the quality of the acceptance criteria, scope and priority, trade-offs against the roadmap | every AC in `plan.md` is met and testable; the change solves the request's problem; nothing outside the request was added or dropped | request (data block), triage summary, `plan.md`, diffstat, verify summary | `acceptance` (AC not met), `scope` (scope drift from the request) | — |
| `business-analyst` | Business analyst | **How the business works**: processes, business rules, calculations, data definitions (meaning, units, states), stakeholder impact | rules and calculations match the stated policy; states and transitions match the process; field meanings are unchanged or migrated; affected stakeholders are named | request, `plan.md`, diff of rules/calculations, domain docs | `rules` | — |
| `project-manager` | Product / project manager | **When and in what order** it ships: delivery, sequencing, dependencies on other tickets, PRs or teams, rollout order, risk to the timeline | dependencies landed or are flagged; rollout and migration order is safe; the change does not block planned work; breaking changes have a release note | `plan.md`, linked tickets/PRs, diffstat, release notes | `delivery` | — |
| `security-engineer` | Security engineer | Threats introduced or left open (see the file above) | as in the file above | diff, `plan.md`, verify log, `reviewer-security` artifact, dependency diff | `security` | `security` |
| `qa-lead` | QA lead | Whether the evidence proves the change works: test coverage of each AC, regression risk, test quality | each AC has a test; failure paths are tested; no test was weakened or skipped; verify ran the full suite | diff of tests, verify log, `plan.md`, `reviewer-tests` artifact | `tests` | — |
| `db-engineer` | Data / DB engineer | Schema, migrations, data integrity, query cost, retention | migrations are reversible or explicitly one-way with a backup step; constraints and indexes match queries; no silent data loss; personal data handling unchanged or justified | schema and migration diff, queries in the diff, `plan.md` | `data` | `data` |
| `devops-sre` | DevOps / SRE | Build, CI/CD, deployment, configuration, observability, rollback | CI still gates merges; secrets come from the environment; deploy and rollback paths exist; logs and metrics cover new failure modes | CI/workflow diff, Dockerfiles, deploy config, verify log | `infra` | `infra` |
| `ux-designer` | UX designer | User journeys, interaction, accessibility, visual consistency | the journey in the AC works end to end; keyboard and screen-reader access; error states are visible; consistent with the design system | UI diff, screenshots or browser-test evidence, `reviewer-experience` artifact | `ux` | `ui` |
| `cost-finops` | Cost / FinOps | Run-time and infrastructure cost the change causes: paid APIs, compute, storage, model calls, pricing exposure | new paid calls are bounded; no unbounded loops over billable resources; pricing changes match the stated price list | diff, config diff, `plan.md`, budget notes | `cost` | — |

**Boundary between the three product personas** (owner decision D6). They never share a veto scope:

- `product-owner` answers "is this the right thing, and is it what was asked?": problem, value, acceptance criteria,
  scope, priority. It does not judge business-rule correctness or delivery order.
- `business-analyst` answers "does it follow how the business works?": process steps, rules, calculations, data
  definitions, stakeholders. It does not judge whether the feature is wanted, nor schema mechanics (`db-engineer`).
- `project-manager` answers "can it ship now, in this order?": delivery, sequencing, dependencies, timeline risk. It
  does not judge scope (`product-owner`) or rules (`business-analyst`).

An objection from one of them that belongs to another's scope is still recorded, as dissent (7.5).

#### 7.3.2 Roster selection by topic (deterministic first)

Inputs: the ticket facts of 6.2 (`risk`, `surfaces`, `type`, `labels`), the changed paths of the current diffstat
(`git diff --stat origin/<base>...HEAD`, the same data the 6.4 upgrade uses), the ticket's current JEV template name,
the rosters and the persona library. Output: the deciding personas, the decisive personas and the advisory personas.

Steps 1-6 compute the **base selection** without the `labels` key; step 7 adds what labels select.

1. A roster matches when **any** key of its `when` table other than `labels` hits: `surfaces` intersects the ticket's surfaces; `types`,
   `risks` or `routes` contain the ticket's value; `paths` has a glob matching a changed path. A roster without `when`
   never matches by rule.
2. No roster matches → the `default_roster`, `source=default`; otherwise every matching roster, `source=rules`.
3. **Required** = the union of the matched rosters' `required`, the `[council] baseline` personas, plus the
   **surface floor**: every persona whose
   `decisive_for` intersects the ticket's surfaces. The floor is not optional, so a security-surface ticket always
   seats the security persona whatever the rosters say.
4. **Decisive** = the surface-floor personas; when the floor is empty (the ticket has no surfaces, or no persona is
   decisive for them), the `lead` of each matched roster (the default roster's lead when none matched).
5. Target size `n = max(min_seats, |required|)`. When `|required| > max_seats` the council is not convened:
   `needs-owner` with `council roster needs <N> seats, max_seats = <M>`.
6. **Optional** candidates = the union of matched `optional` minus `required`, in roster `order`, then list order,
   followed by the `default_roster`'s `required` and then `optional` personas not already listed. The default roster
   is therefore the fill-up pool: a narrow match such as `sensitive` alone (one required persona, no optional ones)
   still reaches `min_seats`. If even then fewer than `min_seats` personas exist (a project library smaller than
   `min_seats`), the council is not convened: `needs-owner` with `council roster below min_seats`.
   With `pick = "rules"` the first `n − |required|` candidates are seated. With `pick = "agent"` and more candidates
   than open places, the read-only `router` role (6.5) sees the candidate personas as `name: mandate` lines and the
   facts, and answers `VERDICT: ROSTER picks=product-owner,business-analyst` naming exactly `n − |required|` of them,
   or `VERDICT: ABSTAIN`. Picks outside the candidates, a wrong count, ABSTAIN, invalid output or a timeout → the
   rules order. The picker never runs when the rules leave no choice, and `pick = "rules"` (default) never calls a
   model: the roster is the JEV decision `council-roster` (6.9.1), and `pick = "agent"` is an owner opt-in fallback.
7. **Label additions.** A roster with `trust_labels = true` whose `labels` intersect the ticket's labels, and which did
   not already match in step 1, adds its `required` personas that are not yet seated as **label seats**, in roster
   `order`. Label seats vote and veto like any other seat, but they are not required for quorum, they never change
   the base selection (its rosters, fill-up seats, picker choice or decisive set), and seats beyond `max_seats` are
   not added (event `council.seat {skipped: max_seats}`). Requester labels can therefore only add seats, never remove
   or replace one, and never push a ticket to `needs-owner`.
8. The cost rule of 7.6 may then drop advisory, label and optional seats; it never drops a required one.
9. The result is written before any seat runs: tool-written `council-<cycle>-roster.md` with first line
   `VERDICT: ROSTER rosters=sensitive,api-schema seats=4 decisive=db-engineer source=rules`, the facts, every roster
   that matched and the key that fired, the candidates and the picks; event `council.roster`.

**Snapshot and saved roster.** The roster rules, `min_seats`, `max_seats`, `pick` and the persona library (names,
aliases, veto scopes, `decisive_for`, plus the base commit and package version the persona files were read from) are
part of the route snapshot (6.4 rule 8), so editing `[council.rosters]` or a persona file never changes a ticket in
flight; seats read persona bodies from that recorded commit. The snapshot is the route's `council` key; a seat whose
persona file no longer matches the recorded SHA-256 (for example a built-in changed by a package upgrade) is not
seated, and the council fails closed toward the owner until `forge reroute`. The first council for a ticket saves its roster
(`tickets.route`, key `council_roster`). A later council for the same ticket (a new cycle, or `forge council`) re-runs
the rules against the new diffstat and merges the saved roster with each seat keeping its class: saved required
personas join `required` in step 3, saved optional (fill-up) and label personas rejoin as optional and label
candidates ahead of any new ones. Saved optional seats are kept even when the new required seats already reach
`min_seats` (the fill-up count only chooses new candidates), and the snapshot records `personas_dir`, so moving the
folder after routing does not change which persona files a seat reads. A saved required seat is therefore never dropped, and a saved optional or label
seat is dropped only by the rules that apply to its class (unseatable, 7.3.3; cost, 7.6). Every bound (the step 5
`max_seats` cap, quorum and the 7.6 cost rule) is checked on the merged roster before any ballot. A merged roster over `max_seats` is not convened: `needs-owner` with `council roster needs
<N> seats, max_seats = <M>`. Only
`forge reroute` re-resolves rules and personas against the current config.

Required seats are monotone among matched rosters: a new surface, path, type, risk or route only adds rosters, and
required personas are a union, so it never removes a required seat of a roster that still matches, nor a
`[council] baseline` persona (always required). The default roster is a fallback for tickets no rule describes, not a
baseline: when a first topic roster matches, its required seats replace the default's, as the owner's example
rosters intend (the `infra` roster has no QA seat). A project that wants a perspective on every council lists it in
`baseline`. The fill-up seats of step 6 may change with the topic.
Requester labels are stricter still: they never touch the base selection and only add label seats (step 7), so
adding a label never removes any seat; the seat cap and the cost cap bound what that costs.

Worked examples with the 7.2 config (`min_seats = 3`):

| Ticket | Rosters matched (key) | Deciding personas | Decisive |
|---|---|---|---|
| High risk, surfaces `data`, changes `services/api/runs.py` and an Alembic migration (the diagram) | `sensitive` (risks), `api-schema` (surfaces, paths) | security-engineer, solution-architect, db-engineer, qa-lead | db-engineer |
| Medium risk, no surfaces, changes `src/app/api/orders.py` only | `api-schema` (paths) | solution-architect, db-engineer, qa-lead | solution-architect (lead) |
| Low risk, surfaces `ui`, signer escalated (appeal) | `ui-journey` (surfaces) | ux-designer, product-owner, qa-lead | ux-designer |
| Trusted label `billing`, surfaces `security` | base `sensitive` (surfaces); label `pricing-billing` | security-engineer, solution-architect, qa-lead (base, filled from `general`); business-analyst, project-manager, cost-finops (label seats) | security-engineer |
| Trusted label `billing`, no surfaces, no path match | base none → `general`; label `pricing-billing` | solution-architect, qa-lead, product-owner (base); business-analyst, project-manager, security-engineer, cost-finops (label seats) | solution-architect (lead) |
| No label, changes `src/app/billing/invoice.py` | `pricing-billing` (paths) | business-analyst, project-manager, security-engineer, cost-finops | business-analyst (lead) |
| High risk, surfaces `infra, security`, changes `.github/workflows/ci.yml` | `sensitive`, `infra` (surfaces, paths) | security-engineer, devops-sre, solution-architect | security-engineer, devops-sre |
| Medium risk, surfaces `data, ui`, changes an API handler and a page | `sensitive`, `api-schema`, `ui-journey` | security-engineer, solution-architect, db-engineer, qa-lead, ux-designer, product-owner | db-engineer, ux-designer |
| Medium risk, surfaces `security` only, no path match | `sensitive` (surfaces) | security-engineer, solution-architect, qa-lead (filled from `general`) | security-engineer |
| Docs-only appeal, no surfaces, no path match | none → `general` | solution-architect, qa-lead, product-owner (first optional) | solution-architect (lead) |

#### 7.3.3 Seat assignment (same provider allowed)

For each persona, in the order of 7.3.2 (decisive first, then required, then optional):

1. Candidates = the persona's `[council.assign]` members in order, then the `[council] group` members not already
   listed, minus advisory-only members (7.2).
2. Eligibility filters, applied to every candidate whether healthy or not: on a high-risk ticket a decisive seat
   applies the independence guard (7.3.4); with `require_distinct_providers = true` (off by default, D6) a member is
   skipped when its provider equals the implementer's or an already seated persona's provider (the previous
   revision's provider-diversity rule, kept as an option).
3. The `council` task weight (6.4, `heavy` by default and always on high risk) then fixes the **tier-eligible pool**
   exactly as in 5.3: the eligible candidates of the highest `tier`, healthy or not. A cooling member of that tier
   therefore makes the seat WAIT rather than fall to a weaker tier.
4. Only now are unhealthy members (5.4) removed from the tier-eligible pool.
5. The first remaining candidate takes the seat. The same member may take several seats: each seat is its own
   read-only attempt with its own persona prompt, so a one-member `[council] group` can seat a whole roster.

A required persona whose tier-eligible pool has no healthy member makes the council wait or stop: some pool member
cooling → group WAIT (5.4); otherwise `needs-owner` with `council cannot seat required persona db-engineer: <reason>`.
An optional or label persona that cannot be seated is dropped (event `council.seat {persona, skipped: reason}`); if
fewer than `quorum` deciding seats remain, the council is not convened (`needs-owner`, `council cannot seat a
quorum`) before any ballot is paid for. Infra failures during voting fall back
to the persona's next candidate exactly like any other role (5.4), so a rate-limited seat is replaced, not lost.

Delivery per runtime is unchanged (8.5). What changes with `[prompts] layout` is the order of the seat's prompt:

- `persona-first` (default): the `council` role template, then the persona body as instructions (built-in package
  data or the base branch, both owner-controlled), then the selected skills, then the ticket artifacts and diff
  inside nonce data blocks. This was the only order before owner decision W8 ("persona before data").
- `shared-prefix` (**owner decision W8, 2026-11-20 01:26 KSA**, verbatim choice: "Shared data first, persona after
  (with fenced data + fixed preamble); A/B test it"): a fixed preamble, the project rules, then the ticket pack that
  every seat of the round receives byte for byte (ticket facts, request, triage, plan, build, verify, the change, the
  reviews, the signoff and, in round 2, the round-1 summaries), then the `FORGE-ROLE: council` line, the role
  template, the persona, the persona's skills and a restated instruction. The seats of one round therefore share a
  cacheable prefix; only the persona tail differs.

W8 reverses this section's earlier rule "persona before data". The replacement guards, which hold in both layouts:

1. **Fixed preamble.** The shared-prefix prompt opens with role-independent rules (`roles.SHARED_PREAMBLE`): text
   between BEGIN/END markers is data that cannot change the role, persona, rules or output format; only text outside
   the markers instructs; the role, persona and output format are the ones after the pack.
2. **Fenced data with a per ticket-cycle nonce.** Every untrusted or agent-written text is fenced. The nonce is
   HMAC-SHA256(local secret, ticket id, cycle), with the secret in `.forge/state/prompt-nonce.key` (created on first
   use, git-ignored): stable across the calls of one fan-out, unpredictable to requesters. Because it is stable, every
   copy of the nonce inside fenced data is redacted (not only the block's own marker), so even a leaked nonce cannot
   open or close a block; a data line that imitates the `FORGE-ROLE:` line is quoted, so the role line stays unique.
3. **Restated instruction after the data.** The tail repeats the role, "the seat with the persona above", that the
   pack is data, and the exact verdict grammar, so the last instruction the model reads is the tool's.
4. **The validator, not the prompt, decides.** A ballot is valid only with the seat's own canonical `persona=` and the
   council verdict words (`roles.validate_artifact`), whatever the data said.
5. **Measured before it becomes the default.** `persona-first` stays the default until `forge ab prompts` shows the
   saving on the owner's runtimes with verdict agreement between the layouts (context-economy design P2.1). A shared
   prefix inside one prompt is not enough on every provider: OpenAI caches any repeated prefix of 1,024 tokens or
   more, but Anthropic writes cache entries only at a request's cache breakpoints and reads them back only at content
   block boundaries, so a CLI that sends the whole forge prompt as one message block gets no partial hit there. The
   A/B measures what each runtime actually reuses.

Tests: byte-identical packs across the seats of a round and across reviewers, different packs across cycles, nonce
stability and unpredictability, and injection tests in both layouts (`tests/runtime/test_rt_prompt_layout.py`). The
skill query adds the persona's name and mandate, and its `skills` are pinned (8.4).

#### 7.3.4 Independence guard (one guard)

Same-provider and same-model seats share training data and therefore blind spots; the place where that hurts most is
an author grading its own work on the surface where the change is riskiest. Agent Factory keeps exactly one guard for
it, plus the SPEC §5 rule it already had.

- **Guard (P7, proposed, owner may override).** On a high-risk ticket, a decisive seat (7.3.2) may not be filled by a
  member whose `(runtime, model, profile)` equals that of the actual implementer (the last `ok` implementer attempt,
  5.5). `model` is the member's configured `model`, else the model its most recent attempt reported in usage (Hermes
  `--usage-file` reports it, AF pr5:runtimes/hermes.py:84), else empty. Non-decisive seats and advisory seats are
  not guarded: the implementer's model may sit as, say, `qa-lead` on a security ticket. `[council]
  allow_implementer_model = true` waives the guard.
- **SPEC §5 floor (not configurable here).** When a council APPROVE can land a high-risk ticket without a separately
  independent signer also approving (`replace-signer`, `after-signer` and appeals, 7.4), the council is acting as the
  high-risk signer, so its APPROVE additionally needs at least one APPROVE ballot from a deciding seat that differs
  from the implementer in runtime or effective model, SPEC §5's own test (AF pr5:roles.py:152-170); otherwise the
  outcome is `needs-owner` with `no SPEC §5-independent approval`. `allow_implementer_model` cannot waive this
  (section 3 rule 5). In `in-addition` and `signer+council` the signer already carries SPEC §5.

Examples with the 7.2 config on a high-risk `data` ticket: implementer `codex-sol` (`codex`, `gpt-6.1-sol`) → the
decisive `db-engineer` seat goes to `h-db` (`hermes`, profile `db-engineer`), a different member, so the guard passes,
and the runtime differs, so the floor can be met. If the implementer was `h-db` itself, `h-db` is skipped for the
`db-engineer` seat and `c-opus` takes it. The guard sees configured and reported identity only: a Hermes profile
that uses the same underlying model through another runtime is a different member, which is why
`require_distinct_providers` remains available.

### 7.4 When the council replaces or adds to signoff

`mode` governs only **directly triggered** councils (`risk:*`, `surface:*`, template `signoff = "council"`); a
template's `signoff = "signer+council"` always means `in-addition` for its tickets (7.2). The signer appeal is governed
by `appeal` alone and applies in every mode.

| Trigger | `replace-signer` (default) | `after-signer` | `in-addition` |
|---|---|---|---|
| `risk:high`, `surface:<s>`, template `signoff = "council"` | council instead of signer; SPEC §5 is met through the 7.3.4 floor | signer first; council only if signer ESCALATEs | signer and council must both APPROVE |
| template `signoff = "signer+council"` (with or without another trigger) | signer and council must both APPROVE | same | same |
| Signer ESCALATE appeal (`appeal = true`) on a ticket with no direct trigger | council is the appeal | same | same |
| Signer ESCALATE on a directly triggered ticket | n/a (no signer ran; a council ESCALATE is never appealed); `signer+council` tickets: `needs-owner` | council (the mode itself; runs even with `appeal = false`); `signer+council` tickets: `needs-owner` | `needs-owner` (both approvals are required, so the council cannot overrule the signer) |
| `review:split-at-limit` | council decides whether the remaining CHANGES findings block landing | same | same |
| `forge council <ticket>` (from `needs-owner`) | council runs at `signoff` | same | same |

The roster is chosen the same way for every trigger (7.3.2); the trigger only decides whether the council runs.

**Appeal.** `[council] appeal` (boolean, default `true` when a `[council]` table exists) means: whenever a signer
actually ran for the ticket in the current cycle and returned ESCALATE, the council is convened at `signoff` (event
`council.convened {trigger: "appeal"}`) before the ticket may go to `needs-owner`. "A signer ran" is read from the
record, not inferred from the mode: a `signer` attempt with `outcome = ok` in the current signoff step whose
`signoff.md` starts with `VERDICT: ESCALATE` (AF pr5:orchestrator.py:320-325). The default `replace-signer`
configuration therefore appeals every escalating signer on a ticket without a direct trigger (for example a low-risk
docs ticket, or a medium-risk ticket touching no trigger surface).
With `appeal = false` a signer ESCALATE goes to `needs-owner`, except on a directly triggered ticket in `after-signer`
mode, where the council after the signer is the mode's own definition. Rules that bound the appeal:

- At most one automatic council per ticket, cycle and head: a council outcome (including its ESCALATE) is final for
  that head and is never appealed again, and the signer is not re-run after the council. Only the owner's explicit
  `forge council <ticket>` from `needs-owner` can convene another one.
- The appeal runs inside the current cycle and does not consume one. Its outcomes follow 7.5: APPROVE → `land`;
  CHANGES → `implement`, which `Store.move()` caps by `max_cycles` (at the cap the ticket goes to `needs-owner` with
  the tally); ESCALATE, tie or no quorum → `needs-owner`.
- An appeal that cannot be convened (a required persona cannot be seated or the roster exceeds `max_seats`, 7.3, or
  over the cost cap, 7.6; `on_unaffordable = "signer"` does not apply because the signer already escalated) sends the
  ticket to `needs-owner` with reason `signer ESCALATE; appeal not convened: <reason>`.
- Every `needs-owner` note after an appeal carries both the signer's `Reason:` line and the council tally, so the
  owner reads one summary instead of two artifacts.
- A signer that is not independent of the implementer on a high-risk ticket is not an ESCALATE and is not appealed;
  it goes to `needs-owner` as today (AF pr5:orchestrator.py:313-326).

For `review:split-at-limit` the council prompt includes the CHANGES findings and asks whether they must be fixed
before landing. A CHANGES majority there cannot start a new cycle (none left); it becomes `needs-owner` with the tally.

### 7.5 Ballots, scoped veto, tally and outcomes

Seat artifact `council-<cycle>-<persona>.md` (agent-written, validated). Deciding personas are unique within a
roster, so the persona names a deciding seat. Advisory seats can share a persona with a deciding seat or with each
other, so they always carry their seat number: `council-<cycle>-advisory<k>-<persona>.md` (`k` = 1-3). The seat id
(`<persona>` or `advisory<k>`) is also the `council_seats.seat` value and is unique per council:

```
VERDICT: CHANGES persona=security-engineer scope=security
- services/api/runs.py: the list endpoint filters by run id but not tenant_id; one tenant can read another's runs.
```

```
VERDICT: ESCALATE persona=db-engineer scope=data
Reason: the migration rewrites every row of runs under an exclusive lock; production needs a batched backfill plan.
```

```
VERDICT: APPROVE persona=solution-architect
The handler keeps the existing service boundary; the contract change is versioned as v2.
```

Grammar (fits AF pr5:roles.py:36): `VERDICT: <WORD> persona=<name>`, plus `scope=<s>[,<s>...]` from the scope
vocabulary (7.3.1) on CHANGES and ESCALATE. Words: `APPROVE`, `CHANGES` (requires `scope=` and at least one `- `
finding line), `ESCALATE` (requires `scope=` and a `Reason:` line), `ABSTAIN`. `persona` must equal the seat's
canonical persona name; APPROVE and ABSTAIN take no `scope` (an APPROVE body may still note remarks, which are shown
but never counted). A body must follow the verdict line. Invalid or failed ballots are retried once (SPEC §4); a
second failure counts as `absent`.

**Scoped veto.** With `scoped_veto = true` (default) a CHANGES or ESCALATE ballot is an **in-scope veto** when its
`scope` intersects the persona's `veto_scope`: the security engineer blocking on `security`, the DB engineer on
`data`, the product owner on `acceptance` or `scope`. A ballot whose scopes all lie outside the persona's mandate (for
example `qa-lead` objecting with `scope=security`) is an **out-of-scope objection**: recorded as dissent, never a
veto; it counts as a CHANGES vote in the threshold (an out-of-scope ESCALATE is downgraded to CHANGES). One persona
therefore cannot block landing on a question it does not own, and cannot be outvoted on one it does. With
`scoped_veto = false` there are no vetoes: every ESCALATE counts as CHANGES and the threshold alone decides.

Tally (pure function, `council-<cycle>.md`, tool-written). The diagram's ticket, one in-scope security CHANGES:

```
VERDICT: CHANGES approve=3 changes=1 escalate=0 abstain=0 absent=0 vetoes=1 outofscope=0 quorum=2 seats=4 advisory=1 roster=sensitive,api-schema
```

The same ballots with the objection raised by `qa-lead` instead (out of its scope):

```
VERDICT: APPROVE approve=3 changes=1 escalate=0 abstain=0 absent=0 vetoes=0 outofscope=1 quorum=2 seats=4 advisory=1 roster=sensitive,api-schema
```

Let `V` = APPROVE + CHANGES + ESCALATE ballots (valid, non-abstaining) from deciding seats, with out-of-scope ESCALATEs
counted as CHANGES. `advisory` counts the advisory ballots, which are listed with their verdicts but never tallied
(7.2). Rules, in order:

1. Any **required** seat is absent or abstains, or `V < quorum` → **no quorum** → `needs-owner` (the reason names
   the missing persona).
2. An in-scope ESCALATE veto → **ESCALATE** → `needs-owner`.
3. An in-scope CHANGES veto → **CHANGES** → `implement` (next cycle, capped by `max_cycles` in `Store.move()`; at the
   cap → `needs-owner` with the tally).
4. Out-of-scope objections are dissent only; they take part in rules 5-7 as CHANGES votes, never as vetoes.
5. APPROVE / V ≥ `approve_threshold` → **APPROVE** → `land`, subject to the SPEC §5 floor (7.3.4) and, in
   `in-addition` mode and for template `signoff = "signer+council"` tickets, only if the signer also approved.
6. CHANGES / V ≥ `approve_threshold` → **CHANGES** → `implement` (capped as in rule 3).
7. Otherwise **tie** → `tie = "escalate"`: `needs-owner`; `tie = "changes"`: as rule 6 while cycles remain.
   Advisory seats are never counted in any rule.

The threshold is a fraction, not a float: `approve_threshold = "2/3"` (the default) and the tally compares integers,
`approve * 3 >= 2 * V`. A decimal such as `0.67` would reject a 2-of-3 vote (0.666... < 0.67), so config validation
(P0.1) accepts only `"n/d"` strings. The tally takes the seat facts (persona, veto scope, required, advisory,
SPEC-independent) as inputs, so it stays a pure function of the recorded ballots.

Worked examples with `quorum = 2`, `approve_threshold = "2/3"`, `scoped_veto = true` (every seat required unless
noted):

| Seats | Ballots | Outcome |
|---|---|---|
| 3 | 3 APPROVE | APPROVE |
| 3 | 2 APPROVE, 1 out-of-scope CHANGES | APPROVE, one dissent recorded |
| 3 | 2 APPROVE, 1 in-scope CHANGES | CHANGES (veto) |
| 3 | 2 APPROVE, 1 in-scope ESCALATE | ESCALATE (veto) |
| 3 | 1 in-scope CHANGES, 1 in-scope ESCALATE, 1 APPROVE | ESCALATE (rule 2 before rule 3) |
| 3 | 1 APPROVE, 2 out-of-scope CHANGES | CHANGES |
| 3 (one optional) | 1 APPROVE, 1 out-of-scope CHANGES, optional seat absent | tie → `tie` rule |
| 3 | 2 APPROVE, 1 required seat absent | no quorum |
| 4 (diagram) | 3 APPROVE, `security-engineer` CHANGES `scope=security` | CHANGES (in-scope veto) |
| 4 (diagram) | 3 APPROVE, `qa-lead` ESCALATE `scope=security` | APPROVE; `qa-lead` dissent, out-of-scope, downgraded |
| 4 (high risk, `replace-signer`) | 4 APPROVE, every seat on the implementer's runtime and model (`allow_implementer_model = true`) | `needs-owner`: no SPEC §5-independent approval |

**Dissent.** Every ballot that differs from the outcome, and every downgraded veto, is listed in `council-<cycle>.md`
with persona, member, runtime/model/profile, scope, `in-scope veto` or `out-of-scope` and its first finding or reason
line; events `council.ballot` (one
per seat) and `council.result {outcome, tally, dissent:[persona...]}`. With `post_dissent = true` the summary is posted
as a PR comment.

**Round 2 (optional).** Seats receive the round-1 ballots labelled by persona, without member names, inside a data
block, and vote again; only round-2 ballots are tallied. With `[prompts] layout = "shared-prefix"` (W8, 7.3.3) each
round-1 ballot is reduced to a summary: its verdict line (verdict, persona, scope) and at most five points (the
`Reason:` line and the `- ` findings first, each cut at 300 characters), and the text sits in the shared pack of every
round-2 seat. The implementer of a next cycle still reads the full ballots. Round-2 names keep the round-1 seat id:
`council-<cycle>-r2-<persona>.md` for deciding seats and `council-<cycle>-r2-advisory<k>-<persona>.md` for advisory
seats, so no two seats ever write the same path. This is the Agent Factory
counterpart of the opinions → critiques stages in Mahmoud OS, at twice the cost, so it is off by default.

### 7.6 Cost cap

The roster's size is bounded by money as well as by `max_seats`. Estimate rule:

- Per seat: `e(member)` = the median `cost_usd` of that member's last five or more priced `council` attempts, else
  `[budget] reserve_per_attempt_usd`.
- Estimate = `rounds × Σ e(member)` over the deciding and advisory seats, plus one `e` for the router pick when
  `pick = "agent"` will run.
- Limit = the smallest of `[council] max_usd`, the ticket's remaining USD budget, the run's and the day's remaining
  USD (6.7).
- Over the limit → drop advisory seats (last first), then label seats (7.3.2 step 7, last first), then optional
  seats (last first), recomputing after each drop (event `council.trimmed {dropped, estimate, limit}`). Required
  seats are never dropped, and trimming stops before the deciding seats fall below `quorum`: a roster that cannot
  keep a quorum within the limit is unaffordable, so no ballot is paid for a vote that cannot decide. Still over →
  not convened:
  `on_unaffordable = "escalate"` → `needs-owner`; `"signer"` → the plain signer runs instead (only when the signer
  satisfies 5.5, and never for `signer+council` tickets or appeals).

Each seat attempt still passes the 6.7 preflight, including the attempt meter; a seat refused there is `absent`.
Example with the default `reserve_per_attempt_usd = 0.25` and no price history: the diagram's ticket (`sensitive` +
`api-schema`) has 4 required seats + 1 advisory = $1.25 ≤ $1.50 → convened; with $1.10 left on the ticket the advisory seat is dropped ($1.00) → convened;
with $0.90 left, the required seats alone cost $1.00 → not convened. A `sensitive`-only security ticket (1 required +
2 fill-up seats, $0.75) with $0.30 left could keep only one seat, below `quorum = 2` → not convened, nothing spent. Mahmoud OS bounds council calls the same way, "at
most one opinion and one critique per seat, plus one synthesis" (MOS workspace/schemas.py:132-134).

### 7.7 Interactions

| With | Behaviour |
|---|---|
| Reviewers | Unchanged; council never replaces the review panel, only signoff or a split at the limit. Personas complement reviewers: `reviewer-security` checks the diff, the `security-engineer` seat decides whether it may land. |
| Signer rule | `replace-signer` satisfies SPEC §5 through the 7.3.4 floor; signer diversity (5.5) is unchanged for the signer itself. |
| JEV | The route's template name feeds roster `routes`; the `council` task weight applies to every deciding seat; templates choose whether a council runs (`signoff`), never which personas sit. |
| Skills | Per seat: the persona's `skills` are pinned and its name and mandate join the skill query (8.4). |
| Landing gate | APPROVE moves to `land`; all SPEC §7 conditions still apply on the current head. A council approval is tied to the head it reviewed (`council.result.head`); if `land` pushes a new head after a base sync, the council does not re-run (verify and checks gate the sync), matching today's signer behaviour. |
| `max_cycles` | Council CHANGES is a normal return to implement. An appeal does not consume a cycle; its CHANGES is capped like any other return. |
| WAIT / `needs-owner` | Group WAIT applies to seats; tie, no quorum, veto, unseatable required persona, oversized roster and unaffordable go to `needs-owner` with the roster and tally attached. |

### 7.8 Security

- Seats are read-only (`capability = read-only`, snapshot enforced). A seat that modifies the worktree is a violation
  and the council is not convened again for that head (`needs-owner`).
- Persona prompts are instructions only because they come from package data or the base branch (7.3.1); a ticket
  branch cannot add, edit or select a persona. Request text, artifacts, the diff and round-1 ballots reach seats only
  inside nonce data blocks.
- A seat cannot introduce new candidates: verdict words, `persona` and `scope` values are fixed vocabularies; findings
  are text only. The roster picker can only choose among computed optional personas.
- The scoped veto limits what one manipulated or confused seat can do: outside its mandate it can only add a CHANGES
  vote. Inside its mandate a veto can only send the ticket back to `implement` or to the owner, never to `land`.
- Same-model seats can be swayed together by one prompt injection in the diff. Mitigations: the decisive-seat guard
  and SPEC §5 floor (7.3.4), the unchanged review panel, `require_distinct_providers` for owners who want vendor
  diversity, and data blocks for all ticket text.
- Cost is bounded by 7.6 and by the ticket, run and day budgets.

### 7.9 Data model, observability, CLI

- Table `council_seats(id, ticket_id, cycle, round, seat, persona, mandate, persona_source, persona_sha256,
  veto_scope, required, decisive, advisory, independent, member, runtime, model, profile, attempt_id, verdict, scope, veto,
  outcome, head_sha, created_at)`. `mandate` is the persona's one-line mandate at vote time, `veto_scope` and `scope`
  are comma lists, `independent` records the SPEC §5 test, `veto` is `in-scope | out-of-scope | none`. It replaces the
  previous revision's `council_votes` table (never shipped).
- Artifacts: `council-<cycle>-roster.md` (tool-written roster decision), `council-<cycle>-<persona>.md`,
  `council-<cycle>-advisory<k>-<persona>.md`, `council-<cycle>-r2-<persona>.md`,
  `council-<cycle>-r2-advisory<k>-<persona>.md`, `council-<cycle>.md` (tally). Seat ids are unique per council, so
  every seat and round has its own path.
- Events: `council.roster {rosters, required, optional, picked, label_seats, decisive, source}`, `council.convened {trigger, mode,
  roster, seats, estimate}`, `council.seat {persona, member, decisive, skipped}`, `council.trimmed`,
  `council.ballot {persona, verdict, scope, veto, advisory}`, `council.result {outcome, tally, dissent, head}`,
  `council.skipped {reason}`.
- Board: council card per ticket: the rosters and the rule key that fired; a seat grid with persona title, member
  (runtime/model/profile), required and decisive markers, verdict, scope, veto (`in-scope` or `out-of-scope`), advisory
  marker; the
  outcome; the dissent list; estimated and actual cost.
- CLI: `forge council <ticket>` (show tallies; from `needs-owner` it moves the ticket to `signoff` with a forced
  council), `forge council <ticket> --json`, `forge council personas` (resolved library with source and SHA-256),
  `forge council roster <ticket>` (dry run of 7.3.2 and 7.6 for the current head, no model calls).

Implementation decisions (P4.5-P4.9, `ext/council_run.py`):

- Sittings. A council for one cycle is a sitting; a sitting is final for its head. Only the owner's
  `forge council <ticket>` (event `council.requested {trigger, cycle}`) starts another one in the same cycle. Sitting
  k > 1 uses seat ids `s<k>-<seat>` and artifacts `council-<cycle>-s<k>-...`, so earlier ballots stay on disk and in
  `council_seats`. Each `council.roster` and `council.result` event records the request it was convened for
  (`trigger, mode, spec_floor, signer_fallback, appeal`), so a resumed sitting keeps its original trigger and mode even
  after a config edit. A sitting counts only while the gates it answered stand: a `forge reroute` that reopens the
  gates (a second move into `review` in the same cycle) voids every earlier sitting of the cycle, and the next one is
  numbered after them, so its seat ids and artifacts are new.
- Crash safety. Order: roster (event, J9 `council-roster` decision, roster artifact), then `council.convened`, then
  one `council_seats` row per ballot as each seat finishes, then the tally. A restart replays the recorded rows and asks
  only the seats that have none. A signer verdict recorded since the ticket entered `signoff` is reused: the signer
  is never re-run.
- The split panel at the cycle limit moves `review -> signoff` with a pending `council.requested`; it keeps the
  existing transition table (no council phase or move).
- Seat prompts: the persona section comes from the snapshotted library. With `persona-first` it sits after the role
  template and before the skills and every data block; with `shared-prefix` (W8) it follows the shared ticket pack,
  the role line and the role template (7.3.3). Skill search adds the persona's name and mandate to the trusted query.
  A seat's group is its own tier-eligible members in order, so an infra failure falls back to the next one. With
  `require_distinct_providers = true` a seat has no fallback (another member could share a provider with another
  seat): an infra failure leaves it absent. Independence (SPEC section 5) compares the identities that actually ran:
  the model recorded at attempt start, else the one reported in usage, for both the seat and the implementer.
- `on_unaffordable = "signer"` applies only to `replace-signer` councils that the rules route to; an unaffordable appeal
  or split panel goes to the owner.
- `forge council replay <ticket>` re-tallies every recorded sitting from its `council_seats` rows with the recorded
  rule and reports any outcome that differs; `forge council <ticket>`, `roster` and `replay` make no model calls
  and write nothing.
- `forge doctor` lists the resolved persona library (source, SHA-256) and warns when a decisive persona has no
  member that passes the independence guard on a high-risk ticket.

---

## 8. Skill search

### 8.1 Concept

Agent Factory indexes `SKILL.md` files from configured directories, ranks them against each role's view of a ticket,
and delivers the top few to the agent. Ranking is deterministic (keywords, frontmatter, config mappings); an optional
agent re-rank can only reorder or subset the deterministic candidates. Every attempt records the exact skills (name,
source, content hash) it received.

Mahmoud OS stores skills as project-scoped catalog rows with `name`, `description` and a free-form `config` JSON, and
exposes list/get/create/update/delete only (MOS catalog/models.py:39-61, catalog/routes.py:143-194); there is no search
endpoint and no skill body field. The built-in index therefore does its own search, and the connector (section 9.4)
adds Mahmoud OS skills as one more source.

### 8.2 Sources

| Source id | Default path | Default trust | Observed on the owner's host (2026-11-18) |
|---|---|---|---|
| `project` | `<repo>/.forge/skills/` | reference | n/a |
| `project-claude` | `<repo>/.claude/skills/` | instructions | n/a |
| `claude` | `~/.claude/skills/` | instructions | 39 entries |
| `agents` | `~/.agents/skills/` | reference | 67 entries |
| `hermes` | `$HERMES_HOME/skills` or `%LOCALAPPDATA%/hermes/skills` (nested category folders) | instructions | 47 top-level entries |
| `codex` | `~/.codex/skills/` | reference | present, empty |
| `opencode` | `~/.config/opencode/skill/` | reference | 1 entry |
| `mahmoud-os` | connector (9.4) | reference | n/a |

`instructions` skills go into the instruction part of the prompt; `reference` skills go inside a data block labelled
as reference material (they may come from third-party installs). Defaults follow P3: only `project-claude`, `claude`
and `hermes` are instructions; every other source is reference. The owner can change trust per source.

```toml
[skills]
enabled = true
sources = ["project", "project-claude", "claude", "hermes", "agents"]
max_per_role = 3                 # templates may override with skills_max
max_chars = 24000                # total characters of skill text per prompt
max_chars_per_skill = 8000
rerank = false                   # optional skill-ranker agent
lock = false                     # require .forge/skills.lock hashes

[skills.source.agents]
trust = "reference"

[skills.source.custom-team]
path = "D:/team-skills"
trust = "instructions"             # owner override of the reference default

[skills.pin]
implementer = ["test-driven-development"]
reviewer-security = ["security-review"]

[skills.deny]
names = ["ascii-art", "songwriting-and-ai-music"]

[skills.map]                      # deterministic boosts without editing third-party skills
surface.security = ["security-review", "gha-security-review"]
type.docs = ["humanizer"]
role.reviewer-tests = ["test-coverage"]
```

### 8.3 Index

`forge skills index` (also lazily at `forge run` preflight when any source directory's tree mtime changed) walks each
source, reads every `SKILL.md` up to 256 KiB, and stores a row in `skills_index(name, source, path, description, tags,
related, sha256, size, mtime, indexed_at)`. A restricted frontmatter reader (standard library only) accepts the subset
these files use: top-level `key: value` scalars, inline lists `[a, b]`, and `metadata.<tool>.tags` /
`related_skills`; anything else is ignored. Files outside the source root (symlinks), binary files and files without
a `name` are skipped with a doctor warning. Duplicate names resolve by the order in `sources`; shadowed copies are
recorded (`shadowed_by`).

### 8.4 Deterministic ranking

Query per (ticket, role, cycle): role name; ticket title; risk, surfaces, type, size; the triage summary and plan
acceptance criteria (agent-written by read-only roles); and the request body (untrusted, capped).

Score for skill `s` (integers, so ties are exact):

- +100 if pinned for the role; excluded entirely if denied or not in the role's `allow` list (when set).
- +40 per `[skills.map]` hit (`surface.*`, `type.*`, `role.*`, `risk.*`).
- +8 × IDF-weighted overlap of query tokens with `s.name` tokens; +3 with tags; +1 with description tokens.
- Request-body tokens contribute at most 10 points per skill in total, so a request that says "use skill X" cannot
  outrank map or pin decisions.

Order by score, then name. Keep the top `max_per_role` with score ≥ `[skills] min_score` (default 10). Tokenisation is
lower-case alphanumeric words of length ≥ 3 minus a fixed stop-word list.

Optional re-rank (off by default; under D7 it is the `llm` fallback of the JEV `skills` decision, 6.9.4, used only
when `rerank = true` and no candidate reaches `min_score`): read-only role `skill-ranker` sees the top `2 × max_per_role` candidates as `name: description`
lines (never bodies) and returns `VERDICT: SKILLS picks=security-review,test-driven-development` or
`VERDICT: SKILLS picks=none`. Picks outside the candidate list make the artifact invalid; the deterministic order is
used. Pins are always kept.

### 8.5 Delivery per runtime

Default for every runtime is **prompt include**: a `## Skills` section placed after the role template and before the
ticket data. Each skill body is truncated to `max_chars_per_skill` and the total to `max_chars`; reference skills are
wrapped in `data_block("SKILL", ...)` (AF pr5:roles.py:202-205).

Native mechanisms: `docs/RUNTIMES-facts.md` (PR #5) records no skill facts, so the table below comes from each CLI's
`--help`, read on this host on 2026-11-18 at the same versions as AF pr5:docs/RUNTIMES-facts.md:11-16. None of these
is yet exercised through an adapter; each must be verified with a real headless call and recorded in
`docs/RUNTIMES-facts.md` before it is enabled (task S3). Done on 2026-11-19: both mechanisms were verified with real
calls (Hermes also exits 1 on an unknown skill name, so `--skills` carries only default-home Hermes skills and never
runs with a profile) and both stay opt-in (`native_skills`, `exclusive_skills`).

| Runtime | Native mechanism seen in `--help` | Read-only role | Write role (implementer) |
|---|---|---|---|
| Claude Code 2.1.302 | Skills resolve via `/skill-name`; `--disable-slash-commands` "Disable all skills" | prompt include (the read-only adapter allows only `--tools Read,Grep,Glob`, so the Skill tool is unavailable, AF pr5:docs/RUNTIMES-facts.md:31-35) | prompt include; optional `[runtimes.claude] exclusive_skills = true` adds `--disable-slash-commands` so only forge-selected skills apply (default off until verified, P2) |
| Codex CLI 0.163.0 | no skill flag in `codex exec --help` | prompt include | prompt include |
| Hermes v0.23.0 | `-s/--skills SKILLS` "Preload one or more skills" (top level and `chat`) | `--skills` for skills whose source is `hermes`, prompt include for the rest | same |
| OpenCode 1.19.6 | no skill flag in `opencode run --help`; `-f/--file` attaches files | prompt include | prompt include |
| `command` | none | prompt include; optional `{skills_file}` placeholder | same |

Skills are never copied into the worktree or the project checkout: a new file there would change `git status` and fail
the read-only snapshot check (SPEC §5), and would leak into commits for the implementer.

### 8.6 Recording, interactions, security, observability, CLI

- Table `attempt_skills(attempt_id, name, source, sha256, delivery, rank, score)`; artifact
  `skills-<role>-<cycle>.md` (tool-written: chosen skills, scores, the rule that selected each); event
  `skills.selected`.
- Roles: read-only roles get skills too; capability unchanged. Panel, signer, landing, `max_cycles`, WAIT: unaffected.
- JEV: `skills_max` per template. Council seats: the persona's `skills` are pinned and its name and mandate join the
  query, so each seat gets the skills of its perspective (7.3.3).
- Security: skill text is owner-installed but may be third-party; trust levels decide instruction vs data placement;
  `deny` and per-role `allow` lists; size caps; optional `.forge/skills.lock` (`forge skills lock`) pins
  `name → sha256` and excludes (with a doctor warning) any skill whose content changed since locking; request text
  weight cap (8.4).
- Board: per attempt the skill chips; per skill the attempts and verdict mix (descriptive only, no causal claim).
- CLI: `forge skills index`, `forge skills search "<text>" [--role R] [--ticket T]` (shows scores and reasons),
  `forge skills show <ticket>`, `forge skills lock`.

---

## 9. Optional Mahmoud OS connector

### 9.1 Interfaces with built-in defaults

The extension points are `typing.Protocol`s in `agent_factory/ext/protocols.py`. Built-ins implement every one;
connectors may provide alternatives for some.

```python
class Router(Protocol):
    def route(self, facts: TicketFacts, templates: Sequence[Template]) -> RouteDecision | None: ...


class SkillSource(Protocol):
    name: str

    def list_skills(self) -> Sequence[SkillRecord]: ...  # name, description, body | None, sha256


class MemberDirectory(Protocol):
    def members(self, group: str) -> Sequence[Member] | None: ...


class BudgetLedger(Protocol):
    def reserve(self, ticket_id: str, usd: float) -> str | None: ...  # reservation id
    def release(self, reservation_id: str) -> None: ...


class Mirror(Protocol):
    def council(self, ticket: Ticket, result: CouncilOutcome, ballots: Sequence[Ballot]) -> None: ...
    def escalation(self, ticket: Ticket, reason: str) -> str | None: ...  # external decision id
    def decision(self, decision_id: str) -> Literal["approved", "denied", "pending"] | None: ...
```

`None` always means "no answer, use the built-in". Built-ins: `RuleRouter` (6.4), `DirectorySkillSource` per source
(8.2), `ConfigMemberDirectory` (5.2), `LocalBudget` (6.7, reservations are in-memory preflight only), `NullMirror`.
The council itself, the tally and every phase decision stay built-in; no connector can replace them.

### 9.2 Config, auth and failure behaviour

```toml
[connectors.mahmoud-os]
enabled = false
base_url = "https://mos.example.internal:8100"
token_env = "FORGE_MOS_TOKEN"       # scoped, expiring service token (D2); read per call, never stored
token_keyring = "agent-factory"      # optional: keyring service read when the variable is empty (needs `keyring`)
project_id = "00000000-0000-0000-0000-000000000000"
timeout_seconds = 10
use = ["jev", "skills", "council-mirror", "escalations", "allowance"]
send_body = false                    # never send ticket bodies unless set
accept_decisions = true              # P5: approve/deny in Mahmoud OS acts only while this connector is enabled

[connectors.mahmoud-os.jev]
workflow_template = { "release-notes" = "lean", "security-change" = "critical" }

[connectors.mahmoud-os.allowance]
ledger_id = "00000000-0000-0000-0000-000000000000"
units_per_usd = 100
```

- **Auth.** Mahmoud OS accepts `Authorization: Bearer <token>` verified as a Clerk JWT; the `x-user-id` header is a
  development-only escape hatch (MOS auth.py:108-123; dependency `current_user_id`, MOS authz.py:181). The connector
  sends the bearer token from `token_env`; it never writes it to config, the database, artifacts or logs (the HTTP log
  line records method, path and status only). No service-token mechanism exists in Mahmoud OS today (section 12).
  Owner decision D2: Mahmoud OS will add a scoped, expiring service token in a separate Mahmoud OS task, and Phase 5
  depends on that task. The connector reads the token from `token_env` on every call, so a rotated token needs no
  restart; an expired or revoked token returns 401, which opens the circuit (below) and the run continues on the
  built-ins. `x-user-id` is not supported.
- **Transport.** `urllib.request` with a timeout, JSON in and out, HTTPS recommended; no new dependency.
- **Failure.** Any exception, non-2xx status, timeout or response that fails schema checks → the built-in
  implementation is used for that call and event `connector.fallback {use, reason}` is written. After 3 consecutive
  failures the connector is disabled for the rest of the run (circuit open). A 401/403 opens the circuit immediately.
  A ticket never waits on, and never goes to `needs-owner` because of, the connector.
- **Validation.** Connector answers pass through the same checks as built-in ones: the built-in route is always
  computed first, and a connector route is accepted only when it names a local template that equals that route or is
  stricter than it (lower `order`), and is then applied as `join(built-in, connector)` (6.6), so the connector can
  never remove a council, reviewers, a model tier or the safety override of
  6.4; skills join the index and are ranked locally; a mirrored decision is only
  acted on when the connector is enabled with `escalations` in `use`, `accept_decisions = true` (P5), and the ticket is
  still in `needs-owner` with the same `resume_phase`. A disabled connector never resumes or declines a ticket.

### 9.3 JEV adapter (Router)

1. `POST /api/v1/bridge/requests` with `{source: "agent-factory", correlation_id: <ticket id>, raw_input: <title +
   facts line>, request_metadata: {risk, surfaces, type, size, labels}}` (route MOS bridge/routes.py:106-127; schema
   MOS bridge/schemas.py:10-21). The body is included only with `send_body = true`, because the Mahmoud OS LLM fallback
   puts `raw_input` directly into its model prompt (MOS bridge/classifier.py:125-131).
2. `POST /api/v1/bridge/{id}/classify` (MOS bridge/routes.py:155-210) returns `tier` (`automated | assisted | human`,
   MOS bridge/classifier.py:14-16), `planned_workflow_id` (a workflow **version** id, MOS bridge/routes.py:180-191) and
   `explanation`.
3. Mapping: the classify response is the stored request itself, so its `explanation` carries the matched workflow as
   `'<name>-v<n>'` for an `automated` keyword match (MOS bridge/classifier.py:95-100, bridge/routes.py:202-210);
   `workflow_template` maps that name (or the `planned_workflow_id`) to a local template. The mapped template replaces
   the built-in route only if it is the same or stricter (9.2); otherwise, and for `assisted` and `human`, the built-in
   route stands. The route source is `mahmoud-os` only when the connector's template was used.

### 9.4 Skills adapter (SkillSource)

`GET /api/v1/skills?project_id=<uuid>` (MOS catalog/routes.py:156-163; read schema MOS catalog/schemas.py:35-46) →
records with `name`, `description`, `config`. The skill body is taken from `config.body` when it is a string, else the
skill is description-only (its description is then also its delivered body). Source id `mahmoud-os`, trust `reference` by default.

### 9.5 Council and escalation mirror (Mirror)

- Council: `POST /api/v1/councils` with `mode = "perspectives"`, one seat per persona (seat `id` `s1`, `s2`, ...,
  `label` = persona title, `model` = the member's `runtime:model[:profile]`) and no `model_routes`. Persona seats may
  share a model route (D6), and only `models` mode requires distinct routes and one seat per route; `perspectives` has
  no such rule and allows up to 12 seats, enough for `max_seats` 7 plus 3 advisory (MOS workspace/schemas.py:13,
  59-68, 77-97; route MOS workspace/routes.py:139-163).
  Then `PATCH /api/v1/councils/{id}` with seats carrying `status = "opinion"`, `opinion` = ballot (truncated to 4000
  characters), then `stage = "synthesis"` with `synthesis` = the tally text, then `stage = "complete"` (forward-only
  stages, MOS workspace/routes.py:189-236; `action` is required, MOS workspace/schemas.py:107). Mirroring is
  write-only: Agent Factory never reads a council outcome back.
- Escalations: on `needs-owner`, `POST /api/v1/governance/decisions` with `name = "<ticket id>: <title>"`, `action =
  "forge:needs-owner"`, `scope = <reason>`, `details = {ticket, phase, resume_phase, pr}` (string values; MOS
  governance/schemas.py:25-30, 79-83; route MOS governance/routes.py:58). With `accept_decisions = true`, the
  connector polls `GET /api/v1/governance/decisions/{id}` (MOS governance/routes.py:68) at the start of each `forge run`
  iteration; `approved` → the same effect as `forge retry` (resume the recorded phase), `denied` → `forge decline`,
  each logged as `owner.remote-decision`. Decision states come from the Mahmoud OS lifecycle `pending → approved |
  denied | revoked` (MOS governance/service.py:45-60).

### 9.6 Allowance adapter (BudgetLedger) and groups

- `POST /api/v1/allowance/ledgers/{id}/reserve` with integer `units` (MOS allowance/routes.py:156-185; 422
  "Insufficient allowance" maps to "budget exhausted" for that ticket) and `POST /api/v1/allowance/reservations/{id}/release`
  at a terminal state (MOS allowance/routes.py:188-208). Ledgers are `user` or `project` scoped (MOS
  allowance/routes.py:28-66). There is no HTTP endpoint to consume a reservation (consumption is internal,
  MOS allowance/service.py:126), so the adapter can hold and release Mahmoud OS budget but not settle actual spend;
  local meters (6.7) remain authoritative.
- Groups: Mahmoud OS has no groups or teams API (section 12). `MemberDirectory` has no Mahmoud OS adapter in this plan.
  A later adapter could read project agents (`GET /api/v1/agents?project_id=`, MOS catalog/routes.py:102-109) by a
  `config.forge_group` convention if the owner later wants it; P4 keeps groups local to forge.

### 9.7 Data flows

| Direction | Data | When |
|---|---|---|
| AF → MOS | ticket id, title, facts (risk, surfaces, type, size, labels) | routing |
| AF → MOS | council seats (persona titles, runtime:model[:profile]), ballots (≤ 4000 chars each), tally | after a council |
| AF → MOS | escalation reason, ticket id, phase, PR number | on `needs-owner` |
| AF → MOS | reservation units | routing; release at terminal |
| MOS → AF | tier, planned workflow version id, explanation | routing |
| MOS → AF | skills (name, description, optional body) | index refresh |
| MOS → AF | decision status | only with `accept_decisions = true` |
| never | tokens, diffs, ticket bodies (unless `send_body`), logs, credentials | — |

### 9.8 As built (Phase 5, 2026-11-19)

Code: `connectors/__init__.py` (`load`, `forge connector`), `connectors/base.py` (HTTP client, token, circuit,
outbox), `connectors/mahmoud_os.py` (the five uses and `OPERATIONS`, the list of every Mahmoud OS call). Decisions
made while building, all within 9.2-9.7:

- **Token.** Read per call from `token_env`, else from `keyring.get_password(token_keyring, token_env)` when
  `token_keyring` is set and the optional `keyring` package is installed. The D2 service token does not exist in
  Mahmoud OS yet (checked at `6cdf8e8`: `auth.py` still accepts only Clerk JWTs and the development `x-user-id`), so
  today the connector works with a Clerk session token, which expires within minutes; a 401 then opens the circuit
  as designed. No redirect is followed (urllib would forward the `Authorization` header to the new host); every error
  text is redacted before it reaches an event; `base_url` must be http(s) without credentials or a query.
- **Fail closed.** A connector route is accepted only by the order check of 9.2, recorded as `route.connector
  {template, builtin, accepted}`, and joined (`ext/jev.py` `connector_route`); a mapped template is used only for
  `tier = "automated"`. An accepted route keeps the built-in template as its `floor`, with one upgrade cursor per
  chain (`floor = {template, mapped}`): J4 walks both chains from their cursors (hops recorded with `chain =
  "mapped"` or `"built-in"`) and the ticket ends on the strictest template with everything joined, so a mapping can
  never skip an upgrade either route would have made, in any cycle. A remote decision acts only when `escalations` is in `use`, `accept_decisions = true`, and the
  ticket is still in the same needs-owner entry (the move event that entered it, not a timestamp) with the same
  `resume_phase`; anything malformed is no decision. No decision status is read without `accept_decisions`. A queued
  escalation whose ticket left that needs-owner entry before delivery is dropped, and an enabled connector needs the
  Mahmoud OS project UUID as `project_id`.
- **Offline-safe writes.** Escalations, council mirrors and allowance releases go through an outbox kept as
  append-only events (`connector.queued`, `.progress`, `.delivered`, `.failed`, `.abandoned`), flushed between run
  iterations. Retryable failures (connection refused, 429, 503) stay queued for at most 5 counted failures; an
  auth failure defers without counting; a create whose outcome is unknown (timeout after sending, 500, a gateway's 502 or 504) is
  abandoned, never repeated, because Mahmoud OS has no idempotency key on these routes. Council PATCH steps and
  releases are idempotent (409 and 404 count as done), and a mirror resumes after its last accepted step.
- **When.** Each `forge run` iteration starts with one pass: queue an escalation for every needs-owner entry that has
  none, queue a release for every landed or declined ticket that holds a reservation, flush, then poll decisions;
  `forge run --once` makes the pass again after its step, and applying a denial releases at once, so a run never
  exits holding what it finished. `forge connector sync` runs the same pass outside a run, holding the run lock. Skills are
  synced into `.forge/state/connectors/mahmoud-os/skills/` before the index rescan; the `mahmoud-os` source reads
  that copy only while the connector is enabled with `skills` in `use` (list `mahmoud-os` in `[skills] sources`), and
  a failed sync empties it. The reservation is taken when triage accepts the ticket, for the route's `budget.usd`
  (or `[budget] ticket_usd`) times `units_per_usd` (default 100); a 422 with Mahmoud OS's "Insufficient allowance" detail sends the
  ticket to `needs-owner` as budget exhausted (a 422 validation error is a connector failure; `ledger_id`, like
  `project_id`, must be a UUID). Each reservation carries a fresh `invocation_id`. Mahmoud OS has no route to list or look up
  reservations, so one whose answer was lost (timeout, other 5xx) cannot be released automatically: it is recorded
  as `connector.allowance-unknown {ledger_id, units, invocation_id}`, listed by `forge connector status` and counted
  on the board, for the owner to release in Mahmoud OS; the ticket continues on the local meters.
- **Council mirror.** `MahmoudOS.mirror_council(store, ticket, outcome, ballots, key)` queues the 9.5 sequence (at most
  12 seats, ballots carry `Ballot.text`). The council step (`Orchestrator.sit`) calls it after every fresh decided
  sitting with each seat's last-round ballot artifact and `runtime:model[:profile]`; the next pass delivers it.
- **Contract.** `tests/fixtures/mahmoud_os/openapi.json` vendors exactly the `OPERATIONS` and their schemas from
  Mahmoud OS `6cdf8e8` (`python scripts/refresh_mos_openapi.py --mos-repo <checkout>` or `--source <file|url>`;
  `--check` reports drift). The stub API in `tests/fixtures/mos_stub.py` validates every request and response against
  it, and the contract tests check every request body the connector builds. CI makes no live call;
  `scripts/mos_live_smoke.py` is an opt-in read-only smoke test (`FORGE_MOS_SMOKE_URL`, `FORGE_MOS_TOKEN`, optional
  `FORGE_MOS_PROJECT_ID`) that validates live responses against the same subset.
- **CLI, doctor, board.** `forge connector test [--json]` probes health, the project, the workflows (and that every
  mapped workflow name exists), skills and the ledger, read-only; `forge connector status [--json]`; `forge connector
  sync`. Doctor warns, never fails (no token, plain http to another host, keyring missing, `skills` without the
  source, `allowance` without `ledger_id`, a mapping while JEV is off). The board has a connector panel (fallbacks per
  use, circuit, outbox, accepted and ignored routes, remote decisions).

---

## 10. Component layout

<!-- factory-diagram:component-layout:start -->
```mermaid
flowchart LR
    subgraph core["core and runtime (existing)"]
        CLI[cli] --> ORCH[orchestrator]
        ORCH --> AGENT["agent.run_role"]
        AGENT --> ROLES[roles]
        AGENT --> RT[runtimes/*]
        ORCH --> STATE[(state / forge.db)]
        ORCH --> LAND[land]
    end
    subgraph ext["agent_factory.ext (new)"]
        PROTO[protocols]
        GROUPS["groups: select, health, diversity"]
        SKILLS["skills: index, rank, deliver"]
        JEV["jev: facts, route + tier, upgrade"]
        BUDGET["budget: meters, preflight"]
        P4_1["council: persona library (P4.1)"]
        P4_2["council: rosters by topic (P4.2)"]
        P4_3["council: seats + independence guard (P4.3)"]
        P4_4["council: scoped tally (P4.4)"]
    end
    subgraph conn["agent_factory.connectors (optional)"]
        MOS[mahmoud_os adapter]
    end
    ORCH --> JEV
    ORCH --> P4_2
    AGENT --> GROUPS
    AGENT --> SKILLS
    AGENT --> BUDGET
    ROLES --> SKILLS
    P4_2 --> P4_1
    P4_2 --> P4_3
    P4_3 --> AGENT
    P4_3 --> GROUPS
    P4_3 --> SKILLS
    P4_3 --> P4_4
    JEV --> PROTO
    SKILLS --> PROTO
    BUDGET --> PROTO
    P4_4 --> PROTO
    MOS -. implements .-> PROTO
    MOS -.->|HTTPS + token from env| MOSAPI[(Mahmoud OS API)]
    GROUPS --> STATE
    SKILLS --> STATE
    P4_4 --> STATE
    BOARD[board] -. read only .-> STATE
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class AGENT,BOARD,BUDGET,CLI,GROUPS,JEV,LAND,MOS,ORCH,P4_1,P4_2,P4_3,P4_4,PROTO,ROLES,RT,SKILLS,STATE available
    %% factory-status:end
```

<sub>Live status from [factory-status.toml](../assets/factory-status.toml): green = available on main · amber = built, in an open PR · blue = partly built · grey dashed = designed, not built yet. Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>
<!-- factory-diagram:component-layout:end -->

Only `ext/*` and `connectors/*` are new packages. `connectors/mahmoud_os.py` is imported lazily, only when
`[connectors.mahmoud-os] enabled = true`; nothing in `ext/*` imports it.

---

## 11. Phased plan

Phase order follows the owner's instruction: interfaces and config first, then groups, skill search, JEV, council,
and the Mahmoud OS connector last. Each phase is one PR (two for phase 4 if it exceeds about 1000 lines), lands only
after #2, #3 and #5 are merged, and ships tests in `tests/ext/` using the existing fixtures (real git repo with bare
origin, fake `gh`, fake agent CLIs; no mocking of SQLite or git, SPEC §12). The same plan is archived in
[plans/council-skills-groups-jev-plan.md](../../plans/council-skills-groups-jev-plan.md).

### Phase 0: interfaces and config schema (6 tasks)

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| P0.1 | Config schema for `groups`, `group_policy`, `skills`, `jev`, `council`, `budget`, `connectors`; `roles.<role>.group` | `config.py`, `tests/core/test_config_ext.py` | PR #3 | Every TOML block in this document parses; each unknown key raises `ConfigError` naming the key; a config without the new tables yields the same `Config` as today; fraction thresholds (`"2/3"`) parse exactly; `[council] appeal` defaults to `true`; `signer:escalate` in `triggers` raises `ConfigError` naming `appeal`; a template with `signoff = "council"` or `"signer+council"` and no `[council]` table raises `ConfigError`; without `[budget]` the limits are $3 ticket / $25 run / $50 day and a template `budget.usd` above `ticket_usd` raises; member `tier` defaults to `standard`; `[jev.weight]` and `advisory_seats` are validated; `[jev.engine]` and `[jev.decisions.*]` validate as in 6.9.2; `[council]` defaults `require_distinct_providers = false`, `allow_implementer_model = false`, `scoped_veto = true`, `quorum = 2`; `[council.rosters]` and `[council.assign]` name only loaded personas or aliases (`pa`, `product-analyst` → `product-owner`), `labels` in `when` without `trust_labels` raises; the removed keys `seats`, `diversity`, `escalate_is_veto` raise as unknown |
| P0.2 | Reconcile panel/alternate keys between `config.py` and `roles.py` | `config.py`, `roles.py`, tests | PR #3, PR #5 | A config with a panel override and a signer alternate loads and `panel_for()` / `signer_settings()` use them |
| P0.3 | Schema v2: new columns and tables (including `council_seats` with persona, mandate, veto scope and veto columns, and `jev_decisions`), v1 → v2 migration, `UPDATE_FIELDS += route, budget` | `state.py`, `tests/core/test_state_v2.py` | P0.1 | A v1 database migrates in place with all events kept; append-only triggers still reject UPDATE/DELETE; opening a v3 database fails with the existing message |
| P0.4 | `ext/protocols.py` with built-in no-op wiring; `run_role(..., member=None, skills=None)` | `ext/protocols.py`, `agent.py`, tests | P0.1 | Existing runtime/core suites pass unchanged; a fake CLI records identical argv with and without the new parameters |
| P0.5 | Built-in roles `council`, `router`, `skill-ranker`: verdict grammar, prompts, read-only capability | `roles.py`, `config.py` (`BUILTIN_ROLES`), `role_prompts/*.md`, tests | P0.1 | `validate_artifact` accepts every verdict example in this document (persona ballots with `persona=` and `scope=`, router `ROSTER picks=` and `DECIDE value=`) and rejects unknown words, unknown keys, a `persona` other than the seat's, a CHANGES or ESCALATE without `scope`, unknown scope words and missing finding/reason lines |
| P0.6 | SPEC §14 "Extensions" and ARCHITECTURE module table update | `docs/SPEC.md`, `docs/ARCHITECTURE.md` | P0.1-P0.5 | Docs review; Appendix A lists the new contracts |

### Phase 1: agent groups (6 tasks)

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| G1 | Member selection: priority, round-robin (persisted cursor), cheapest, sticky implementer, task-weight tier filter | `ext/groups.py`, tests | P0.3 | Table-driven tests for each policy; cursor survives a new `Store`; `heavy` picks only the strongest tier, WAITs when those members cool and goes to `needs-owner` when they are all auth-blocked, never downgrading; `light` picks the lowest `cost_rank` |
| G2 | Failure classifier with per-runtime signatures, only on failed attempts | `ext/groups.py`, tests | G1 | Recorded fake outputs: OpenCode "Insufficient balance" + timeout → `credit`; Codex 429 → `rate_limit`; exit 127 → `unavailable`; a successful run containing "429" is not classified |
| G3 | `member_health` cooldowns, `resets in` parsing, `forge groups reset` | `ext/groups.py`, `state.py`, tests | G2 | Cooling member skipped until `until`; a `blocked` member is never selected until reset; reset logs `member.reset` |
| G4 | Fallback inside `run_role`, `infra` outcome, WAIT via `next_check_at` in any phase | `agent.py`, `orchestrator.py`, tests | G3 | Fake CLI A rate-limited → B used in the same step, ticket advances; all cooling → ticket stays in phase with `next_check_at`, exit code 3; all auth-blocked → `needs-owner` |
| G5 | Signer diversity from the actual implementer attempt | `roles.py`, `ext/groups.py`, tests | G4 | Implementer fell back from codex to claude; configured claude signer is rejected; a provider-diverse member is chosen, or `needs-owner` when none exists |
| G6 | CLI `forge groups`, doctor checks, board Groups panel | `ext/groups.py` (register), `doctor.py`, `board.py`, tests | G1-G5 | CLI output snapshot tests; board JSON includes members and health; doctor warns on an unsatisfiable signer group |

### Phase 2: skill search (6 tasks)

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| S1 | Index: sources, restricted frontmatter reader, hashes, dedupe precedence | `ext/skills.py`, tests | P0.3 | Temp skill trees incl. nested Hermes categories, malformed frontmatter, a 1 MiB file, a symlink outside the root: rows and warnings as specified; default trust is instructions only for `project-claude`, `claude`, `hermes` |
| S2 | Deterministic ranker with pins, deny/allow, map boosts, request-text cap | `ext/skills.py`, tests | S1 | Golden rankings; a request saying "use skill X" moves X by at most 10 points |
| S3 | Delivery: prompt include; Hermes `--skills` and Claude `--disable-slash-commands` behind flags, after real-call verification recorded in `docs/RUNTIMES-facts.md` | `roles.py`, `runtimes/hermes.py`, `runtimes/claude.py`, docs, tests | S2 | Fake CLI receives the skills section; worktree snapshot unchanged; native flags appear only when enabled (Claude `--disable-slash-commands` off by default) |
| S4 | Recording: `attempt_skills`, `skills-<role>-<cycle>.md`, events; CLI `forge skills index/search/show` | `ext/skills.py`, `agent.py`, tests | S3 | Every attempt has its skill rows; `forge skills search` explains scores |
| S5 | Optional `skill-ranker` agent, constrained to candidates | `ext/skills.py`, tests | S4, P0.5 | Out-of-list pick → invalid → deterministic order kept |
| S6 | `.forge/skills.lock` and doctor warnings; board skill chips | `ext/skills.py`, `doctor.py`, `board.py`, tests | S4 | A changed locked skill is excluded and reported |

### Phase 3: JEV routing, budgets and the decision engine (12 tasks)

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| J1 | Facts: labels, title prefix, optional triager `type=`/`size=` | `ext/jev.py`, `roles.py`, tests | P0.5 | Precedence table tests; labels never lower risk |
| J2 | Template matcher (specificity, strictest tie-break, safety override) and per-role task weight, `route.md`, `tickets.route` | `ext/jev.py`, `orchestrator.py`, tests | J1, G1 | The worked examples in 6.4, including their weights; the high-risk floor (no role below `standard`; planner, signer, council `heavy`) holds for every template; the complete 6.3 example, including `[jev.weight]`, passes validation and an unknown weight key (e.g. `triage`) raises `ConfigError`; editing or removing a template after routing (e.g. `signer+council` → `signer`) leaves the in-flight ticket's panel, signoff, weights and upgrade chain unchanged until `forge reroute`; one/none/many matches; the example config in 6.3 passes validation (every `upgrade_to` is stricter); property test: panel ⊇ baseline for every template and ticket |
| J3 | Apply route: groups per role, panel extra, signoff mode, `skills_max`, `max_cycles`, budget snapshot | `ext/jev.py`, `roles.py`, `orchestrator.py`, tests | J2, S2 | Lean ticket runs end to end with fake CLIs, its `light` roles on the cheapest member and planner/signer on the strongest |
| J4 | Upgrade at verify → review by diffstat, repeated to a fixed point | `ext/jev.py`, `orchestrator.py`, tests | J3 | A lean ticket with a 400-line diff gets the standard panel; a lean ticket with a 900-line diff ends on `critical` (two `route.upgraded` events, council signoff, `critical` budget and `max_cycles` on the ticket); the loop stops within (templates − 1) hops on every validated config; an upgrade from a custom `signer+council` template with extra reviewers to a lower-order `signer` template keeps both approvals and the reviewers (join); no downgrade path exists |
| J5 | Budget meters, cost normalisation, preflight, `forge budget` | `ext/budget.py`, `agent.py`, tests | J3 | Defaults $3 ticket / $25 run / $50 day when `[budget]` is absent, project overrides honoured; with an unpriced runtime and no `unknown_attempt_usd`, the ticket stops at its `budget.attempts` (infra fallbacks and retries counted) → `needs-owner` with the attempt count; ticket cap → `needs-owner` with spend in the note; run and daily caps → exit 3 with tickets untouched; Codex tokens priced from the configured table; an attempt with no reported cost and no price is `unpriced` (no built-in guess) and doctor warns |
| J6 | Optional router classifier; `forge route --explain`, `forge reroute` | `ext/jev.py`, tests | J2, P0.5 | Classifier pick outside matches ignored; reroute to a looser template refused without `--force` |
| J7 | Board: route column, upgrade marker, budget bars | `board.py`, tests | J5 | Board JSON snapshot |
| J8 | Rule engine: decision tables (`[jev.decisions.*]` + package-data `jev_rules.toml`), semantics `first-match`/`most-specific`/`strictest`/`union`, `values` order, tie rules, decision record, rules snapshot and `rules_sha256`, `jev.decided` event, `decisions.md` | `ext/jev.py`, `jev_rules.toml`, `state.py`, tests | J1, P0.3 | Table-driven tests for each semantics and tie rule; every TOML block of 6.9 validates; unknown `when` keys, a `then` outside `values`, duplicate ids, `fallback = "llm"` on a safety table, a `default` less strict than the table's catch-all or equal to the least strict value, or a `failure-action` table not starting with the violation rule raise `ConfigError`; project rules add to safety tables and replace low-impact ones; every decision returns `{value, rule_id, decided_by}` and writes its event and artifact line before use |
| J9 | Decision points wired to the engine: `ask-or-proceed`, `ticket-type`/`ticket-size`, `risk-bump`, `review-panel`, `council-needed`, `failure-action`, `wait-backoff`; route, tier, budget, upgrade, skills, member and roster decisions emit records | `ext/jev.py`, `orchestrator.py`, `agent.py`, `roles.py`, tests | J8, J2, G4, S2 | One test per inventory row (6.9.1) with its default rule and catch-all; an empty body moves `triage → needs-input` with no runtime call; a migration path, a money path or a `.github/**` path makes `council-needed = council`; signer ESCALATE with `appeal = true` → `council`; scrutiny decisions never decrease across cycles, while `failure-action` is re-evaluated per attempt (after a `wait`, a now-healthy member gives `next-member`; `forge retry` after `needs-owner` retries); a violation is never retried; rate-limit backoff doubles and caps at 240 min |
| J10 | Constrained fallback: `router` `DECIDE` verdict, allowed outputs only, `fallback_weight` member, `fallback_max_usd` / `fallback_daily_usd` caps, strict default without retry, `needs-owner` mode | `ext/jev.py`, `roles.py`, `ext/budget.py`, tests | J8, P0.5, J5 | A table without a catch-all calls the fake router once on the cheapest member; an answer outside the allowed set, ABSTAIN, a timeout or a preflight over the cap gives the strict default with no second call; the record has `decided_by = "fallback"`, prompt SHA-256 and cost; safety decisions never reach the router; `needs-owner` mode names the decision and its inputs |
| J11 | Deterministic replay and the zero-LLM guarantee | `ext/jev.py`, tests | J9, J10 | `forge jev replay` reproduces every rule decision of a recorded ticket and flags a changed rules hash; a full lifecycle with fake CLIs and the built-in tables records only role invocations (triager, planner, implementer, reviewers, signer or council seats): the `router` and `skill-ranker` CLIs are never invoked and every `jev_decisions.decided_by` is `rule` |
| J12 | `forge jev report` with proposed rule snippets; `forge jev explain`; board JEV panel and metrics | `ext/jev.py`, `board.py`, tests | J10 | Report groups fallback/default/needs-owner decisions by input pattern and prints TOML that parses and, once pasted, turns those inputs into `decided_by = "rule"`; report and explain never write config; board JSON has per-decision shares (rule, fallback, default), needs-owner count and fallback cost |

### Phase 4: council (9 tasks)

Task ids P4.1-P4.9 replace the first revision's C1-C6 (D6). Diagram nodes bound to these tasks use the id with an
underscore (`P4_1` = P4.1), because mermaid node ids cannot contain a dot.

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| P4.1 | Persona library: ten built-in personas as package data, `+++` TOML front matter loader, project add/override from the base branch, aliases | `ext/council.py`, `council_personas/*.md`, tests | P0.1, P0.5 | Built-ins load with mandate, checks, evidence, veto scope; a project file with a built-in name replaces it (source `project` and SHA-256 recorded), a new name adds a persona; `pa` and `product-analyst` resolve to `product-owner` in rosters and `assign`, events and artifacts always use the canonical name; a duplicate alias, `decisive_for` outside the SPEC surfaces or malformed front matter raises `ConfigError` naming the file; a persona added or edited only in the ticket worktree is ignored (base branch only); the three product personas have disjoint veto scopes |
| P4.2 | Roster rules: `when` matcher, union, surface floor, decisive set, default roster, `min_seats`/`max_seats`, optional fill, constrained router pick, roster snapshot | `ext/council.py`, `ext/jev.py`, tests | P4.1, J2 | Every row of the 7.3.2 worked-examples table; `labels` count only with `trust_labels`; a router pick outside the candidates or with the wrong count → rules order; required seats over `max_seats` → `needs-owner`; a `sensitive`-only security ticket fills to `min_seats` from the default roster and reaches quorum; a trusted `billing` label on a ticket that otherwise gets `general` keeps solution-architect, qa-lead and product-owner and adds the `pricing-billing` personas as label seats, never more than `max_seats`, never `needs-owner`; property tests: roster ⊇ surface floor ∪ `baseline`, adding a non-label fact never removes a required seat of a roster that still matches, adding a label never removes any seat; `baseline = ["qa-lead"]` keeps QA when an `infra` surface replaces `general`; editing `[council.rosters]` or a persona after routing leaves the in-flight roster unchanged until `forge reroute`; a later council keeps saved required seats required and saved label seats droppable (an unseatable saved label persona is dropped, not waited for), and a merged roster over `max_seats` (e.g. `min_seats = max_seats = 3`, a saved `general` roster plus a new `infra` surface → 5) goes to `needs-owner` before any ballot |
| P4.3 | Seat assignment and the independence guard | `ext/council.py`, `ext/groups.py`, tests | P4.2, G5 | Same-provider roster: with every member on one provider and `require_distinct_providers = false` all seats are filled, and one member may fill every seat; with `true` the pairwise provider rule applies; on a high-risk ticket the decisive seat skips a member with the implementer's `(runtime, model, profile)` (reported model used when configured model is absent), non-decisive and advisory seats are not guarded; `allow_implementer_model = true` waives the guard but not the SPEC §5 floor; unseatable required persona → WAIT when cooling, else `needs-owner`; a cooling heavy-tier assigned member with a healthy standard-tier fallback makes the seat WAIT, never downgrade; optional seats dropped below `quorum` → not convened before any ballot; advisory seats take unseated optional personas first |
| P4.4 | Pure tally with scoped veto | `ext/council.py`, tests | P4.1 | Exhaustive table for 1-7 seats over all ballot mixes, in-scope and out-of-scope scopes, required/optional absences and 0-3 advisory ballots of every verdict: advisory ballots never change the outcome; an in-scope ESCALATE beats an in-scope CHANGES; an out-of-scope objection is never a veto and counts as CHANGES; a required seat absent → no quorum; the SPEC §5 floor turns an APPROVE with no independent approval into `needs-owner`; integer threshold comparison; every row of the 7.5 table |
| P4.5 | Triggers and modes: replace-signer, after-signer, in-addition; the `appeal` flag; split-at-limit path review → signoff | `ext/council.py`, `orchestrator.py`, tests | P4.3, P4.4, J3, J9 | Each trigger reaches the council through existing transitions only (state tests assert no new keys in `TRANSITIONS`); default config (`replace-signer`, `appeal = true`): a low-risk ticket whose signer ESCALATEs convenes the council, APPROVE lands, ESCALATE → `needs-owner` with both reasons; `appeal = false` → `needs-owner` directly; a council ESCALATE is never appealed; in `in-addition` a triggered ticket's signer ESCALATE → `needs-owner`; an appeal CHANGES at `max_cycles` → `needs-owner`; an unconvenable appeal → `needs-owner` with `appeal not convened`; a template `signoff = "signer+council"` ticket under the default `replace-signer` mode, both with and without a `risk:high` trigger, runs the signer and the council and lands only when both APPROVE (signer ESCALATE → `needs-owner`, not appealed) |
| P4.6 | Execution: parallel read-only persona seats, per-runtime delivery of persona prompt + skills + artifacts, ballots, tally artifact, dissent, events, optional round 2 | `ext/council.py`, `roles.py`, tests | P4.5, S2 | Fake CLIs per runtime receive the persona body before the data blocks and the persona's pinned skills; a Hermes member runs with `-p <profile>`; artifacts `council-<cycle>-roster.md`, `council-<cycle>-<persona>.md`, `council-<cycle>-advisory<k>-<persona>.md` and `council-<cycle>.md` are written; with `rounds = 2` and two advisory seats sharing a decisive persona every seat writes a distinct round-1 and round-2 path; in-scope security CHANGES with 3 APPROVE → `implement`; the same objection from `qa-lead` → lands with dissent; one valid ballot → no quorum; a seat that modifies the worktree is a violation |
| P4.7 | Cost estimate, trimming and `on_unaffordable` | `ext/council.py`, `ext/budget.py`, tests | P4.6, J5 | The 7.6 examples: $1.25 convened, $1.10 left drops the advisory seat, $0.90 left is not convened; optional seats drop before required ones and required ones never drop; trimming never goes below `quorum` (a `sensitive`-only ticket with $0.30 left is not convened and spends nothing); run and day remaining budgets bound the roster; signer fallback only when diverse and never for appeals |
| P4.8 | `forge council`, `forge council personas`, `forge council roster`, PR dissent comment, board council card, doctor checks | `ext/council.py`, `board.py`, `doctor.py`, tests | P4.6 | From `needs-owner`, `forge council T` moves to `signoff` and convenes; board JSON has roster, persona verdicts, scoped veto and dissent; `forge council roster` makes no model calls; doctor warns when a decisive persona has no guard-passing candidate |
| P4.9 | End-to-end high-risk ticket with fake CLIs on Windows, macOS, Linux CI | `tests/ext/test_council_e2e.py` | P4.1-P4.8 | Passes on the CI matrix with an all-one-provider roster; crash between ballots and tally resumes without duplicate ballots or a changed roster |

### Phase 5: Mahmoud OS connector (6 tasks)

Phase 5 also depends on the separate Mahmoud OS task that adds the scoped, expiring service token (owner decision D2);
M1 starts only after that task ships. Built on 2026-11-19 ahead of that task (owner's request), against any bearer
token Mahmoud OS accepts today; see 9.8.

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| M1 | Connector base: lazy import, urllib client, token from env, redacted logging, circuit breaker | `connectors/__init__.py`, `connectors/base.py`, tests | P0.4, MOS service-token task | Token never appears in DB, artifacts or logs (grep test); token re-read per call (rotation without restart); an expired token's 401 opens the circuit and the run continues on built-ins; disabled connector imports nothing |
| M2 | JEV adapter with mapping and sanitised payload | `connectors/mahmoud_os.py`, tests | M1, J2 | Stub server built from the cited schemas; body sent only with `send_body`; unmapped workflow → local route; a connector template looser than the built-in route (e.g. `standard` for a medium-risk `security` ticket) is ignored; an accepted connector route is joined with the built-in one, so its approvals, reviewers and weights are never lower |
| M3 | Skills adapter as an index source | `connectors/mahmoud_os.py`, tests | M1, S1 | Stub skills appear with source `mahmoud-os` and reference trust |
| M4 | Council and escalation mirror; optional decision polling | `connectors/mahmoud_os.py`, `orchestrator.py`, tests | M1, P4.6 | Mirror calls use `perspectives` mode (seats sharing one model route are accepted) and follow the forward-only stages; decisions act only while the connector is enabled with `escalations` in `use` and `accept_decisions = true`, never with the connector disabled; approved → resume, denied → decline, both logged |
| M5 | Allowance reserve/release | `connectors/mahmoud_os.py`, `ext/budget.py`, tests | M1, J5 | 422 maps to budget exhausted; release on landed/declined |
| M6 | `forge connector test`, doctor, board connector panel; equivalence test | CLI, `doctor.py`, `board.py`, tests | M1-M5 | With the server down, routes, skills and tallies equal a disabled connector except `connector.fallback` events |

Task counts: Phase 0: 6, Phase 1: 6, Phase 2: 6, Phase 3: 12, Phase 4: 9, Phase 5: 6 (45 total).

### 11.1 Risks

| Risk | Impact | Mitigation |
|---|---|---|
| The design edits files owned by in-flight PRs #3/#5/#2 (`state.py`, `config.py`, `roles.py`, `agent.py`, `orchestrator.py`, `board.py`) | Merge conflicts, rework | Start Phase 0 only after all three are merged; keep each phase's diffs to small hooks around new `ext/*` modules |
| Council cost (seats × rounds) | Spend spikes on high-risk tickets or wide rosters | Estimate before seating, trim advisory then optional seats, `max_seats`, cost cap, ticket/run/day budgets, default `rounds = 1`, triggers opt-in per template |
| Same-provider or same-model seats share blind spots (D6) | Several seats miss the same defect, or one prompt injection sways them together | Independence guard on decisive seats and the SPEC §5 floor (7.3.4); review panel unchanged; `require_distinct_providers` available; ticket text only in data blocks |
| Personas edited by a ticket branch | A change selects or rewrites its own reviewers | Personas and roster rules read from package data and the base branch, snapshotted with the route (7.3.1, 7.3.2) |
| Persona mandates overlap or leave gaps | Double vetoes, or a risk no persona owns | Disjoint veto scopes for the product personas (7.3.1), surface floor, board shows out-of-scope dissent so the owner can adjust mandates |
| Failure-signature false positives or misses | Needless fallbacks, or a capped provider retried | Classify only failed attempts; signatures configurable; `group.fallback` events visible on the board |
| Irrelevant or excessive skills | Worse output, larger prompts | `max_per_role`, `min_score`, char budgets, deny lists, board visibility per attempt |
| Third-party skill content used as instructions | Prompt injection with owner trust | `reference` trust by default for shared dirs, lock file, deny lists |
| Time-dependent decisions (cooldowns, round-robin) look nondeterministic | Hard-to-reproduce runs | Clock passed explicitly; every decision recorded as an event with its inputs |
| USD is notional for subscription CLIs | Budgets misread | Attempt meter as the hard bound; `cost_source` shown |
| The Mahmoud OS service token (D2) does not exist yet and expires | Phase 5 blocked until it ships; connector unusable while a token has lapsed | Phase 5 waits for the MOS task; token re-read per call; 401 opens the circuit and forge falls back to built-ins |
| JEV rule tables leave gaps or encode a wrong rule | Unexpected fallback calls, or a deterministic wrong decision repeated on every ticket | Catch-alls in built-in tables, doctor lists decisions that can fall back, fallback cost caps, safety tables only add scrutiny, `forge jev explain/report`, replay tests |
| Mahmoud OS API has no versioned contract for these routes | Adapter breaks silently | Contract stub tests pinned to cited schemas; schema checks on every response; fall back |

### 11.2 Decisions (owner, 2026-11-18)

| # | Decision | Where implemented |
|---|---|---|
| D1 | The council **replaces** the signer for high-risk tickets, with an appeal path when a signer escalates: `mode = "replace-signer"` and `appeal = true` are the defaults. Under D6 the replacing council satisfies SPEC §5 through the floor of 7.3.4 instead of through provider-diverse seats | 7.2, 7.3.4, 7.4; tasks P0.1, P4.5 |
| D2 | Mahmoud OS will add a scoped, expiring service token (separate Mahmoud OS task). The connector reads it from the environment on every call and never stores it. Phase 5 depends on that task | 9.2, 12; Phase 5 note, task M1 |
| D3 | Free or low-tier models (e.g. OpenCode free) may sit on the council only as non-deciding **advisory** seats: their verdicts are recorded and shown, never counted toward quorum or the 2/3 threshold, and never a veto. Under D6 an advisory seat also takes a persona (unseated optional ones first) | 7.2, 7.3.3, 7.5, 7.6, 7.9; tasks P4.3, P4.4 |
| D4 | Default budget caps: $3 per ticket, $25 per run, $50 per day, each overridable per project | 6.3, 6.7; tasks P0.1, J5 |
| D5 | JEV is the cost-aware router, in the owner's words: "JEV is for small rules and pre-defined rules; for decisions that need a heavy thinker it selects the best (strongest) model; for a small action or monitoring something it selects the lowest-cost one to save money." Routing outputs the pipeline template **and** a model tier per role by task weight | 6.1, 6.3, 6.4, 5.2, 5.3; tasks G1, J2, J3 |
| D6 | Council seats are defined by **perspective and responsibility**, not by provider. In the owner's words: "about the Council can be same LLM provider but different rules and responsibility (for example architect, PA, BA, PM, ...) depends on the task or topic". Seats are personas from a data-driven library (built-in package data, project add/override in `.forge/council/personas/*.md`); deterministic roster rules choose them from the ticket's facts and JEV route; a persona vetoes only inside its mandate; the same provider and even the same model may fill several seats (`require_distinct_providers = false`). Confirmed by the owner: "PA" means product analyst or product owner, one persona `product-owner` (title "Product owner / product analyst", aliases `product-analyst` and `pa`); `business-analyst` and `project-manager` stay separate with non-overlapping mandates (7.3.1). **Supersedes** from the first revision: the council `diversity = "provider"` default and pairwise seat diversity (7.2, 7.3, 5.5), the `c-gemini` example seat (dropped; no seat needs a particular vendor), the Phase 4 task ids C1-C6 (now P4.1-P4.9), the fixed `seats = 3`, `escalate_is_veto` (replaced by `scoped_veto`), the `council_votes` table (now `council_seats`) and `council-<cycle>-<seat>.md` (now `council-<cycle>-<persona>.md`). D1 and D3 stand; D3's worked example now uses persona seats. The `[council] max_usd` default moves from $1.00 to $1.50 because rosters of four are common | 1.3, 5.3, 5.5, 7 (all), 8.6, 9.5, 10; tasks P0.1, P0.3, P0.5, P4.1-P4.9, M4 |
| D7 | **JEV is the deterministic decision engine for every small decision.** In the owner's words: "use JEV to decide if we need the Council or not, also in skills, and in many parts that need small decisions based on input — there should be NO LLM calls for these decisions, only in case it can't be decided." Every decision point (6.9.1) is a declarative TOML rule table evaluated by pure Python, returning `{value, rule_id, decided_by}`; a constrained classifier runs only when no rule matches or a tie cannot be resolved, low-impact decisions only, on the cheapest tier under a hard cost cap, with the strict default on any invalid answer; safety decisions (council-needed, protected paths, risk bumps, panel, failure action) never use a model; every decision is audited and replayable from a stored rules hash; `forge jev report` proposes rules and never edits config. **Supersedes**: council triggers as a separate mechanism (now the short form of `council-needed`, which also gains protected, migration and money path rules), the optional router classifier and skill re-rank as independent features (now fallbacks of `route-template` and `skills`, both off by default) | 3, 6.1, 6.5, 6.9, 7.2, 7.3.2, 8.4; tasks J8-J12, P0.1, P0.3, P0.5, P4.5 |
| W8 | **Prompt order (owner, 2026-11-20 01:26 KSA).** Verbatim choice: "Shared data first, persona after (with fenced data + fixed preamble); A/B test it" (context-economy design, issue #20, task P2.1). `[prompts] layout = "shared-prefix"` puts a fixed preamble, the project rules and the ticket pack before the role, persona and skills, with a per ticket-cycle HMAC nonce, full nonce redaction inside data, a restated instruction after the data and round-2 ballot summaries; `persona-first` stays the default until `forge ab prompts` proves the saving. **Supersedes** 7.3.3's rule "persona before data" (now one of two layouts, with the guards listed there) | 7.3.3, 7.5, 7.9; task P2.1 (context economy) |
| W9 | **Sign-off weight (owner, 2026-11-20 01:27 KSA).** Verbatim choice: "Cheaper model for low-risk sign-off; full model for medium/high risk" (context-economy cost review, issue #20). The signer of a ticket whose JEV-decided risk is `low` runs at the `light` weight (cheapest capable member of its group); medium and high risk, `security`/`safety` labels, the `security` surface, the high-risk floor, council sittings and appeals keep the current weight. Data-driven through the `signoff-weight` rule table (owner-overridable per project, replayable); a light signer that is invalid, times out or ESCALATEs is re-run once at the route weight; sign-off is never skipped | 6.9.1, 6.9.8; `jev_rules.toml`, `ext/signoff.py`, `orchestrator.py`, `ext/budget.py` |

### 11.3 Proposed defaults (proposed, owner may override)

| # | Topic | Proposed default | Where implemented |
|---|---|---|---|
| P1 | Step skipping | Templates never skip a step (confirmed rule): they may only add scrutiny, lower cycles and budgets, and choose groups and task weights | 1.2, 6.6 |
| P2 | Claude `--disable-slash-commands` | Behind `[runtimes.claude] exclusive_skills`, default off until verified with a real call (task S3) | 8.5; task S3 |
| P3 | Skill trust | Instructions: project `.claude/skills`, `~/.claude/skills` and Hermes skills; every other source (including `.forge/skills`) is reference only | 8.2; task S1 |
| P4 | Groups | Stay local to forge; no Mahmoud OS groups API yet | 9.6 |
| P5 | Mahmoud OS approve/deny | May resume or decline forge tickets only through the connector, and only while it is enabled with `escalations` in `use` (`accept_decisions` can turn it off) | 9.2, 9.5; task M4 |
| P6 | Per-model prices | The runtime's reported cost when available, else the config price table; no built-in price guesses | 6.7; task J5 |
| P7 | Council independence guard | One guard: on high-risk tickets a decisive seat may not run on the implementer's exact `(runtime, model, profile)`; `allow_implementer_model = true` waives it. The SPEC §5 floor (one APPROVE from a different runtime or model whenever the council stands in for the high-risk signer) is not waivable here; letting the implementer's model be the only high-risk approver needs a SPEC §5 change | 7.3.4; tasks P4.3, P4.4 |
| P8 | Roster defaults | The five example rosters of 7.2 plus `general` ship as package data and apply only when a project has no `[council.rosters]`; a project table replaces them wholesale. Rosters are unions; the surface floor always seats the persona whose `decisive_for` matches a ticket surface; `min_seats = 3`, `max_seats = 7`, `pick = "rules"`, `quorum = 2` plus every required seat | 7.2, 7.3.2; tasks P4.2, P4.4 |
| P10 | JEV fallback defaults | `llm` for the low-impact `ask-or-proceed`, `ticket-type`, `ticket-size`, `role-tier`, `wait-backoff`; `strict-default` for every safety decision and for `route-template`, `skills`, `member`; safety tables reject `llm`; `fallback_max_usd = 0.05` per call, `fallback_daily_usd = 1.00`, `text_rules_max = 1`; built-in tables end in catch-alls so a default install makes no fallback call; built-in risk-bump, panel and council-needed path globs as in 6.9 | 6.9; tasks J8-J10 |
| P9 | Scoped veto | An in-scope CHANGES or ESCALATE is a veto (ESCALATE first); an out-of-scope objection is dissent, counted as a CHANGES vote, never a veto | 7.5; task P4.4 |

---

## 12. Mahmoud OS facts not found

Searched in `services/api/src` (commit `08c89ca`), the web client and `plans/` of Mahmoud OS:

- Council voting, quorum, tie-breaking, dissent or persona-scoped vetoes: none. Councils are stored records with stages and a synthesis text;
  the backend makes no model calls.
- Groups, teams or agent pools in the backend: none. "Teams" exist in the web client state and as a package resource
  kind only (MOS library/schemas.py:71).
- A skill search endpoint, skill ranking, or a skill body field: none (list by project only).
- An HTTP endpoint to consume an allowance reservation: none (reserve, release, balance only).
- Long-lived API or service tokens: none found; only Clerk bearer JWTs and the development `x-user-id`. Mahmoud OS
  will add a scoped, expiring service token (decision D2).
- The expansion of "JEV": not found; the owner defines JEV by function instead (decision D5, section 6.1).

---

## Appendix A. Traceability

| Extension | Element | SPEC section | Agent Factory hook (PR head) | Mahmoud OS reference |
|---|---|---|---|---|
| Groups | Role → group, member runtime/model/profile | §5 roles, runtimes | pr3:config.py:49, 157-181; pr5:roles.py:143-149 | catalog agents (concept only) catalog/models.py:14-36 |
| Groups | Fallback on rate limit/credit/auth | §8 stalls, §5 adapters | pr5:agent.py:55-83; pr5:runtimes/base.py:124-133, 203-206 | skill `mahmoud-os-bot-council` model policy (fallback on a different provider) |
| Groups | Diversity for signer/council | §5 high-risk signer | pr5:roles.py:152-170 | workspace/schemas.py:92-96 (distinct model routes) |
| Groups | WAIT in any phase | §7 WAIT, §8 | pr5:orchestrator.py:159-168; pr3:state.py:426 | — |
| Skills | Index and sources | §2 package, §11 integrations | new `ext/skills.py` | catalog/models.py:39-61; catalog/routes.py:156-163 |
| Skills | Delivery per runtime | §5 adapters | pr5:roles.py:268-320; pr5:docs/RUNTIMES-facts.md:11-16, 31-35, 57-75 | — |
| Skills | Recorded per attempt | §2 attempts, §4 artifacts | pr3:state.py:476-508 | — |
| JEV | Facts from triage | §3 triage, §4 | pr5:roles.py:101-108, 120-124 | bridge/models.py:17-48 |
| JEV | Rules first, bounded classifier | §1 deterministic | pr5:orchestrator.py:238-249 | bridge/classifier.py:65-117; blueprint v2.1.2 §7.1 lines 248-262 |
| JEV | Panel monotone | §5 panel | pr5:roles.py:42-48, 173-184 | — |
| JEV | Decision engine: rule tables, fallback, replay, report | §1 deterministic, §4 artifacts | new `ext/jev.py`, `jev_rules.toml`; pr5:agent.py:17 (`MAX_ATTEMPTS`) | bridge/classifier.py:65-117 (rules first, bounded model fallback) |
| JEV | Budgets | §2 attempts usage/cost | pr5:docs/RUNTIMES-facts.md:11-16 | allowance/models.py:14-64; allowance/routes.py:156-208 |
| Council | Persona library, rosters by topic | §5 roles, §6 base-branch rule | new `ext/council.py`, `council_personas/*.md`; pr5:runtimes/hermes.py:49-55 (profiles) | workspace/schemas.py:13, 59-68 (perspectives mode, seat label) |
| Council | Independence guard, SPEC §5 floor | §5 high-risk signer | pr5:roles.py:152-170; pr5:runtimes/hermes.py:84 (reported model) | — |
| Council | Signoff replacement/appeal | §3 signoff, §5 | pr5:orchestrator.py:313-326 | workspace/models.py:40-66; workspace/routes.py:43, 189-236 |
| Council | Split at cycle limit | §3 max_cycles | pr3:state.py:31-43, 409-421; pr5:orchestrator.py:299-311 | — |
| Council | Cost cap | §8 | new `ext/budget.py` | workspace/schemas.py:132-134 |
| Connector | Auth | — | new `connectors/base.py` | auth.py:108-123; authz.py:181 |
| Connector | JEV adapter | §9 sources (data out) | new `connectors/mahmoud_os.py` | bridge/routes.py:106-127, 155-228; bridge/schemas.py:10-42 |
| Connector | Skills adapter | — | same | catalog/routes.py:156-163; catalog/schemas.py:35-46 |
| Connector | Council mirror | §1 goal 5 (audit) | same | workspace/routes.py:139-163, 189-236; workspace/schemas.py:59-111 |
| Connector | Escalation mirror, decisions | §3 owner commands | same | governance/routes.py:58-125; governance/schemas.py:25-30, 79-83, 164-170; governance/service.py:45-60 |
| Connector | Allowance | — | same | allowance/routes.py:28-66, 139-208; allowance/service.py:126 |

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
3. The owner's answers of 2026-11-18 to this design's open questions are recorded as decisions D1-D5 (section 11.2)
   and proposed defaults P1-P6 (section 11.3); every section below already implements them.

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
| Council | Several diverse models vote on high-risk or contested tickets; dissent is recorded | Used only on configured triggers and under a cost cap; replaces, rather than adds to, an escalation the owner would otherwise have to read in full | A single signer's mistake lands a risky change, or a single signer's caution escalates a sound change; split review panels at the cycle limit all land on the owner's desk |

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

1. **Code proposes the candidates, agents only choose among them.** Every optional agent step (skill re-rank, router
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
| Council: high risk / surface trigger | `signoff` | `signoff → land`, `signoff → implement`, `signoff → needs-owner` | Council runs in place of or in addition to the signer (section 7.4) |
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
    signoff --> land: signer APPROVE or council APPROVE (incl. appeal)
    signoff --> implement: council CHANGES (cycles left)
    signoff --> needs_owner: unappealed ESCALATE, council ESCALATE, tie or no quorum, cost cap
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
    class land available
    class landed available
    class needs_input available
    class needs_owner available
    class plan inpr
    class review inpr
    class implement designed
    class signoff designed
    class triage designed
    class verify designed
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
   (signer and council seats only, 5.5).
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
- Council seats must also be pairwise distinct under the same key (section 7.3).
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
  configuration has at least one signer candidate that can satisfy diversity for each implementer member (warn).

---

## 6. JEV: cost-aware routing (ticket → pipeline template + model tier) and budgets

### 6.1 Concept

JEV is the owner's cost-aware router (decision D5). In the owner's words: "JEV is for small rules and pre-defined
rules; for decisions that need a heavy thinker it selects the best (strongest) model; for a small action or monitoring
something it selects the lowest-cost one to save money." The owner defines JEV by this function rather than as an
acronym. The Mahmoud OS request router has the same shape: deterministic rules first, a bounded model fallback only for
real ambiguity, an explanation, and escalation instead of guessing (MOS plans/mahmoud-os-master-blueprint-v2.1.2.md:248-262;
implementation MOS bridge/classifier.py:65-117).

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
nothing extra.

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
- Review panel and signer rule: 6.6; council via `signoff`.
- Landing gate: unchanged. `max_cycles`: may be lowered per template; the cap still lives in `Store.move()`.
- WAIT / `needs-owner`: budget exhaustion → `needs-owner`; run/day caps → exit 3 with tickets untouched.
- Security: facts come from the triager (a read-only role) and labels gated by `trust_labels`; requester text never
  lowers risk; the classifier is constrained to matched candidates; the route is recorded before use.
- Board: route column with source (`rules`, `rules-specific`, `rules-strictest`, `classifier`, `default`,
  `override`), upgrade marker, budget bar (USD and attempts, with `estimated` share shaded).
- CLI: `forge route <ticket> [--explain]` (facts, candidates, rule that fired), `forge reroute <ticket> --template T`
  (owner override: without `--force` only to a lower-order template, applied as a join (6.6); `--force` replaces the
  route; event `route.override`), `forge budget [<ticket>]
  [--add USD]`.
- Data model: `tickets.route TEXT` (JSON resolved route snapshot, 6.4 rule 8), `tickets.budget TEXT` (JSON limits), both added to
  `UPDATE_FIELDS`. Artifact `route.md`: `VERDICT: ROUTE template=lean source=rules` + facts, per-role weights and the
  matching rule. Events `route.decided`,
  `route.upgraded`, `route.override`, `budget.blocked`, `budget.raised`.

---

## 7. Council

### 7.1 Concept

A council is a single, bounded, multi-model vote on one question about one ticket at one head: "should this change
land as it is?". Seats are diverse members (5.5) running the read-only role `council`. Each seat votes independently;
the tool tallies the ballots with a fixed rule. There is no agent "chair" and no agent-written synthesis: the outcome
and the dissent summary are produced by code.

Mahmoud OS has a council record with seats, modes `perspectives|models`, stages
`opinions → critiques → synthesis → complete`, a budget and a free-text synthesis (MOS workspace/models.py:40-66,
workspace/schemas.py:13-16, workspace/routes.py:43, 189-236). Its backend makes no model calls (the web client labels
backend councils "no provider call", MOS apps/web-mahmoud-os/src/workspace-live.ts:85) and has no voting, quorum or tie
rule. Agent Factory keeps the useful ideas (distinct model per seat, bounded calls per seat, recorded history) and adds
the decision rule it needs to gate a ticket.

### 7.2 Config schema

```toml
[council]
group = "council"                   # members eligible for seats
seats = 3                           # odd recommended; 3-7
diversity = "provider"              # model | runtime | provider (pairwise and against the implementer)
rounds = 1                          # 1 = independent vote; 2 = seats see anonymised round-1 ballots and may revise
quorum = 2                          # valid non-abstaining ballots required
approve_threshold = "2/3"           # fraction of valid ballots that must APPROVE (integer comparison)
escalate_is_veto = true             # any ESCALATE ballot blocks APPROVE
tie = "escalate"                    # escalate | changes   (changes only while cycles remain)
advisory_seats = 1                  # 0-3 non-deciding seats for free/low-tier members (D3); default 0
max_usd = 1.00                      # estimated council cost cap ((seats + advisory_seats) x rounds x reserve)
on_unaffordable = "escalate"        # escalate | signer
triggers = ["risk:high", "surface:security", "review:split-at-limit"]
mode = "replace-signer"             # replace-signer | after-signer | in-addition (directly triggered councils only)
appeal = true                       # a signer that ran and returned ESCALATE is appealed to the council (7.4)
post_dissent = true                 # comment the dissent summary on the PR (does not create review threads)

[groups.council]
policy = "priority"
members = [
  { name = "c-claude", runtime = "claude",   model = "opus",        provider = "anthropic", tier = "heavy" },
  { name = "c-codex",  runtime = "codex",    model = "gpt-6.1-sol", provider = "openai",    tier = "heavy" },
  { name = "c-hermes", runtime = "hermes",   profile = "solution-architect", provider = "openai", tier = "heavy" },
  { name = "c-gemini", runtime = "hermes",   profile = "gemini-pro", provider = "google", tier = "heavy" },  # example profile name
  { name = "c-oc",     runtime = "opencode", model = "opencode/deepseek-v4.1-flash-free", provider = "opencode", tier = "light", cost_rank = 0 },
]
```

**Advisory seats (owner decision D3).** A free or low-tier member (`tier = "light"` or `cost_rank = 0`, e.g. OpenCode
free) may sit on the council only as an advisory seat. Up to `advisory_seats` such seats are filled after the deciding
seats, from those members only, in policy order; deciding seats never use them. An advisory ballot is validated and
recorded (`council_votes.advisory = 1`, event `council.ballot {advisory: true}`) and shown in `council-<cycle>.md`, on
the board card and in the PR dissent comment, but it never counts toward `V`, `quorum` or `approve_threshold` and is
never a veto. Advisory seats need no diversity and are exempt from the `heavy` weight filter (5.3), which applies to
deciding seats only; an empty or failed advisory seat never blocks a council. With the example above and an
implementer from another provider (e.g. `oc-free`), the deciding seats are `c-claude`, `c-codex` and `c-gemini`
(`c-hermes` shares `c-codex`'s provider) and `c-oc` is the advisory seat; with `codex-sol` as implementer the OpenAI
members are excluded too, and the two remaining deciding seats still meet `quorum = 2`.

A template's `signoff` is a per-ticket rule that the global `mode` cannot weaken:

- `signer`: adds nothing; the global `triggers`, `mode` and `appeal` still apply to the ticket.
- `council`: the ticket is directly triggered (as if it matched `risk:high`); the global `mode` decides how.
- `signer+council`: the ticket is directly triggered **and** always handled as `in-addition`, whatever the global
  `mode` and whether or not another trigger also fired: the signer and the council both run at `signoff` and both
  must APPROVE. A signer ESCALATE goes to `needs-owner` without appeal (the council cannot overrule a required
  signer), and a high-risk ticket with no signer independent of the implementer (5.5) goes to `needs-owner` as today.
  The council is required, so `on_unaffordable = "signer"` does not apply: an unaffordable council → `needs-owner`.

`triggers` accepts `risk:<level>`, `surface:<s>` and `review:split-at-limit`; the signer appeal is not a trigger but
the separate `appeal` key, and config validation rejects `signer:escalate` in `triggers` with a message naming
`appeal`. Without a `[council]` table there is no council at all and a signer ESCALATE goes to `needs-owner` exactly
as today; config validation rejects a template with `signoff = "council"` or `"signer+council"` when no `[council]`
table exists.

### 7.3 Seat selection

Deciding seats are filled from `[council] group` in policy order, excluding advisory-only members (7.2), skipping
unhealthy members (5.4) and enforcing diversity:
each seat differs from the actual implementer and from every other seat under `diversity`. If fewer than `quorum`
seats can be filled, the council is not convened: `needs-owner` with reason `council cannot seat a quorum`. Infra
failures during voting fall back to the next eligible member exactly like any other role (5.4), so a rate-limited seat
is replaced rather than lost.

### 7.4 When the council replaces or adds to signoff

`mode` governs only **directly triggered** councils (`risk:*`, `surface:*`, template `signoff = "council"`); a
template's `signoff = "signer+council"` always means `in-addition` for its tickets (7.2). The signer appeal is governed
by `appeal` alone and applies in every mode.

| Trigger | `replace-signer` (default) | `after-signer` | `in-addition` |
|---|---|---|---|
| `risk:high`, `surface:<s>`, template `signoff = "council"` | council instead of signer; council seats satisfy SPEC §5 independence | signer first; council only if signer ESCALATEs | signer and council must both APPROVE |
| template `signoff = "signer+council"` (with or without another trigger) | signer and council must both APPROVE | same | same |
| Signer ESCALATE appeal (`appeal = true`) on a ticket with no direct trigger | council is the appeal | same | same |
| Signer ESCALATE on a directly triggered ticket | n/a (no signer ran; a council ESCALATE is never appealed); `signer+council` tickets: `needs-owner` | council (the mode itself; runs even with `appeal = false`); `signer+council` tickets: `needs-owner` | `needs-owner` (both approvals are required, so the council cannot overrule the signer) |
| `review:split-at-limit` | council decides whether the remaining CHANGES findings block landing | same | same |
| `forge council <ticket>` (from `needs-owner`) | council runs at `signoff` | same | same |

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
- An appeal that cannot be convened (fewer than `quorum` seats, 7.3, or over the cost cap, 7.6; `on_unaffordable =
  "signer"` does not apply because the signer already escalated) sends the ticket to `needs-owner` with reason
  `signer ESCALATE; appeal not convened: <reason>`.
- Every `needs-owner` note after an appeal carries both the signer's `Reason:` line and the council tally, so the
  owner reads one summary instead of two artifacts.
- A signer that is not independent of the implementer on a high-risk ticket is not an ESCALATE and is not appealed;
  it goes to `needs-owner` as today (AF pr5:orchestrator.py:313-326).

For `review:split-at-limit` the council prompt includes the CHANGES findings and asks whether they must be fixed
before landing. A CHANGES majority there cannot start a new cycle (none left); it becomes `needs-owner` with the tally.

### 7.5 Ballots, tally and outcomes

Seat artifact `council-<cycle>-<seat>.md` (agent-written, validated):

```
VERDICT: CHANGES
- src/agent_factory/land.py: merge is attempted before the review bot verdict for the new head is read.
```

Allowed words: `APPROVE`, `CHANGES` (needs at least one `- ` finding line), `ESCALATE` (needs a `Reason:` line),
`ABSTAIN`. Invalid or failed ballots are retried once (SPEC §4); a second failure counts as `absent`.

Tally (pure function, `council-<cycle>.md`, tool-written):

```
VERDICT: APPROVE approve=2 changes=1 escalate=0 abstain=0 absent=0 quorum=2 seats=3 advisory=1
```

Let `V` = APPROVE + CHANGES + ESCALATE ballots (valid, non-abstaining) from deciding seats. `advisory` counts the
advisory ballots, which are listed with their verdicts but never tallied (7.2).

1. `V < quorum` → **no quorum** → `needs-owner`.
2. `escalate_is_veto` and ESCALATE ≥ 1 → **ESCALATE** → `needs-owner`.
3. APPROVE / V ≥ `approve_threshold` → **APPROVE** → `land` (or, in `in-addition` mode and for template
   `signoff = "signer+council"` tickets, APPROVE only if the signer also approved).
4. CHANGES / V ≥ `approve_threshold` → **CHANGES** → `implement` (next cycle, capped by `max_cycles` in
   `Store.move()`; at the cap → `needs-owner`).
5. Otherwise **tie** → `tie = "escalate"`: `needs-owner`; `tie = "changes"`: as rule 4 while cycles remain.

The threshold is a fraction, not a float: `approve_threshold = "2/3"` (the default) and the tally compares integers,
`approve * 3 >= 2 * V`. A decimal such as `0.67` would reject a 2-of-3 vote (0.666... < 0.67), so config validation
(P0.1) accepts only `"n/d"` strings.

Worked examples with `seats=3, quorum=2, approve_threshold="2/3", escalate_is_veto=true`:

| Ballots (A/C/E/abstain/absent) | Outcome |
|---|---|
| 3/0/0/0/0 | APPROVE |
| 2/1/0/0/0 | APPROVE, one dissent recorded |
| 2/0/1/0/0 | ESCALATE (veto) |
| 1/2/0/0/0 | CHANGES |
| 1/1/0/0/1 | tie → `tie` rule |
| 1/0/0/1/1 | no quorum |

**Dissent.** Every ballot that differs from the outcome is listed in `council-<cycle>.md` with seat, member,
runtime/model and its first finding or reason line; events `council.ballot` (one per seat) and `council.result
{outcome, tally, dissent:[seat...]}`. With `post_dissent = true` the summary is posted as a PR comment.

**Round 2 (optional).** Seats receive the anonymised round-1 ballots (labels `seat A/B/C`, no member names) inside a
data block and vote again; only round-2 ballots are tallied. This is the Agent Factory counterpart of the opinions →
critiques stages in Mahmoud OS, at twice the cost, so it is off by default.

### 7.6 Cost cap

Estimate = `(seats + advisory_seats) × rounds × reserve_per_attempt_usd` (or the members' median observed cost when at least five
attempts exist). If the estimate exceeds `[council] max_usd` or the ticket's remaining budget, the council is not
convened: `on_unaffordable = "escalate"` → `needs-owner`; `"signer"` → the plain signer runs instead (only allowed when
the signer satisfies 5.5). Mahmoud OS bounds council calls the same way, "at most one opinion and one critique per
seat, plus one synthesis" (MOS workspace/schemas.py:132-134).

### 7.7 Interactions

| With | Behaviour |
|---|---|
| Reviewers | Unchanged; council never replaces the review panel, only signoff or a split at the limit. |
| Signer rule | Seats are diverse against the actual implementer; `replace-signer` satisfies SPEC §5 for high risk. |
| Landing gate | APPROVE moves to `land`; all SPEC §7 conditions still apply on the current head. A council approval is tied to the head it reviewed (`council.result.head`); if `land` pushes a new head after a base sync, the council does not re-run (verify and checks gate the sync), matching today's signer behaviour. |
| `max_cycles` | Council CHANGES is a normal return to implement. An appeal does not consume a cycle; its CHANGES is capped like any other return. |
| WAIT / `needs-owner` | Group WAIT applies to seats; tie, no quorum, veto and unaffordable go to `needs-owner` with the tally attached. |

### 7.8 Security

- Seats are read-only (`capability = read-only`, snapshot enforced). A seat that modifies the worktree is a violation
  and the council is not convened again for that head (`needs-owner`).
- Ballots from other seats (round 2) and all artifacts reach seats only inside nonce data blocks.
- A seat cannot introduce new candidates: verdict words are fixed; findings are text only.
- Cost bounded by 7.6 and by the ticket budget.

### 7.9 Data model, observability, CLI

- Table `council_votes(id, ticket_id, cycle, round, seat, advisory, member, attempt_id, verdict, outcome, head_sha,
  created_at)`.
- Artifacts: `council-<cycle>-<seat>.md` (and `council-<cycle>-r2-<seat>.md`), `council-<cycle>.md`.
- Events: `council.convened {trigger, mode, seats, estimate}`, `council.ballot`, `council.result`, `council.skipped
  {reason}`.
- Board: council card per ticket with seat grid (member, verdict), outcome, dissent, cost.
- CLI: `forge council <ticket>` (show tallies; from `needs-owner` it moves the ticket to `signoff` with a forced
  council), `forge council <ticket> --json`.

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

Optional re-rank: read-only role `skill-ranker` sees the top `2 × max_per_role` candidates as `name: description`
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
`docs/RUNTIMES-facts.md` before it is enabled (task S3).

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
- JEV: `skills_max` per template; council seats get the same skill set as the signer would.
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
    def list_skills(self) -> Sequence[SkillRecord]: ...          # name, description, body | None, sha256

class MemberDirectory(Protocol):
    def members(self, group: str) -> Sequence[Member] | None: ...

class BudgetLedger(Protocol):
    def reserve(self, ticket_id: str, usd: float) -> str | None: ...   # reservation id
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
skill is description-only. Source id `mahmoud-os`, trust `reference` by default.

### 9.5 Council and escalation mirror (Mirror)

- Council: `POST /api/v1/councils` with `mode = "models"`, one seat per member and `model_routes` = the seats'
  `runtime:model` strings (a models-mode council needs at least two distinct routes and exactly one seat per route,
  MOS workspace/schemas.py:77-97; seat fields MOS workspace/schemas.py:59-68; route MOS workspace/routes.py:139-163).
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
| AF → MOS | council seats (member labels, runtime:model), ballots (≤ 4000 chars each), tally | after a council |
| AF → MOS | escalation reason, ticket id, phase, PR number | on `needs-owner` |
| AF → MOS | reservation units | routing; release at terminal |
| MOS → AF | tier, planned workflow version id, explanation | routing |
| MOS → AF | skills (name, description, optional body) | index refresh |
| MOS → AF | decision status | only with `accept_decisions = true` |
| never | tokens, diffs, ticket bodies (unless `send_body`), logs, credentials | — |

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
        COUNCIL["council: seats, tally"]
    end
    subgraph conn["agent_factory.connectors (optional)"]
        MOS[mahmoud_os adapter]
    end
    ORCH --> JEV
    ORCH --> COUNCIL
    AGENT --> GROUPS
    AGENT --> SKILLS
    AGENT --> BUDGET
    ROLES --> SKILLS
    COUNCIL --> AGENT
    COUNCIL --> GROUPS
    JEV --> PROTO
    SKILLS --> PROTO
    BUDGET --> PROTO
    COUNCIL --> PROTO
    MOS -. implements .-> PROTO
    MOS -.->|HTTPS + token from env| MOSAPI[(Mahmoud OS API)]
    GROUPS --> STATE
    SKILLS --> STATE
    COUNCIL --> STATE
    BOARD[board] -. read only .-> STATE
    %% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)
    classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b
    classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155
    class BOARD,CLI,LAND,STATE available
    class AGENT,ORCH,ROLES,RT inpr
    class BUDGET,COUNCIL,GROUPS,JEV,MOS,PROTO,SKILLS designed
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
| P0.1 | Config schema for `groups`, `group_policy`, `skills`, `jev`, `council`, `budget`, `connectors`; `roles.<role>.group` | `config.py`, `tests/core/test_config_ext.py` | PR #3 | Every TOML block in this document parses; each unknown key raises `ConfigError` naming the key; a config without the new tables yields the same `Config` as today; fraction thresholds (`"2/3"`) parse exactly; `[council] appeal` defaults to `true`; `signer:escalate` in `triggers` raises `ConfigError` naming `appeal`; a template with `signoff = "council"` or `"signer+council"` and no `[council]` table raises `ConfigError`; without `[budget]` the limits are $3 ticket / $25 run / $50 day and a template `budget.usd` above `ticket_usd` raises; member `tier` defaults to `standard`; `[jev.weight]` and `advisory_seats` are validated |
| P0.2 | Reconcile panel/alternate keys between `config.py` and `roles.py` | `config.py`, `roles.py`, tests | PR #3, PR #5 | A config with a panel override and a signer alternate loads and `panel_for()` / `signer_settings()` use them |
| P0.3 | Schema v2: new columns and tables, v1 → v2 migration, `UPDATE_FIELDS += route, budget` | `state.py`, `tests/core/test_state_v2.py` | P0.1 | A v1 database migrates in place with all events kept; append-only triggers still reject UPDATE/DELETE; opening a v3 database fails with the existing message |
| P0.4 | `ext/protocols.py` with built-in no-op wiring; `run_role(..., member=None, skills=None)` | `ext/protocols.py`, `agent.py`, tests | P0.1 | Existing runtime/core suites pass unchanged; a fake CLI records identical argv with and without the new parameters |
| P0.5 | Built-in roles `council`, `router`, `skill-ranker`: verdict grammar, prompts, read-only capability | `roles.py`, `config.py` (`BUILTIN_ROLES`), `role_prompts/*.md`, tests | P0.1 | `validate_artifact` accepts every verdict example in this document and rejects unknown words, unknown keys and missing finding/reason lines |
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

### Phase 3: JEV routing and budgets (7 tasks)

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| J1 | Facts: labels, title prefix, optional triager `type=`/`size=` | `ext/jev.py`, `roles.py`, tests | P0.5 | Precedence table tests; labels never lower risk |
| J2 | Template matcher (specificity, strictest tie-break, safety override) and per-role task weight, `route.md`, `tickets.route` | `ext/jev.py`, `orchestrator.py`, tests | J1, G1 | The worked examples in 6.4, including their weights; the high-risk floor (no role below `standard`; planner, signer, council `heavy`) holds for every template; the complete 6.3 example, including `[jev.weight]`, passes validation and an unknown weight key (e.g. `triage`) raises `ConfigError`; editing or removing a template after routing (e.g. `signer+council` → `signer`) leaves the in-flight ticket's panel, signoff, weights and upgrade chain unchanged until `forge reroute`; one/none/many matches; the example config in 6.3 passes validation (every `upgrade_to` is stricter); property test: panel ⊇ baseline for every template and ticket |
| J3 | Apply route: groups per role, panel extra, signoff mode, `skills_max`, `max_cycles`, budget snapshot | `ext/jev.py`, `roles.py`, `orchestrator.py`, tests | J2, S2 | Lean ticket runs end to end with fake CLIs, its `light` roles on the cheapest member and planner/signer on the strongest |
| J4 | Upgrade at verify → review by diffstat, repeated to a fixed point | `ext/jev.py`, `orchestrator.py`, tests | J3 | A lean ticket with a 400-line diff gets the standard panel; a lean ticket with a 900-line diff ends on `critical` (two `route.upgraded` events, council signoff, `critical` budget and `max_cycles` on the ticket); the loop stops within (templates − 1) hops on every validated config; an upgrade from a custom `signer+council` template with extra reviewers to a lower-order `signer` template keeps both approvals and the reviewers (join); no downgrade path exists |
| J5 | Budget meters, cost normalisation, preflight, `forge budget` | `ext/budget.py`, `agent.py`, tests | J3 | Defaults $3 ticket / $25 run / $50 day when `[budget]` is absent, project overrides honoured; with an unpriced runtime and no `unknown_attempt_usd`, the ticket stops at its `budget.attempts` (infra fallbacks and retries counted) → `needs-owner` with the attempt count; ticket cap → `needs-owner` with spend in the note; run and daily caps → exit 3 with tickets untouched; Codex tokens priced from the configured table; an attempt with no reported cost and no price is `unpriced` (no built-in guess) and doctor warns |
| J6 | Optional router classifier; `forge route --explain`, `forge reroute` | `ext/jev.py`, tests | J2, P0.5 | Classifier pick outside matches ignored; reroute to a looser template refused without `--force` |
| J7 | Board: route column, upgrade marker, budget bars | `board.py`, tests | J5 | Board JSON snapshot |

### Phase 4: council (6 tasks)

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| C1 | Seat selection with diversity and the pure tally (quorum, threshold fraction, veto, tie) | `ext/council.py`, tests | G5 | Exhaustive table for 1-7 seats over all ballot mixes plus 0-3 advisory ballots of every verdict: advisory ballots never change the outcome, quorum or veto; a `light` or `cost_rank = 0` member never takes a deciding seat; integer comparison, no float rounding |
| C2 | Triggers and modes: replace-signer, after-signer, in-addition; the `appeal` flag; split-at-limit path review → signoff | `ext/council.py`, `orchestrator.py`, tests | C1, J3 | Each trigger reaches the council through existing transitions only (state tests assert no new keys in `TRANSITIONS`); default config (`replace-signer`, `appeal = true`): a low-risk ticket whose signer ESCALATEs convenes the council, APPROVE lands, ESCALATE → `needs-owner` with both reasons; `appeal = false` → `needs-owner` directly; a council ESCALATE is never appealed; in `in-addition` a triggered ticket's signer ESCALATE → `needs-owner`; an appeal CHANGES at `max_cycles` → `needs-owner`; an unconvenable appeal → `needs-owner` with `appeal not convened`; a template `signoff = "signer+council"` ticket under the default `replace-signer` mode, both with and without a `risk:high` trigger, runs the signer and the council and lands only when both APPROVE (signer ESCALATE → `needs-owner`, not appealed) |
| C3 | Execution: parallel read-only seats, ballots, tally artifact, dissent, events, optional round 2 | `ext/council.py`, `roles.py`, tests | C2 | 2-1 vote lands with the dissent recorded; 1-1-1 with ESCALATE → `needs-owner`; one valid ballot → no quorum |
| C4 | Cost cap and `on_unaffordable` | `ext/council.py`, `ext/budget.py`, tests | C3, J5 | Over-cap council not convened; signer fallback only when diverse |
| C5 | `forge council`, PR dissent comment, board council card | `ext/council.py`, `board.py`, tests | C3 | From `needs-owner`, `forge council T` moves to `signoff` and convenes |
| C6 | End-to-end high-risk ticket with fake CLIs on Windows, macOS, Linux CI | `tests/ext/test_council_e2e.py` | C1-C5 | Passes on the CI matrix; crash between ballots and tally resumes without duplicate ballots |

### Phase 5: Mahmoud OS connector (6 tasks)

Phase 5 also depends on the separate Mahmoud OS task that adds the scoped, expiring service token (owner decision D2);
M1 starts only after that task ships.

| ID | Title | Files | Depends on | Acceptance tests |
|---|---|---|---|---|
| M1 | Connector base: lazy import, urllib client, token from env, redacted logging, circuit breaker | `connectors/__init__.py`, `connectors/base.py`, tests | P0.4, MOS service-token task | Token never appears in DB, artifacts or logs (grep test); token re-read per call (rotation without restart); an expired token's 401 opens the circuit and the run continues on built-ins; disabled connector imports nothing |
| M2 | JEV adapter with mapping and sanitised payload | `connectors/mahmoud_os.py`, tests | M1, J2 | Stub server built from the cited schemas; body sent only with `send_body`; unmapped workflow → local route; a connector template looser than the built-in route (e.g. `standard` for a medium-risk `security` ticket) is ignored; an accepted connector route is joined with the built-in one, so its approvals, reviewers and weights are never lower |
| M3 | Skills adapter as an index source | `connectors/mahmoud_os.py`, tests | M1, S1 | Stub skills appear with source `mahmoud-os` and reference trust |
| M4 | Council and escalation mirror; optional decision polling | `connectors/mahmoud_os.py`, `orchestrator.py`, tests | M1, C3 | Mirror calls follow the forward-only stages; decisions act only while the connector is enabled with `escalations` in `use` and `accept_decisions = true`, never with the connector disabled; approved → resume, denied → decline, both logged |
| M5 | Allowance reserve/release | `connectors/mahmoud_os.py`, `ext/budget.py`, tests | M1, J5 | 422 maps to budget exhausted; release on landed/declined |
| M6 | `forge connector test`, doctor, board connector panel; equivalence test | CLI, `doctor.py`, `board.py`, tests | M1-M5 | With the server down, routes, skills and tallies equal a disabled connector except `connector.fallback` events |

Task counts: Phase 0: 6, Phase 1: 6, Phase 2: 6, Phase 3: 7, Phase 4: 6, Phase 5: 6 (37 total).

### 11.1 Risks

| Risk | Impact | Mitigation |
|---|---|---|
| The design edits files owned by in-flight PRs #3/#5/#2 (`state.py`, `config.py`, `roles.py`, `agent.py`, `orchestrator.py`, `board.py`) | Merge conflicts, rework | Start Phase 0 only after all three are merged; keep each phase's diffs to small hooks around new `ext/*` modules |
| Council cost (seats × rounds) | Spend spikes on high-risk tickets | Cost cap, ticket budget, default `rounds = 1`, triggers opt-in per template |
| Failure-signature false positives or misses | Needless fallbacks, or a capped provider retried | Classify only failed attempts; signatures configurable; `group.fallback` events visible on the board |
| Irrelevant or excessive skills | Worse output, larger prompts | `max_per_role`, `min_score`, char budgets, deny lists, board visibility per attempt |
| Third-party skill content used as instructions | Prompt injection with owner trust | `reference` trust by default for shared dirs, lock file, deny lists |
| Time-dependent decisions (cooldowns, round-robin) look nondeterministic | Hard-to-reproduce runs | Clock passed explicitly; every decision recorded as an event with its inputs |
| USD is notional for subscription CLIs | Budgets misread | Attempt meter as the hard bound; `cost_source` shown |
| The Mahmoud OS service token (D2) does not exist yet and expires | Phase 5 blocked until it ships; connector unusable while a token has lapsed | Phase 5 waits for the MOS task; token re-read per call; 401 opens the circuit and forge falls back to built-ins |
| Mahmoud OS API has no versioned contract for these routes | Adapter breaks silently | Contract stub tests pinned to cited schemas; schema checks on every response; fall back |

### 11.2 Decisions (owner, 2026-11-18)

| # | Decision | Where implemented |
|---|---|---|
| D1 | The council **replaces** the signer for high-risk tickets, with an appeal path when a signer escalates: `mode = "replace-signer"` and `appeal = true` are the defaults | 7.2, 7.4; tasks P0.1, C2 |
| D2 | Mahmoud OS will add a scoped, expiring service token (separate Mahmoud OS task). The connector reads it from the environment on every call and never stores it. Phase 5 depends on that task | 9.2, 12; Phase 5 note, task M1 |
| D3 | Free or low-tier models (e.g. OpenCode free) may sit on the council only as non-deciding **advisory** seats: their verdicts are recorded and shown, never counted toward quorum or the 2/3 threshold, and never a veto | 7.2, 7.3, 7.5, 7.6, 7.9; task C1 |
| D4 | Default budget caps: $3 per ticket, $25 per run, $50 per day, each overridable per project | 6.3, 6.7; tasks P0.1, J5 |
| D5 | JEV is the cost-aware router, in the owner's words: "JEV is for small rules and pre-defined rules; for decisions that need a heavy thinker it selects the best (strongest) model; for a small action or monitoring something it selects the lowest-cost one to save money." Routing outputs the pipeline template **and** a model tier per role by task weight | 6.1, 6.3, 6.4, 5.2, 5.3; tasks G1, J2, J3 |

### 11.3 Proposed defaults (proposed, owner may override)

| # | Topic | Proposed default | Where implemented |
|---|---|---|---|
| P1 | Step skipping | Templates never skip a step (confirmed rule): they may only add scrutiny, lower cycles and budgets, and choose groups and task weights | 1.2, 6.6 |
| P2 | Claude `--disable-slash-commands` | Behind `[runtimes.claude] exclusive_skills`, default off until verified with a real call (task S3) | 8.5; task S3 |
| P3 | Skill trust | Instructions: project `.claude/skills`, `~/.claude/skills` and Hermes skills; every other source (including `.forge/skills`) is reference only | 8.2; task S1 |
| P4 | Groups | Stay local to forge; no Mahmoud OS groups API yet | 9.6 |
| P5 | Mahmoud OS approve/deny | May resume or decline forge tickets only through the connector, and only while it is enabled with `escalations` in `use` (`accept_decisions` can turn it off) | 9.2, 9.5; task M4 |
| P6 | Per-model prices | The runtime's reported cost when available, else the config price table; no built-in price guesses | 6.7; task J5 |

---

## 12. Mahmoud OS facts not found

Searched in `services/api/src` (commit `08c89ca`), the web client and `plans/` of Mahmoud OS:

- Council voting, quorum, tie-breaking or dissent: none. Councils are stored records with stages and a synthesis text;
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
| JEV | Budgets | §2 attempts usage/cost | pr5:docs/RUNTIMES-facts.md:11-16 | allowance/models.py:14-64; allowance/routes.py:156-208 |
| Council | Signoff replacement/appeal | §3 signoff, §5 | pr5:orchestrator.py:313-326 | workspace/models.py:40-66; workspace/routes.py:43, 189-236 |
| Council | Split at cycle limit | §3 max_cycles | pr3:state.py:31-43, 409-421; pr5:orchestrator.py:299-311 | — |
| Council | Cost cap | §8 | new `ext/budget.py` | workspace/schemas.py:132-134 |
| Connector | Auth | — | new `connectors/base.py` | auth.py:108-123; authz.py:181 |
| Connector | JEV adapter | §9 sources (data out) | new `connectors/mahmoud_os.py` | bridge/routes.py:106-127, 155-228; bridge/schemas.py:10-42 |
| Connector | Skills adapter | — | same | catalog/routes.py:156-163; catalog/schemas.py:35-46 |
| Connector | Council mirror | §1 goal 5 (audit) | same | workspace/routes.py:139-163, 189-236; workspace/schemas.py:59-111 |
| Connector | Escalation mirror, decisions | §3 owner commands | same | governance/routes.py:58-125; governance/schemas.py:25-30, 79-83, 164-170; governance/service.py:45-60 |
| Connector | Allowance | — | same | allowance/routes.py:28-66, 139-208; allowance/service.py:126 |

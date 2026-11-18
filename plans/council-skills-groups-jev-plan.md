<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Plan: Council, Skill search, Agent groups and JEV routing

Design: [docs/design/council-skills-groups-jev.md](../docs/design/council-skills-groups-jev.md) (section 11 holds the
same plan with full acceptance tests). Status: proposed, not started.

## Decisions in force

1. One design document for all four extensions; build in phases.
2. Agent Factory ships its own lighter built-in versions. Mahmoud OS is an optional connector only; forge works fully
   without it and every connector call falls back to the built-in.
3. No new phases and no new transitions; routes may add scrutiny but never skip a step or shrink the baseline panel.

## Preconditions

- Integration PRs #2 (ops), #3 (core) and #5 (runtime) are merged; every phase edits files they introduce.
- Phase 0 reconciles the existing `roles.panel` / `roles.signer.alternate` mismatch between `config.py` and `roles.py`.
- Phase 5 depends on a separate Mahmoud OS task that adds a scoped, expiring service token (decision D2).

## Phases

| Phase | Scope | Tasks |
|---|---|---|
| 0 | Interfaces and config schema: new config tables, schema v2 migration, `ext/protocols.py`, new read-only roles (`council`, `router`, `skill-ranker`), SPEC/ARCHITECTURE updates | P0.1-P0.6 (6) |
| 1 | Agent groups: selection policies, member `tier` and task-weight selection, failure classifier, cooldowns, fallback inside `run_role`, WAIT in any phase, signer diversity from the actual implementer, CLI/doctor/board | G1-G6 (6) |
| 2 | Skill search: index, deterministic ranker, prompt include + verified native delivery, per-attempt recording, optional re-rank, lock file | S1-S6 (6) |
| 3 | JEV cost-aware routing and budgets: facts, template matcher, per-role model tier by task weight, apply route, diffstat upgrade to a fixed point, budget meters and caps, optional classifier, board | J1-J7 (7) |
| 4 | Council: seat selection, advisory seats for free/low-tier members, pure tally, triggers and modes, signer-ESCALATE `appeal` flag, execution and dissent, cost cap, CLI/board, end-to-end | C1-C6 (6) |
| 5 | Mahmoud OS connector: base client and circuit breaker, JEV, skills, council/escalation mirror, allowance, `forge connector test` and equivalence test | M1-M6 (6) |

Total: 37 tasks.

## Task list

| ID | Title | Depends on |
|---|---|---|
| P0.1 | Config schema for the new tables and `roles.<role>.group` | PR #3 |
| P0.2 | Reconcile panel/alternate config keys with roles.py | PR #3, PR #5 |
| P0.3 | Schema v2 migration (columns, tables, `UPDATE_FIELDS`) | P0.1 |
| P0.4 | `ext/protocols.py`, `run_role(member=, skills=)` with no behaviour change | P0.1 |
| P0.5 | Built-in roles `council`, `router`, `skill-ranker` with verdict grammar and prompts | P0.1 |
| P0.6 | SPEC §14 and ARCHITECTURE updates | P0.1-P0.5 |
| G1 | Member selection policies, sticky implementer, task-weight tier filter (`heavy` → strongest, `light` → cheapest) | P0.3 |
| G2 | Failure classifier (failed attempts only) | G1 |
| G3 | Member health, cooldowns, `forge groups reset` | G2 |
| G4 | Fallback in `run_role`, `infra` outcome, WAIT in any phase | G3 |
| G5 | Signer diversity from the actual implementer attempt | G4 |
| G6 | `forge groups`, doctor checks, board panel | G1-G5 |
| S1 | Skill index and restricted frontmatter reader; default trust per P3 | P0.3 |
| S2 | Deterministic ranker | S1 |
| S3 | Delivery per runtime (prompt include; native flags after real-call verification) | S2 |
| S4 | Per-attempt recording and `forge skills` | S3 |
| S5 | Optional skill-ranker agent | S4, P0.5 |
| S6 | Skills lock file, doctor, board | S4 |
| J1 | Ticket facts | P0.5 |
| J2 | Template matcher, per-role task weight with high-risk floor, `route.md` | J1, G1 |
| J3 | Apply route to roles, panel, signoff, skills, cycles, budget | J2, S2 |
| J4 | Diffstat upgrade at verify → review, repeated until no threshold of the resulting template is exceeded (lean + 900-line diff ends on `critical`) | J3 |
| J5 | Budget meters ($3 ticket / $25 run / $50 day defaults, per-project override; no built-in prices), preflight and `forge budget` | J3 |
| J6 | Optional router classifier, `forge route`, `forge reroute` | J2, P0.5 |
| J7 | Board route and budget views | J5 |
| C1 | Seat selection, advisory seats (never counted), pure tally | G5 |
| C2 | Triggers, modes and the `[council] appeal` flag (signer ESCALATE appealed in every mode); template `signer+council` always requires both approvals; via existing transitions | C1, J3 |
| C3 | Council execution, ballots, dissent, round 2 | C2 |
| C4 | Council cost cap | C3, J5 |
| C5 | `forge council`, PR dissent comment, board card | C3 |
| C6 | End-to-end council test on the CI matrix | C1-C5 |
| M1 | Connector base, scoped expiring token from env, circuit breaker | P0.4, MOS service-token task |
| M2 | Mahmoud OS JEV adapter | M1, J2 |
| M3 | Mahmoud OS skills adapter | M1, S1 |
| M4 | Council and escalation mirror; decision polling only while the connector is enabled | M1, C3 |
| M5 | Allowance reserve/release | M1, J5 |
| M6 | `forge connector test`, doctor, board, equivalence test | M1-M5 |

## Decisions (owner, 2026-11-18)

1. D1: the council replaces the signer for high-risk tickets; a signer ESCALATE is appealed to the council
   (`mode = "replace-signer"`, `appeal = true` by default).
2. D2: Mahmoud OS adds a scoped, expiring service token (separate MOS task); the connector reads it from the
   environment per call and never stores it; Phase 5 depends on that task.
3. D3: free or low-tier models sit on the council only as advisory seats: recorded and shown, never counted toward
   quorum or the 2/3 threshold, never a veto.
4. D4: default budget caps $3 per ticket, $25 per run, $50 per day, overridable per project.
5. D5: JEV is the cost-aware router: pre-defined rules first, then a model tier per role by task weight (heavy
   reasoning → strongest model; small action or monitoring → cheapest capable), output alongside the pipeline template.

## Proposed defaults (proposed, owner may override)

1. P1: templates never skip a step (confirmed rule).
2. P2: Claude `--disable-slash-commands` behind a flag, default off until verified.
3. P3: instruction-trust skill dirs are project `.claude/skills`, `~/.claude/skills` and Hermes skills; all others
   are reference only.
4. P4: groups stay local to forge (no Mahmoud OS groups API yet).
5. P5: Mahmoud OS approve/deny may resume or decline forge tickets only through the connector while it is enabled.
6. P6: per-model prices come from the runtime's reported cost when available, else a config price table; no built-in
   guesses.

<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Plan: Council, Skill search, Agent groups and JEV routing

Design: [docs/design/council-skills-groups-jev.md](../docs/design/council-skills-groups-jev.md) (section 11 holds the
same plan with full acceptance tests). Status: in progress; phase 0 (P0.1-P0.6), phase 1 (G1-G6), phase 2
(S1-S6), JEV (J1-J12) and the Mahmoud OS connector (M1-M6) built; J9's `roster` record arrives with the council
roster (P4.2), and the council step calls the connector's council mirror once P4.6 lands. Live status per
task:
[docs/assets/factory-status.toml](../docs/assets/factory-status.toml).

## Decisions in force

1. One design document for all four extensions; build in phases.
2. Agent Factory ships its own lighter built-in versions. Mahmoud OS is an optional connector only; forge works fully
   without it and every connector call falls back to the built-in.
3. No new phases and no new transitions; routes may add scrutiny but never skip a step or shrink the baseline panel.

## Preconditions

- Integration PRs #2 (ops), #3 (core) and #5 (runtime) are merged; every phase edits files they introduce.
- Phase 0 reconciles the existing `roles.panel` / `roles.signer.alternate` mismatch between `config.py` and `roles.py`.
- Phase 5 depends on a separate Mahmoud OS task that adds a scoped, expiring service token (decision D2). Phase 5 was
  built before it ships and works with any bearer token Mahmoud OS accepts (design 9.8).

## Phases

| Phase | Scope | Tasks |
|---|---|---|
| 0 | Interfaces and config schema: new config tables, schema v2 migration, `ext/protocols.py`, new read-only roles (`council`, `router`, `skill-ranker`), SPEC/ARCHITECTURE updates | P0.1-P0.6 (6) |
| 1 | Agent groups: selection policies, member `tier` and task-weight selection, failure classifier, cooldowns, fallback inside `run_role`, WAIT in any phase, signer diversity from the actual implementer, CLI/doctor/board | G1-G6 (6) |
| 2 | Skill search: index, deterministic ranker, prompt include + verified native delivery, per-attempt recording, optional re-rank, lock file | S1-S6 (6) |
| 3 | JEV cost-aware routing, budgets and the decision engine (D7): facts, template matcher, per-role model tier by task weight, apply route, diffstat upgrade to a fixed point, budget meters and caps, optional classifier, board; rule engine for every small decision, decision points (ask, risk bump, panel, council-needed, failure action, backoff, ...), constrained fallback, replay and zero-LLM test, `forge jev report` | J1-J12 (12) |
| 4 | Council by persona (D6): persona library with project override and aliases, roster rules by topic, seat assignment with same provider allowed and one independence guard, pure tally with scoped veto, advisory seats for free/low-tier members, triggers and modes, signer-ESCALATE `appeal` flag, execution and dissent, cost estimate and trimming, CLI/board, end-to-end | P4.1-P4.9 (9) |
| 5 | Mahmoud OS connector: base client and circuit breaker, JEV, skills, council/escalation mirror, allowance, `forge connector test` and equivalence test | M1-M6 (6) |

Total: 45 tasks.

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
| J8 | JEV rule engine: decision tables, semantics, decision record, rules snapshot hash, audit | J1, P0.3 |
| J9 | Decision points on the engine (ask-or-proceed, type/size, risk-bump, review-panel, council-needed, failure-action, wait-backoff, plus records for route, tier, budget, upgrade, skills, member, roster) | J8, J2, G4, S2 |
| J10 | Constrained fallback (allowed outputs, cheapest tier, cost caps, strict default, no retry; never for safety decisions) | J8, P0.5, J5 |
| J11 | Deterministic replay and zero-LLM lifecycle test | J9, J10 |
| J12 | `forge jev report` (proposed rules, read-only), `forge jev explain`, board JEV metrics | J10 |
| P4.1 | Persona library: 10 built-in personas, `+++` TOML front matter, project add/override from the base branch, aliases `pa`/`product-analyst` → `product-owner` | P0.1, P0.5 |
| P4.2 | Roster rules by topic: `when` matcher, union, surface floor, decisive set, default roster, seat bounds, constrained router pick, roster snapshot | P4.1, J2 |
| P4.3 | Seat assignment (same provider allowed, optional `require_distinct_providers`), independence guard on decisive seats, SPEC §5 floor, advisory personas | P4.2, G5 |
| P4.4 | Pure tally with scoped veto (in-scope CHANGES/ESCALATE veto, out-of-scope = dissent), required-seat quorum, advisory never counted | P4.1 |
| P4.5 | Council-needed as a JEV decision, modes and the `[council] appeal` flag (signer ESCALATE appealed in every mode); template `signer+council` always requires both approvals; via existing transitions | P4.3, P4.4, J3, J9 |
| P4.6 | Council execution: persona prompts + skills + artifacts per runtime, ballots, dissent, round 2 | P4.5, S2 |
| P4.7 | Council cost estimate, trimming (advisory, then optional) and `on_unaffordable` | P4.6, J5 |
| P4.8 | `forge council` / `personas` / `roster`, PR dissent comment, board card, doctor | P4.6 |
| P4.9 | End-to-end council test on the CI matrix (all-one-provider roster) | P4.1-P4.8 |
| M1 | Connector base, scoped expiring token from env, circuit breaker | P0.4, MOS service-token task |
| M2 | Mahmoud OS JEV adapter | M1, J2 |
| M3 | Mahmoud OS skills adapter | M1, S1 |
| M4 | Council and escalation mirror (`perspectives` mode); decision polling only while the connector is enabled | M1, P4.6 |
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
6. D6: council seats are personas (perspective and responsibility), not providers; the same provider and even the
   same model may fill several seats (`require_distinct_providers = false`). Deterministic roster rules pick the
   personas from the ticket's facts and JEV route; each persona vetoes only inside its mandate. Confirmed: "PA" is one
   persona `product-owner` (product owner / product analyst; aliases `product-analyst`, `pa`), separate from
   `business-analyst` and `project-manager`. Supersedes the first revision's provider-diversity council default, the
   `c-gemini` example seat, fixed `seats = 3`, `escalate_is_veto` and `council_votes`; D1 and D3 stand.
7. D7: JEV is the deterministic decision engine for every small decision (council needed or not, roster, panel,
   skills, ask or proceed, retry or escalate, backoff, member, route, tier, budget, upgrade, risk bumps). Pure TOML
   rule tables, zero model calls; a constrained, capped classifier only when no rule decides, low-impact decisions
   only, strict default on any invalid answer; every decision audited and replayable; `forge jev report` proposes
   rules, never edits them.

## Proposed defaults (proposed, owner may override)

1. P1: templates never skip a step (confirmed rule).
2. P2: Claude `--disable-slash-commands` behind a flag, default off until verified.
3. P3: instruction-trust skill dirs are project `.claude/skills`, `~/.claude/skills` and Hermes skills; all others
   are reference only.
4. P4: groups stay local to forge (no Mahmoud OS groups API yet).
5. P5: Mahmoud OS approve/deny may resume or decline forge tickets only through the connector while it is enabled.
6. P6: per-model prices come from the runtime's reported cost when available, else a config price table; no built-in
   guesses.
7. P7: one council independence guard: on high risk a decisive seat may not run on the implementer's exact
   runtime + model + profile (`allow_implementer_model = true` waives it); the SPEC §5 floor (one APPROVE from a
   different runtime or model when the council stands in for the high-risk signer) is not waivable without a SPEC
   change.
8. P8: built-in example rosters ship as package data and apply only without a project `[council.rosters]`; rosters
   are unions with a surface floor; 3-7 deciding seats; `quorum = 2` plus every required seat.
9. P9: an in-scope CHANGES or ESCALATE is a veto; an out-of-scope objection is dissent counted as a CHANGES vote.
10. P10: JEV fallback `llm` only for low-impact `ask-or-proceed`, `ticket-type`, `ticket-size`, `role-tier`,
    `wait-backoff`; `strict-default` for safety decisions (which reject `llm`) and for `route-template`, `skills`,
    `member`; $0.05 per fallback call, $1.00 per day; built-in tables end in catch-alls.

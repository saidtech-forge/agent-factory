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

## Phases

| Phase | Scope | Tasks |
|---|---|---|
| 0 | Interfaces and config schema: new config tables, schema v2 migration, `ext/protocols.py`, new read-only roles (`council`, `router`, `skill-ranker`), SPEC/ARCHITECTURE updates | P0.1-P0.6 (6) |
| 1 | Agent groups: selection policies, failure classifier, cooldowns, fallback inside `run_role`, WAIT in any phase, signer diversity from the actual implementer, CLI/doctor/board | G1-G6 (6) |
| 2 | Skill search: index, deterministic ranker, prompt include + verified native delivery, per-attempt recording, optional re-rank, lock file | S1-S6 (6) |
| 3 | JEV routing and budgets: facts, template matcher, apply route, diffstat upgrade to a fixed point, budget meters and caps, optional classifier, board | J1-J7 (7) |
| 4 | Council: seat selection and pure tally, triggers and modes, signer-ESCALATE `appeal` flag, execution and dissent, cost cap, CLI/board, end-to-end | C1-C6 (6) |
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
| G1 | Member selection policies and sticky implementer | P0.3 |
| G2 | Failure classifier (failed attempts only) | G1 |
| G3 | Member health, cooldowns, `forge groups reset` | G2 |
| G4 | Fallback in `run_role`, `infra` outcome, WAIT in any phase | G3 |
| G5 | Signer diversity from the actual implementer attempt | G4 |
| G6 | `forge groups`, doctor checks, board panel | G1-G5 |
| S1 | Skill index and restricted frontmatter reader | P0.3 |
| S2 | Deterministic ranker | S1 |
| S3 | Delivery per runtime (prompt include; native flags after real-call verification) | S2 |
| S4 | Per-attempt recording and `forge skills` | S3 |
| S5 | Optional skill-ranker agent | S4, P0.5 |
| S6 | Skills lock file, doctor, board | S4 |
| J1 | Ticket facts | P0.5 |
| J2 | Template matcher and `route.md` | J1, G1 |
| J3 | Apply route to roles, panel, signoff, skills, cycles, budget | J2, S2 |
| J4 | Diffstat upgrade at verify → review, repeated until no threshold of the resulting template is exceeded (lean + 900-line diff ends on `critical`) | J3 |
| J5 | Budget meters, preflight and `forge budget` | J3 |
| J6 | Optional router classifier, `forge route`, `forge reroute` | J2, P0.5 |
| J7 | Board route and budget views | J5 |
| C1 | Seat selection and pure tally | G5 |
| C2 | Triggers, modes and the `[council] appeal` flag (signer ESCALATE appealed in every mode); template `signer+council` always requires both approvals; via existing transitions | C1, J3 |
| C3 | Council execution, ballots, dissent, round 2 | C2 |
| C4 | Council cost cap | C3, J5 |
| C5 | `forge council`, PR dissent comment, board card | C3 |
| C6 | End-to-end council test on the CI matrix | C1-C5 |
| M1 | Connector base, token from env, circuit breaker | P0.4 |
| M2 | Mahmoud OS JEV adapter | M1, J2 |
| M3 | Mahmoud OS skills adapter | M1, S1 |
| M4 | Council and escalation mirror, optional decision polling | M1, C3 |
| M5 | Allowance reserve/release | M1, J5 |
| M6 | `forge connector test`, doctor, board, equivalence test | M1-M5 |

## Open questions for the owner

1. Council default: replace the signer for high risk, or add to it? Appeal a signer ESCALATE to the council before the
   owner? (recommended: `mode = "replace-signer"` for directly triggered tickets plus `appeal = true`, which appeals
   any signer that actually ran, independently of the mode)
2. Confirm no step skipping in templates.
3. Pass `--disable-slash-commands` to Claude so only forge-selected skills apply?
4. Trust level per skill directory (instructions vs reference).
5. Unattended authentication to Mahmoud OS: no service-token mechanism exists today.
6. Groups/teams API in Mahmoud OS planned, or keep groups local?
7. May decisions taken in the Mahmoud OS governance UI resume or decline forge tickets?
8. Default budgets and member price table.
9. May free or low-tier models hold council seats?
10. Expansion of "JEV".

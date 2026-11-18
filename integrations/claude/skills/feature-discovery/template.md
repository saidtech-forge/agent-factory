# Discovery: <feature name>

- **Date:** <YYYY-MM-DD>
- **Project:** <name>
- **Owner:** <name>
- **Status:** draft | interview done | final
- **Next step:** `/speckit-specify` with this file as input (or the project's equivalent)

## 1. The idea
- **In the owner's words:** <quote, verbatim>
- **Restated:** <1–2 sentences>
- **Goal and success measure:** <outcome, and how it is measured>

## 2. Scope
| In | Out (explicitly) |
|---|---|
| … | … |

Release target: <release / milestone>

## 3. Current system (evidence)
What exists today that this idea touches. Each row cites file:line, a doc, a query or a PR.

| Area | What exists | Evidence |
|---|---|---|

## 4. Impact map
Every part that changes, plus every caller and dependency that must be re-checked.

| Part | Change | Callers / dependents to re-check | Risk |
|---|---|---|---|

## 5. Users and roles
| Role | Can see | Can do | Plan / limits |
|---|---|---|---|

## 6. Journeys
One subsection per journey: the entry point, numbered steps, and the visible result.

## 7. Requirements
| ID | Requirement | Priority (must / should / later) | Source (owner answer / decision / evidence) |
|---|---|---|---|
| FR-1 | … | must | Q3 |

Non-functional requirements (performance, privacy, accessibility, …):

| ID | Requirement | Target |
|---|---|---|
| NFR-1 | … | … |

## 8. Acceptance criteria
| AC | For | Given / When / Then |
|---|---|---|
| AC-1 | FR-1 | Given …, when …, then … |

## 9. States and edge cases
| Case | Expected behaviour | AC |
|---|---|---|

## 10. Data
New and changed entities, fields, ownership, lifecycle, migration, sync and idempotency.

## 11. Security, privacy, compliance
Threats and mitigations, data flows (on the device, the server, third parties), the consent and policy text needed, and store labels.

## 12. Operations
Admin controls, configuration (database, not code), observability, feature flag, rollout and rollback.

## 13. Test plan
| Test | Type (unit / integration / API / e2e / device / manual) | Covers AC | Data |
|---|---|---|---|

Regression: <existing areas and tests that must stay green>

## 14. Coverage matrix
Every dimension in checklist.md gets exactly one status.

| # | Dimension | Status | Notes / evidence / reason |
|---|---|---|---|
| 1 | Goal and problem | covered | … |
| … | … | … | … |
| 30 | Acceptance and done | covered | … |

## 15. Interview log
| Q | Question | Options offered | Owner's answer (verbatim) | Date |
|---|---|---|---|---|

## 16. Decisions (engineering, no owner input needed)
| D | Decision | Reason | Alternatives rejected |
|---|---|---|---|

## 17. Open items
| Item | Default if not answered | Blocks? |
|---|---|---|

## 18. Adversarial review
| Finding | Verified? | Action taken |
|---|---|---|

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Fixed vocabularies shared by the extension config, the verdict grammar and the state schema.

Every list here is ordered where order means something: tiers and decision values run from least to most strict.
"""

from __future__ import annotations

from agent_factory.state import PHASES as PHASES  # `when = { phase = [...] }` names lifecycle phases

RISKS = ("low", "medium", "high")
SURFACES = ("ui", "security", "data", "infra")
TICKET_TYPES = ("feature", "fix", "docs", "refactor", "test", "chore", "ci", "perf")
TICKET_SIZES = ("xs", "s", "m", "l", "xl")

TIERS = ("light", "standard", "heavy")
GROUP_POLICIES = ("priority", "round-robin", "cheapest")
DIVERSITY = ("model", "runtime", "provider")
FAILURE_CLASSES = ("unavailable", "rate_limit", "credit", "auth")
ATTEMPT_OUTCOMES = ("ok", "invalid", "timeout", "violation", "infra")
SIGNER_VERDICTS = ("APPROVE", "ESCALATE")

SIGNOFF_MODES = ("signer", "council", "signer+council")
COUNCIL_MODES = ("replace-signer", "after-signer", "in-addition")
COUNCIL_TIES = ("escalate", "changes")
COUNCIL_PICKS = ("rules", "agent")
ON_UNAFFORDABLE = ("escalate", "signer")
REVIEW_TRIGGERS = ("split-at-limit",)

SKILL_TRUST = ("instructions", "reference")
# Built-in skill sources and their default trust (P3: only these three are instructions).
SKILL_SOURCES: dict[str, str] = {
    "project": "reference",
    "project-claude": "instructions",
    "claude": "instructions",
    "agents": "reference",
    "hermes": "instructions",
    "codex": "reference",
    "opencode": "reference",
    "mahmoud-os": "reference",
}
SKILL_MAP_KINDS = ("surface", "type", "role", "risk")

CONNECTORS = ("mahmoud-os",)
CONNECTOR_USES = ("jev", "skills", "council-mirror", "escalations", "allowance")
# Where the Mahmoud OS connector caches the project's skills for the `mahmoud-os` skill source (under the project root).
MOS_SKILLS_CACHE = (".forge", "state", "connectors", "mahmoud-os", "skills")

# Built-in council personas (7.3.1) with their veto scopes; the persona files themselves arrive with task P4.1.
BUILTIN_PERSONAS: dict[str, tuple[str, ...]] = {
    "solution-architect": ("architecture",),
    "product-owner": ("acceptance", "scope"),
    "business-analyst": ("rules",),
    "project-manager": ("delivery",),
    "security-engineer": ("security",),
    "qa-lead": ("tests",),
    "db-engineer": ("data",),
    "devops-sre": ("infra",),
    "ux-designer": ("ux",),
    "cost-finops": ("cost",),
}
PERSONA_ALIASES: dict[str, str] = {"product-analyst": "product-owner", "pa": "product-owner"}
SCOPE_WORDS = tuple(dict.fromkeys(scope for scopes in BUILTIN_PERSONAS.values() for scope in scopes))
# Example rosters that ship as package data and apply only without a project [council.rosters] (P8).
BUILTIN_ROSTERS = ("sensitive", "api-schema", "ui-journey", "pricing-billing", "infra", "general")
ROSTER_WHEN_KEYS = ("surfaces", "paths", "types", "risks", "labels", "routes")

# JEV decisions (6.9.1): impact and the default fallback mode (P10).
DECISION_IMPACT: dict[str, str] = {
    "ask-or-proceed": "low",
    "ticket-type": "low",
    "ticket-size": "low",
    "risk-bump": "safety",
    "route-template": "low",
    "role-tier": "low",
    "budget": "safety",
    "upgrade": "safety",
    "review-panel": "safety",
    "council-needed": "safety",
    "council-roster": "safety",
    "skills": "low",
    "member": "low",
    "failure-action": "safety",
    "wait-backoff": "low",
    "signoff-weight": "safety",
}
# `signoff-weight` values (W9): `light` = the cheapest capable member of the signer's group, `route` = the weight
# frozen in the ticket's route. Least strict first, like every decision's values.
SIGNOFF_WEIGHTS = ("light", "route")
DECISION_DEFAULT_FALLBACK: dict[str, str] = {
    decision: "llm"
    if decision in ("ask-or-proceed", "ticket-type", "ticket-size", "role-tier", "wait-backoff")
    else "strict-default"
    for decision in DECISION_IMPACT
}
DECISION_SEMANTICS = ("first-match", "most-specific", "strictest", "union")
DECISION_FALLBACKS = ("llm", "strict-default", "needs-owner")
DECISION_TIES = ("strictest", "first", "fallback")
WHEN_NUMBER_KEYS = (
    "lines_changed",
    "files_changed",
    "attempt",
    "cycle",
    "cost_usd",
    "budget_used",
    "healthy_members",
    "body_chars",
)
WHEN_LIST_KEYS = (
    "labels",
    "surfaces",
    "risk",
    "type",
    "size",
    "paths",
    "protected",
    "failure_class",
    "outcome",
    "phase",
    "role",
    "signer_verdict",
    "review",
    "signoff",
    "template",
    "template_missing",
    "text_any",
)
WHEN_COMPARATORS = ("lt", "le", "gt", "ge")

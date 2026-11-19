# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Extension points (design section 9.1) and their built-in implementations.

Each protocol is a place where an optional connector may answer instead of the built-in code. `None` from any
method always means "no answer": the caller then uses the built-in result. The council, the tally and every phase
decision stay built in; no connector can replace them.

Built-ins wired here: `NullRouter` (the rule router of section 6.4 arrives with task J2), `ConfigMemberDirectory`
(groups from `[groups]`), `LocalBudget` (in-memory reservations; the meters of 6.7 arrive with task J5) and
`NullMirror`. Skill sources are added with task S1.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from agent_factory.ext.settings import Member, Template

__all__ = [
    "Ballot",
    "BudgetLedger",
    "ConfigMemberDirectory",
    "CouncilOutcome",
    "ExtensionPoints",
    "LocalBudget",
    "Member",
    "MemberDirectory",
    "Mirror",
    "NullMirror",
    "NullRouter",
    "RouteDecision",
    "Router",
    "SkillRecord",
    "SkillSource",
    "Template",
    "TicketFacts",
    "builtin_extension_points",
]


@dataclass(frozen=True)
class TicketFacts:
    """Facts JEV routes on (6.2). `labels` and `paths` are untrusted or derived; they never lower `risk`."""

    risk: str | None
    surfaces: tuple[str, ...] = ()
    type: str = "feature"
    size: str = "m"
    labels: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class RouteDecision:
    template: str
    source: str
    weights: dict[str, str] = field(default_factory=dict)
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillRecord:
    name: str
    source: str
    description: str
    sha256: str
    body: str | None = None
    trust: str = "reference"


@dataclass(frozen=True)
class Ballot:
    seat: str
    persona: str
    verdict: str
    scope: tuple[str, ...] = ()
    advisory: bool = False
    member: str | None = None
    text: str = ""  # the ballot's reasoning, as mirrored to Mahmoud OS (9.5)


@dataclass(frozen=True)
class CouncilOutcome:
    outcome: str
    tally: dict[str, int] = field(default_factory=dict)
    dissent: tuple[str, ...] = ()


@runtime_checkable
class Router(Protocol):
    def route(self, facts: TicketFacts, templates: Sequence[Template]) -> RouteDecision | None: ...


@runtime_checkable
class SkillSource(Protocol):
    name: str

    def list_skills(self) -> Sequence[SkillRecord]: ...


@runtime_checkable
class MemberDirectory(Protocol):
    def members(self, group: str) -> Sequence[Member] | None: ...


@runtime_checkable
class BudgetLedger(Protocol):
    def reserve(self, ticket_id: str, usd: float) -> str | None: ...

    def release(self, reservation_id: str) -> None: ...


@runtime_checkable
class Mirror(Protocol):
    def council(self, ticket: Any, result: CouncilOutcome, ballots: Sequence[Ballot]) -> None: ...

    def escalation(self, ticket: Any, reason: str) -> str | None: ...

    def decision(self, decision_id: str) -> Literal["approved", "denied", "pending"] | None: ...


class NullRouter:
    """No routing opinion: every ticket keeps today's pipeline until the rule router (task J2) lands."""

    def route(self, facts: TicketFacts, templates: Sequence[Template]) -> RouteDecision | None:
        return None


class ConfigMemberDirectory:
    """Members of the `[groups.<name>]` tables of the project config."""

    def __init__(self, cfg: Any) -> None:
        self._groups = getattr(cfg, "groups", None) or {}

    def members(self, group: str) -> Sequence[Member] | None:
        found = self._groups.get(group)
        return tuple(found.members) if found is not None else None


class LocalBudget:
    """In-memory reservations used as a preflight hold; the local meters of 6.7 stay authoritative."""

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.reservations: dict[str, tuple[str, float]] = {}

    def reserve(self, ticket_id: str, usd: float) -> str | None:
        reservation_id = f"local-{next(self._ids)}"
        self.reservations[reservation_id] = (ticket_id, usd)
        return reservation_id

    def release(self, reservation_id: str) -> None:
        self.reservations.pop(reservation_id, None)


class NullMirror:
    """Mirrors nothing and never reports an external decision."""

    def council(self, ticket: Any, result: CouncilOutcome, ballots: Sequence[Ballot]) -> None:
        return None

    def escalation(self, ticket: Any, reason: str) -> str | None:
        return None

    def decision(self, decision_id: str) -> Literal["approved", "denied", "pending"] | None:
        return None


@dataclass(frozen=True)
class ExtensionPoints:
    router: Router
    members: MemberDirectory
    budget: BudgetLedger
    mirror: Mirror
    skill_sources: tuple[SkillSource, ...] = ()


def builtin_extension_points(cfg: Any) -> ExtensionPoints:
    """The built-in wiring. Connectors (task M1 onwards) may replace individual points, never the whole set."""
    return ExtensionPoints(
        router=NullRouter(),
        members=ConfigMemberDirectory(cfg),
        budget=LocalBudget(),
        mirror=NullMirror(),
    )

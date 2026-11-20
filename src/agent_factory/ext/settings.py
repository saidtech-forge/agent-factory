# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Validated settings of the extension tables: `[groups]`, `[group_policy]`, `[skills]`, `[jev]`, `[council]`,
`[budget]` and `[connectors]` (design sections 5.2, 6.3, 6.7, 6.9.2, 7.2, 8.2 and 9.2).

`parse_extensions()` is called by `agent_factory.config.parse_config()` with its reader, so every problem is a
`ConfigError` naming the table and key. Every table is optional; without it the defaults below apply, and a config
without any extension table behaves exactly as before.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_factory.ext import vocab

DEFAULT_WEIGHTS: dict[str, str] = {
    "triager": "light",
    "router": "light",
    "skill-ranker": "light",
    "planner": "heavy",
    "implementer": "standard",
    "reviewer-*": "standard",
    "signer": "heavy",
    "council": "heavy",
}
UUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
DEFAULT_SKILL_SOURCES = ("project", "project-claude", "claude", "hermes", "agents")
DEFAULT_TRIGGERS = ("risk:high", "surface:security", "review:split-at-limit")


class Reader(Protocol):
    """The subset of `agent_factory.config._Reader` used here."""

    def fail(self, message: str) -> Exception: ...
    def only_keys(self, data: dict, allowed: set[str], where: str) -> None: ...
    def string(self, data: dict, key: str, where: str, default: str | None) -> str | None: ...
    def integer(self, data: dict, key: str, where: str, default: int, minimum: int) -> int: ...
    def boolean(self, data: dict, key: str, where: str, default: bool) -> bool: ...
    def string_list(self, data: dict, key: str, where: str, default: list[str]) -> list[str]: ...


# ---------------------------------------------------------------------------------------------------------------
# Settings records


@dataclass(frozen=True)
class Member:
    name: str
    runtime: str
    group: str = ""
    model: str | None = None
    profile: str | None = None
    provider: str = ""
    cost_rank: int | None = None
    tier: str = "standard"
    price: dict[str, float] | None = None


@dataclass(frozen=True)
class GroupSettings:
    name: str
    members: tuple[Member, ...]
    policy: str = "priority"
    sticky: bool = False
    max_fallbacks: int = 2
    diversity: str = "model"


@dataclass(frozen=True)
class GroupPolicy:
    rate_limit_minutes: int = 60
    credit_hours: int = 24
    signatures: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)


@dataclass(frozen=True)
class SkillSourceSettings:
    name: str
    trust: str
    path: str | None = None


@dataclass(frozen=True)
class SkillsSettings:
    enabled: bool = True
    sources: tuple[str, ...] = DEFAULT_SKILL_SOURCES
    max_per_role: int = 3
    max_chars: int = 24_000
    max_chars_per_skill: int = 8_000
    min_score: int = 10
    rerank: bool = False
    lock: bool = False
    source: dict[str, SkillSourceSettings] = field(
        default_factory=lambda: {name: SkillSourceSettings(name, trust) for name, trust in vocab.SKILL_SOURCES.items()}
    )
    pin: dict[str, tuple[str, ...]] = field(default_factory=dict)
    allow: dict[str, tuple[str, ...]] = field(default_factory=dict)
    deny: tuple[str, ...] = ()
    map: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Template:
    name: str
    order: int
    trust_labels: bool = False
    match: dict[str, tuple[str, ...]] = field(default_factory=dict)
    any_surface: tuple[str, ...] = ()
    groups: dict[str, str] = field(default_factory=dict)
    panel_extra: tuple[str, ...] = ()
    signoff: str = "signer"
    weight: dict[str, str] = field(default_factory=dict)
    skills_max: int | None = None
    max_cycles: int | None = None
    budget: dict[str, float | int] = field(default_factory=dict)
    upgrade_if: dict[str, Any] = field(default_factory=dict)
    upgrade_to: str | None = None


@dataclass(frozen=True)
class EngineSettings:
    fallback_weight: str = "light"
    fallback_max_usd: float = 0.05
    fallback_daily_usd: float = 1.00
    text_rules_max: int = 1


@dataclass(frozen=True)
class DecisionRule:
    id: str
    when: dict[str, Any]
    then: str | tuple[str, ...]


@dataclass(frozen=True)
class DecisionTable:
    decision: str
    impact: str
    semantics: str
    values: tuple[str, ...]
    default: str | tuple[str, ...]
    fallback: str
    tie: str = "strictest"
    trust_labels: bool = False
    rules: tuple[DecisionRule, ...] = ()


@dataclass(frozen=True)
class JevSettings:
    enabled: bool = False  # true when the config has a [jev] table: forge then routes and decides through JEV
    default_template: str = "standard"
    on_ambiguous: str = "strictest"
    classifier: bool = False
    labels: dict[str, dict[str, str]] = field(default_factory=dict)
    weight: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    templates: dict[str, Template] = field(default_factory=dict)
    engine: EngineSettings = field(default_factory=EngineSettings)
    decisions: dict[str, DecisionTable] = field(default_factory=dict)


@dataclass(frozen=True)
class Roster:
    name: str
    order: int
    required: tuple[str, ...]
    lead: str
    optional: tuple[str, ...] = ()
    when: dict[str, tuple[str, ...]] = field(default_factory=dict)
    trust_labels: bool = False


@dataclass(frozen=True)
class CouncilSettings:
    group: str | None = None
    personas_dir: str = ".forge/council/personas"
    default_roster: str = "general"
    baseline: tuple[str, ...] = ()
    min_seats: int = 3
    max_seats: int = 7
    pick: str = "rules"
    require_distinct_providers: bool = False
    allow_implementer_model: bool = False
    rounds: int = 1
    quorum: int = 2
    approve_threshold: tuple[int, int] = (2, 3)
    scoped_veto: bool = True
    tie: str = "escalate"
    advisory_seats: int = 0
    max_usd: float = 1.50
    on_unaffordable: str = "escalate"
    triggers: tuple[str, ...] = DEFAULT_TRIGGERS
    mode: str = "replace-signer"
    appeal: bool = True
    post_dissent: bool = True
    rosters: dict[str, Roster] = field(default_factory=dict)
    assign: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class BudgetSettings:
    ticket_usd: float = 3.0
    ticket_attempts: int = 60
    run_usd: float = 25.0
    daily_usd: float = 50.0
    reserve_per_attempt_usd: float = 0.25
    unknown_attempt_usd: float | None = None
    configured: bool = False  # true when the config has a [budget] table


@dataclass(frozen=True)
class MahmoudOSConnector:
    enabled: bool = False
    base_url: str | None = None
    token_env: str = "FORGE_MOS_TOKEN"
    token_keyring: str | None = None  # keyring service read when the environment variable is empty
    project_id: str | None = None
    timeout_seconds: int = 10
    use: tuple[str, ...] = vocab.CONNECTOR_USES
    send_body: bool = False
    accept_decisions: bool = True
    workflow_template: dict[str, str] = field(default_factory=dict)
    ledger_id: str | None = None
    units_per_usd: int | None = None


@dataclass(frozen=True)
class Extensions:
    groups: dict[str, GroupSettings]
    group_policy: GroupPolicy
    skills: SkillsSettings
    jev: JevSettings
    council: CouncilSettings | None
    budget: BudgetSettings
    connectors: dict[str, MahmoudOSConnector]


# ---------------------------------------------------------------------------------------------------------------
# Small validators


def canonical_persona(name: str) -> str | None:
    """Canonical built-in persona name for a name or alias (`pa`, `product-analyst` -> `product-owner`)."""
    if name in vocab.BUILTIN_PERSONAS:
        return name
    return vocab.PERSONA_ALIASES.get(name)


def _table(reader: Reader, data: dict, key: str, where: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise reader.fail(f"{where} must be a table")
    return value


def _choice(reader: Reader, data: dict, key: str, where: str, options: tuple[str, ...], default: str) -> str:
    value = data.get(key, default)
    if value not in options:
        raise reader.fail(f"{where}.{key} must be one of {', '.join(options)}")
    return value


def _number(
    reader: Reader, data: dict, key: str, where: str, default: float | None, *, positive: bool = False
) -> float | None:
    value = data.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise reader.fail(f"{where}.{key} must be a number")
    if positive and value <= 0:
        raise reader.fail(f"{where}.{key} must be > 0")
    if value < 0:
        raise reader.fail(f"{where}.{key} must be >= 0")
    return float(value)


def _bounded(reader: Reader, data: dict, key: str, where: str, default: int, low: int, high: int) -> int:
    value = reader.integer(data, key, where, default, low)
    if value > high:
        raise reader.fail(f"{where}.{key} must be <= {high}")
    return value


def _values(reader: Reader, data: dict, key: str, where: str, options: tuple[str, ...]) -> tuple[str, ...]:
    """A list whose items come from a fixed vocabulary (an empty list is allowed)."""
    value = data.get(key, [])
    if not isinstance(value, list) or any(item not in options for item in value):
        raise reader.fail(f"{where}.{key} must list values from {', '.join(options)}")
    return tuple(value)


def _role_keys(reader: Reader, table: dict, where: str, roles: tuple[str, ...]) -> None:
    known = (*roles, "reviewer-*")
    for key in table:
        if key not in known:
            raise reader.fail(f"{where}: unknown role {key!r} (known: {', '.join(known)})")


def _weights(reader: Reader, table: Any, where: str, roles: tuple[str, ...]) -> dict[str, str]:
    if not isinstance(table, dict):
        raise reader.fail(f"{where} must be a table")
    _role_keys(reader, table, where, roles)
    for key, value in table.items():
        if value not in vocab.TIERS:
            raise reader.fail(f"{where}.{key} must be one of {', '.join(vocab.TIERS)}")
    return dict(table)


def _unique_order(reader: Reader, where: str, order: int, seen: dict[int, str], name: str) -> None:
    if order in seen:
        raise reader.fail(f"{where}.order {order} is already used by {seen[order]}")
    seen[order] = name


# ---------------------------------------------------------------------------------------------------------------
# [groups] and [group_policy]

_GROUP_KEYS = {"policy", "sticky", "max_fallbacks", "diversity", "members"}
_MEMBER_KEYS = {"name", "runtime", "model", "profile", "provider", "cost_rank", "tier", "price"}
_PRICE_KEYS = {"input_per_mtok", "output_per_mtok", "cache_read_per_mtok", "cache_write_per_mtok"}


def _member(reader: Reader, raw: Any, where: str, group: str, known_runtimes: set[str]) -> Member:
    if not isinstance(raw, dict):
        raise reader.fail(f"{where} must be a table")
    reader.only_keys(raw, _MEMBER_KEYS, where)
    if "name" not in raw:
        raise reader.fail(f"{where}.name is required")
    if "runtime" not in raw:
        raise reader.fail(f"{where}.runtime is required")
    runtime = reader.string(raw, "runtime", where, None)
    if runtime not in known_runtimes:
        raise reader.fail(f"{where}.runtime: unknown runtime {runtime!r}")
    price = None
    if "price" in raw:
        price_table = raw["price"]
        if not isinstance(price_table, dict):
            raise reader.fail(f"{where}.price must be a table")
        reader.only_keys(price_table, _PRICE_KEYS, f"{where}.price")
        price = {key: _number(reader, price_table, key, f"{where}.price", 0.0) for key in sorted(price_table)}
    return Member(
        name=str(reader.string(raw, "name", where, None)),
        runtime=str(runtime),
        group=group,
        model=reader.string(raw, "model", where, None),
        profile=reader.string(raw, "profile", where, None),
        provider=str(reader.string(raw, "provider", where, runtime)),
        cost_rank=reader.integer(raw, "cost_rank", where, 0, 0) if "cost_rank" in raw else None,
        tier=_choice(reader, raw, "tier", where, vocab.TIERS, "standard"),
        price=price,
    )


def _groups(reader: Reader, data: dict, known_runtimes: set[str]) -> dict[str, GroupSettings]:
    groups: dict[str, GroupSettings] = {}
    seen_members: set[str] = set()
    for name, raw in _table(reader, data, "groups", "[groups]").items():
        where = f"groups.{name}"
        if not isinstance(raw, dict):
            raise reader.fail(f"[{where}] must be a table")
        reader.only_keys(raw, _GROUP_KEYS, f"[{where}]")
        members_raw = raw.get("members", [])
        if not isinstance(members_raw, list) or not members_raw:
            raise reader.fail(f"{where}.members must list at least one member")
        members = tuple(
            _member(reader, item, f"{where}.members[{index}]", name, known_runtimes)
            for index, item in enumerate(members_raw)
        )
        for member in members:
            if member.name in seen_members:
                raise reader.fail(
                    f"{where}: member name {member.name!r} is used twice (names are unique across groups)"
                )
            seen_members.add(member.name)
        groups[name] = GroupSettings(
            name=name,
            members=members,
            policy=_choice(reader, raw, "policy", where, vocab.GROUP_POLICIES, "priority"),
            sticky=reader.boolean(raw, "sticky", where, False),
            max_fallbacks=_bounded(reader, raw, "max_fallbacks", where, 2, 0, 5),
            diversity=_choice(reader, raw, "diversity", where, vocab.DIVERSITY, "model"),
        )
    return groups


def _group_policy(reader: Reader, data: dict, known_runtimes: set[str]) -> GroupPolicy:
    raw = _table(reader, data, "group_policy", "[group_policy]")
    reader.only_keys(raw, {"rate_limit_minutes", "credit_hours", "signatures"}, "[group_policy]")
    signatures: dict[str, dict[str, tuple[str, ...]]] = {}
    for runtime, table in _table(reader, raw, "signatures", "[group_policy.signatures]").items():
        where = f"group_policy.signatures.{runtime}"
        if runtime not in known_runtimes:
            raise reader.fail(f"group_policy.signatures: unknown runtime {runtime!r}")
        if not isinstance(table, dict):
            raise reader.fail(f"[{where}] must be a table")
        reader.only_keys(table, set(vocab.FAILURE_CLASSES), f"[{where}]")
        signatures[runtime] = {}
        for failure_class in table:
            patterns = reader.string_list(table, failure_class, where, [])
            for pattern in patterns:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise reader.fail(
                        f"{where}.{failure_class}: {pattern!r} is not a valid regular expression ({exc})"
                    ) from exc
            signatures[runtime][failure_class] = tuple(patterns)
    return GroupPolicy(
        rate_limit_minutes=reader.integer(raw, "rate_limit_minutes", "group_policy", 60, 1),
        credit_hours=reader.integer(raw, "credit_hours", "group_policy", 24, 1),
        signatures=signatures,
    )


# ---------------------------------------------------------------------------------------------------------------
# [budget]

_BUDGET_KEYS = {
    "ticket_usd",
    "ticket_attempts",
    "run_usd",
    "daily_usd",
    "reserve_per_attempt_usd",
    "unknown_attempt_usd",
}


def _budget(reader: Reader, data: dict) -> BudgetSettings:
    raw = _table(reader, data, "budget", "[budget]")
    reader.only_keys(raw, _BUDGET_KEYS, "[budget]")
    defaults = BudgetSettings()
    return BudgetSettings(
        ticket_usd=_number(reader, raw, "ticket_usd", "budget", defaults.ticket_usd, positive=True),
        ticket_attempts=reader.integer(raw, "ticket_attempts", "budget", defaults.ticket_attempts, 1),
        run_usd=_number(reader, raw, "run_usd", "budget", defaults.run_usd, positive=True),
        daily_usd=_number(reader, raw, "daily_usd", "budget", defaults.daily_usd, positive=True),
        reserve_per_attempt_usd=_number(reader, raw, "reserve_per_attempt_usd", "budget", 0.25),
        unknown_attempt_usd=_number(reader, raw, "unknown_attempt_usd", "budget", None),
        configured="budget" in data,
    )


# ---------------------------------------------------------------------------------------------------------------
# [skills]

_SKILLS_KEYS = {
    "enabled",
    "sources",
    "max_per_role",
    "max_chars",
    "max_chars_per_skill",
    "min_score",
    "rerank",
    "lock",
    "source",
    "pin",
    "allow",
    "deny",
    "map",
}


def _skill_lists(reader: Reader, raw: dict, key: str, roles: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    table = _table(reader, raw, key, f"[skills.{key}]")
    _role_keys(reader, table, f"skills.{key}", roles)
    return {role: tuple(reader.string_list(table, role, f"skills.{key}", [])) for role in table}


def _skill_map(reader: Reader, raw: dict, roles: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    vocabularies = {
        "surface": vocab.SURFACES,
        "type": vocab.TICKET_TYPES,
        "risk": vocab.RISKS,
        "role": (*roles, "reviewer-*"),
    }
    flat: dict[str, Any] = {}
    for key, value in _table(reader, raw, "map", "[skills.map]").items():
        if isinstance(value, dict):  # surface.security = [...] is a dotted key: {"surface": {"security": [...]}}
            flat.update({f"{key}.{sub}": item for sub, item in value.items()})
        else:
            flat[key] = value
    out: dict[str, tuple[str, ...]] = {}
    for key in flat:
        kind, _, item = key.partition(".")
        if kind not in vocab.SKILL_MAP_KINDS or item not in vocabularies[kind]:
            raise reader.fail(f"skills.map: unknown key {key!r} (use surface.*, type.*, role.* or risk.*)")
        out[key] = tuple(reader.string_list(flat, key, "skills.map", []))
    return out


def _skills(reader: Reader, data: dict, roles: tuple[str, ...]) -> SkillsSettings:
    raw = _table(reader, data, "skills", "[skills]")
    reader.only_keys(raw, _SKILLS_KEYS, "[skills]")
    source = {name: SkillSourceSettings(name, trust) for name, trust in vocab.SKILL_SOURCES.items()}
    for name, table in _table(reader, raw, "source", "[skills.source]").items():
        where = f"skills.source.{name}"
        if not isinstance(table, dict):
            raise reader.fail(f"[{where}] must be a table")
        reader.only_keys(table, {"path", "trust"}, f"[{where}]")
        builtin = vocab.SKILL_SOURCES.get(name)
        path = reader.string(table, "path", where, None)
        if builtin is None and path is None:
            raise reader.fail(f"{where}.path is required for a source that is not built in")
        if name == "mahmoud-os" and path is not None:
            raise reader.fail(f"{where}.path is not allowed: the Mahmoud OS connector serves this source")
        trust = _choice(reader, table, "trust", where, vocab.SKILL_TRUST, builtin or "reference")
        source[name] = SkillSourceSettings(name, trust, path)
    sources = tuple(reader.string_list(raw, "sources", "skills", list(DEFAULT_SKILL_SOURCES)))
    for name in sources:
        if name not in source:
            raise reader.fail(f"skills.sources: unknown source {name!r} (add a [skills.source.{name}] table)")
    if len(set(sources)) != len(sources):
        raise reader.fail("skills.sources must not repeat a source")
    deny = _table(reader, raw, "deny", "[skills.deny]")
    reader.only_keys(deny, {"names"}, "[skills.deny]")
    return SkillsSettings(
        enabled=reader.boolean(raw, "enabled", "skills", True),
        sources=sources,
        max_per_role=_bounded(reader, raw, "max_per_role", "skills", 3, 0, 10),
        max_chars=reader.integer(raw, "max_chars", "skills", 24_000, 1),
        max_chars_per_skill=reader.integer(raw, "max_chars_per_skill", "skills", 8_000, 1),
        min_score=reader.integer(raw, "min_score", "skills", 10, 0),
        rerank=reader.boolean(raw, "rerank", "skills", False),
        lock=reader.boolean(raw, "lock", "skills", False),
        source=source,
        pin=_skill_lists(reader, raw, "pin", roles),
        allow=_skill_lists(reader, raw, "allow", roles),
        deny=tuple(reader.string_list(deny, "names", "skills.deny", [])),
        map=_skill_map(reader, raw, roles),
    )


# ---------------------------------------------------------------------------------------------------------------
# [jev]: templates, weights, labels

_JEV_KEYS = {"default_template", "on_ambiguous", "classifier", "labels", "weight", "templates", "engine", "decisions"}
_TEMPLATE_KEYS = {
    "order",
    "trust_labels",
    "match",
    "any_surface",
    "groups",
    "panel_extra",
    "signoff",
    "weight",
    "skills_max",
    "max_cycles",
    "budget",
    "upgrade_if",
    "upgrade_to",
}
_MATCH_VOCAB = {
    "risk": vocab.RISKS,
    "size": vocab.TICKET_SIZES,
    "type": vocab.TICKET_TYPES,
    "surfaces": vocab.SURFACES,
}


@dataclass
class _Context:
    roles: tuple[str, ...]
    known_runtimes: set[str]
    max_cycles: int
    groups: dict[str, GroupSettings]
    budget: BudgetSettings
    has_council: bool
    project_root: Path


def _template(reader: Reader, name: str, raw: Any, ctx: _Context) -> Template:
    where = f"jev.templates.{name}"
    if not isinstance(raw, dict):
        raise reader.fail(f"[{where}] must be a table")
    reader.only_keys(raw, _TEMPLATE_KEYS, f"[{where}]")
    if "order" not in raw:
        raise reader.fail(f"{where}.order is required (lower = stricter, unique)")
    match = _table(reader, raw, "match", f"{where}.match")
    reader.only_keys(match, set(_MATCH_VOCAB), f"{where}.match")
    groups = _table(reader, raw, "groups", f"{where}.groups")
    _role_keys(reader, groups, f"{where}.groups", ctx.roles)
    for role, group in groups.items():
        if group not in ctx.groups:
            raise reader.fail(f"{where}.groups.{role}: unknown group {group!r}")
    reviewers = tuple(r for r in ctx.roles if r.startswith("reviewer-"))
    panel_extra = tuple(reader.string_list(raw, "panel_extra", where, []))
    unknown_reviewers = sorted(set(panel_extra) - set(reviewers))
    if unknown_reviewers:
        raise reader.fail(f"{where}.panel_extra: unknown reviewer(s) {', '.join(unknown_reviewers)}")
    signoff = _choice(reader, raw, "signoff", where, vocab.SIGNOFF_MODES, "signer")
    if signoff != "signer" and not ctx.has_council:
        raise reader.fail(f'{where}: signoff = "{signoff}" needs a [council] table')
    max_cycles = None
    if "max_cycles" in raw:
        max_cycles = reader.integer(raw, "max_cycles", where, 1, 1)
        if max_cycles > ctx.max_cycles:
            raise reader.fail(f"{where}.max_cycles must be <= [defaults] max_cycles ({ctx.max_cycles})")
    return Template(
        name=name,
        order=reader.integer(raw, "order", where, 0, 0),
        trust_labels=reader.boolean(raw, "trust_labels", where, False),
        match={
            key: _values(reader, match, key, f"{where}.match", options)
            for key, options in _MATCH_VOCAB.items()
            if key in match
        },
        any_surface=_values(reader, raw, "any_surface", where, vocab.SURFACES),
        groups=dict(groups),
        panel_extra=panel_extra,
        signoff=signoff,
        weight=_weights(reader, raw.get("weight", {}), f"{where}.weight", ctx.roles),
        skills_max=_bounded(reader, raw, "skills_max", where, 0, 0, 10) if "skills_max" in raw else None,
        max_cycles=max_cycles,
        budget=_template_budget(reader, raw, where, ctx.budget),
        upgrade_if=_upgrade_if(reader, raw, where),
        upgrade_to=reader.string(raw, "upgrade_to", where, None),
    )


def _template_budget(reader: Reader, raw: dict, where: str, budget: BudgetSettings) -> dict[str, float | int]:
    table = _table(reader, raw, "budget", f"{where}.budget")
    reader.only_keys(table, {"usd", "attempts"}, f"{where}.budget")
    out: dict[str, float | int] = {}
    if "usd" in table:
        usd = _number(reader, table, "usd", f"{where}.budget", None, positive=True)
        if usd > budget.ticket_usd:
            raise reader.fail(f"{where}.budget.usd must be <= [budget] ticket_usd ({budget.ticket_usd})")
        out["usd"] = usd
    if "attempts" in table:
        attempts = reader.integer(table, "attempts", f"{where}.budget", 1, 1)
        if attempts > budget.ticket_attempts:
            raise reader.fail(f"{where}.budget.attempts must be <= [budget] ticket_attempts ({budget.ticket_attempts})")
        out["attempts"] = attempts
    return out


def _upgrade_if(reader: Reader, raw: dict, where: str) -> dict[str, Any]:
    table = _table(reader, raw, "upgrade_if", f"{where}.upgrade_if")
    reader.only_keys(table, {"lines_changed", "files_changed", "paths"}, f"{where}.upgrade_if")
    if table and "upgrade_to" not in raw:
        raise reader.fail(f"{where}.upgrade_if needs upgrade_to")
    out: dict[str, Any] = {}
    for key in ("lines_changed", "files_changed"):
        if key in table:
            out[key] = reader.integer(table, key, f"{where}.upgrade_if", 0, 0)
    if "paths" in table:
        out["paths"] = tuple(reader.string_list(table, "paths", f"{where}.upgrade_if", []))
    return out


def _labels(reader: Reader, raw: dict) -> dict[str, dict[str, str]]:
    labels: dict[str, dict[str, str]] = {}
    options = {"type": vocab.TICKET_TYPES, "size": vocab.TICKET_SIZES}
    for label, table in _table(reader, raw, "labels", "[jev.labels]").items():
        where = f"jev.labels.{label}"
        if not isinstance(table, dict) or not table:
            raise reader.fail(f'{where} must be a table such as {{ type = "fix" }}')
        reader.only_keys(table, set(options), where)
        labels[label] = {key: _choice(reader, table, key, where, options[key], "") for key in table}
    return labels


# ---------------------------------------------------------------------------------------------------------------
# [jev.engine] and [jev.decisions.*] (6.9.2)

_DECISION_KEYS = {"impact", "semantics", "values", "default", "fallback", "tie", "trust_labels", "rules"}


def _engine(reader: Reader, raw: dict) -> EngineSettings:
    table = _table(reader, raw, "engine", "[jev.engine]")
    reader.only_keys(
        table, {"fallback_weight", "fallback_max_usd", "fallback_daily_usd", "text_rules_max"}, "[jev.engine]"
    )
    return EngineSettings(
        fallback_weight=_choice(reader, table, "fallback_weight", "jev.engine", vocab.TIERS, "light"),
        fallback_max_usd=_number(reader, table, "fallback_max_usd", "jev.engine", 0.05),
        fallback_daily_usd=_number(reader, table, "fallback_daily_usd", "jev.engine", 1.00),
        text_rules_max=reader.integer(table, "text_rules_max", "jev.engine", 1, 0),
    )


def _when(reader: Reader, when: Any, where: str, vocabularies: dict[str, tuple[str, ...]]) -> dict[str, Any]:
    if not isinstance(when, dict):
        raise reader.fail(f"{where}.when must be a table ({{}} is the catch-all)")
    reader.only_keys(when, set(vocab.WHEN_NUMBER_KEYS) | set(vocab.WHEN_LIST_KEYS), f"{where}.when")
    out: dict[str, Any] = {}
    for key, value in when.items():
        if key in vocab.WHEN_NUMBER_KEYS:
            comparators = ", ".join(vocab.WHEN_COMPARATORS)
            if not isinstance(value, dict) or not value:
                raise reader.fail(f"{where}.when.{key} must be a table of {comparators} = <number>")
            if set(value) - set(vocab.WHEN_COMPARATORS):
                raise reader.fail(f"{where}.when.{key} takes only {comparators}")
            for op in value:
                _number(reader, value, op, f"{where}.when.{key}", None)
            out[key] = dict(value)
        else:
            out[key] = tuple(reader.string_list(when, key, f"{where}.when", []))
            options = vocabularies.get(key)
            if options is not None and any(item not in options for item in out[key]):
                raise reader.fail(f"{where}.when.{key} must list values from {', '.join(options)}")
    return out


def _when_vocabularies(ctx: _Context, templates: dict[str, Template]) -> dict[str, tuple[str, ...]]:
    return when_vocabularies(ctx.roles, tuple(templates))


def when_vocabularies(roles: tuple[str, ...], templates: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """Fixed vocabularies of the `when` keys that have one; globs, labels, headings and keywords are free text."""
    return {
        "surfaces": vocab.SURFACES,
        "risk": vocab.RISKS,
        "type": vocab.TICKET_TYPES,
        "size": vocab.TICKET_SIZES,
        "failure_class": vocab.FAILURE_CLASSES,
        "outcome": vocab.ATTEMPT_OUTCOMES,
        "phase": vocab.PHASES,
        "role": roles,
        "signer_verdict": vocab.SIGNER_VERDICTS,
        "review": vocab.REVIEW_TRIGGERS,
        "signoff": vocab.SIGNOFF_MODES,
        "template": templates,
    }


def parse_decision(reader: Reader, decision: str, raw: Any, vocabularies: dict[str, tuple[str, ...]]) -> DecisionTable:
    """Validate one `[jev.decisions.<id>]` table (also used for the built-in tables in `jev_rules.toml`)."""
    return _decision(reader, decision, raw, vocabularies)


def _decision(reader: Reader, decision: str, raw: Any, vocabularies: dict[str, tuple[str, ...]]) -> DecisionTable:
    where = f"jev.decisions.{decision}"
    if decision not in vocab.DECISION_IMPACT:
        raise reader.fail(f"jev.decisions: unknown decision {decision!r} (known: {', '.join(vocab.DECISION_IMPACT)})")
    if not isinstance(raw, dict):
        raise reader.fail(f"[{where}] must be a table")
    reader.only_keys(raw, _DECISION_KEYS, f"[{where}]")
    impact = vocab.DECISION_IMPACT[decision]
    if raw.get("impact", impact) != impact:
        raise reader.fail(f"{where}: the impact of {decision} is {impact} (6.9.1)")
    semantics = raw.get("semantics")
    if semantics not in vocab.DECISION_SEMANTICS:
        raise reader.fail(f"{where}.semantics must be one of {', '.join(vocab.DECISION_SEMANTICS)}")
    union = semantics == "union"
    values = tuple(reader.string_list(raw, "values", where, []))
    if not values:
        raise reader.fail(f"{where}.values must list the allowed outputs, least strict first")
    if len(set(values)) != len(values):
        raise reader.fail(f"{where}.values must be unique")

    def allowed(value: Any, label: str) -> str | tuple[str, ...]:
        items = value if union and isinstance(value, list) else [value]
        for item in items:
            if item not in values:
                raise reader.fail(f"{where}: {label} {item!r} is not one of {', '.join(values)}")
        return tuple(items) if union else items[0]

    if "default" not in raw:
        raise reader.fail(f"{where}.default is required (the strict default)")
    default = allowed(raw["default"], "default")
    fallback = _choice(
        reader, raw, "fallback", where, vocab.DECISION_FALLBACKS, vocab.DECISION_DEFAULT_FALLBACK[decision]
    )
    if impact == "safety" and fallback == "llm":
        raise reader.fail(f'{where}: a safety decision cannot use fallback = "llm"')
    if "tie" in raw and semantics != "most-specific":
        raise reader.fail(f"{where}: tie applies only to most-specific semantics")
    tie = _choice(reader, raw, "tie", where, vocab.DECISION_TIES, "strictest")
    trust_labels = reader.boolean(raw, "trust_labels", where, False)

    rules_raw = raw.get("rules", [])
    if not isinstance(rules_raw, list):
        raise reader.fail(f"{where}.rules must be an array of tables")
    rules: list[DecisionRule] = []
    seen: set[str] = set()
    for index, rule in enumerate(rules_raw):
        at = f"{where}.rules[{index}]"
        if not isinstance(rule, dict):
            raise reader.fail(f"{at} must be a table")
        reader.only_keys(rule, {"id", "when", "then"}, at)
        if "id" not in rule:
            raise reader.fail(f"{at}.id is required")
        rule_id = str(reader.string(rule, "id", at, None))
        at = f"{at} ({rule_id})"
        if rule_id in seen:
            raise reader.fail(f"{where}: duplicate rule id {rule_id!r}")
        seen.add(rule_id)
        when = _when(reader, rule.get("when", {}), at, vocabularies)
        if "then" not in rule:
            raise reader.fail(f"{at}.then is required")
        then = allowed(rule["then"], "then")
        if "labels" in when and not trust_labels:
            raise reader.fail(f"{at}: labels come from the requester; set trust_labels = true on [{where}] to use them")
        if "text_any" in when:
            if impact != "safety":
                raise reader.fail(f"{at}: text_any is allowed only in safety decisions")
            if not union and then == values[0]:
                raise reader.fail(f"{at}: text_any rules may only add scrutiny (then must not be {values[0]!r})")
        rules.append(DecisionRule(rule_id, when, then))

    if not union:
        if default == values[0]:
            raise reader.fail(f"{where}: the default must not be the least strict value {values[0]!r}")
        catch_all = next((rule for rule in rules if not rule.when), None)
        if catch_all is not None and values.index(default) < values.index(catch_all.then):
            raise reader.fail(
                f"{where}: the default {default!r} is less strict than the catch-all"
                f" {catch_all.then!r} ({catch_all.id})"
            )
    if decision == "failure-action":
        if semantics != "first-match":  # any other semantics could let a later rule outrank the violation rule
            raise reader.fail(f'{where}.semantics must be "first-match"')
        first = rules[0] if rules else None
        if first is None or first.when != {"outcome": ("violation",)} or first.then != "needs-owner":
            raise reader.fail(
                f'{where} must start with a rule sending when = {{ outcome = ["violation"] }} to "needs-owner"'
            )
        if default != "needs-owner":
            raise reader.fail(f"{where}: the default must be needs-owner")
    if decision == "signoff-weight":
        if semantics != "first-match" or values != vocab.SIGNOFF_WEIGHTS:
            raise reader.fail(
                f'{where} must keep semantics = "first-match" and values = {list(vocab.SIGNOFF_WEIGHTS)} (W9)'
            )
    return DecisionTable(
        decision=decision,
        impact=impact,
        semantics=semantics,
        values=values,
        default=default,
        fallback=fallback,
        tie=tie,
        trust_labels=trust_labels,
        rules=tuple(rules),
    )


def _jev(reader: Reader, data: dict, ctx: _Context) -> JevSettings:
    raw = _table(reader, data, "jev", "[jev]")
    reader.only_keys(raw, _JEV_KEYS, "[jev]")
    weight = {**DEFAULT_WEIGHTS, **_weights(reader, raw.get("weight", {}), "jev.weight", ctx.roles)}
    templates: dict[str, Template] = {}
    orders: dict[int, str] = {}
    for name, table in _table(reader, raw, "templates", "[jev.templates]").items():
        template = _template(reader, name, table, ctx)
        _unique_order(reader, f"jev.templates.{name}", template.order, orders, name)
        templates[name] = template
    for template in templates.values():
        if template.upgrade_to is None:
            continue
        where = f"jev.templates.{template.name}"
        target = templates.get(template.upgrade_to)
        if target is None:
            raise reader.fail(f"{where}.upgrade_to: unknown template {template.upgrade_to!r}")
        if target.order >= template.order:
            raise reader.fail(
                f"{where}.upgrade_to must name a template with a lower order (stricter) than {template.order}"
            )
    default_template = reader.string(raw, "default_template", "jev", "standard")
    if templates and default_template not in templates:
        raise reader.fail(f"jev.default_template: unknown template {default_template!r}")
    decisions = {
        decision: _decision(reader, decision, table, _when_vocabularies(ctx, templates))
        for decision, table in _table(reader, raw, "decisions", "[jev.decisions]").items()
    }
    return JevSettings(
        enabled="jev" in data,
        default_template=str(default_template),
        on_ambiguous=_choice(reader, raw, "on_ambiguous", "jev", ("strictest", "classifier"), "strictest"),
        classifier=reader.boolean(raw, "classifier", "jev", False),
        labels=_labels(reader, raw),
        weight=weight,
        templates=templates,
        engine=_engine(reader, raw),
        decisions=decisions,
    )


# ---------------------------------------------------------------------------------------------------------------
# [council]

_COUNCIL_KEYS = {
    "group",
    "personas_dir",
    "default_roster",
    "baseline",
    "min_seats",
    "max_seats",
    "pick",
    "require_distinct_providers",
    "allow_implementer_model",
    "rounds",
    "quorum",
    "approve_threshold",
    "scoped_veto",
    "tie",
    "advisory_seats",
    "max_usd",
    "on_unaffordable",
    "triggers",
    "mode",
    "appeal",
    "post_dissent",
    "rosters",
    "assign",
}
_ROSTER_KEYS = {"order", "when", "required", "optional", "lead", "trust_labels"}
_FRACTION = re.compile(r"^([1-9][0-9]*)/([1-9][0-9]*)$")


def _personas(reader: Reader, names: list[str], where: str, project: frozenset[str]) -> tuple[str, ...]:
    out = []
    for name in names:
        canonical = name if name in project else canonical_persona(name)
        if canonical is None:
            known = ", ".join([*vocab.BUILTIN_PERSONAS, *sorted(project)])
            raise reader.fail(f"{where}: unknown persona {name!r} (known: {known})")
        out.append(canonical)
    return tuple(dict.fromkeys(out))


def _threshold(reader: Reader, raw: dict) -> tuple[int, int]:
    value = raw.get("approve_threshold", "2/3")
    match = _FRACTION.match(value) if isinstance(value, str) else None
    if not match or int(match.group(1)) > int(match.group(2)):
        raise reader.fail('council.approve_threshold must be a fraction string "n/d" with 0 < n <= d, such as "2/3"')
    return int(match.group(1)), int(match.group(2))


def _triggers(reader: Reader, raw: dict) -> tuple[str, ...]:
    triggers = tuple(reader.string_list(raw, "triggers", "council", list(DEFAULT_TRIGGERS)))
    for trigger in triggers:
        kind, _, value = trigger.partition(":")
        if kind == "signer":
            raise reader.fail(
                f"council.triggers: {trigger!r} is not a trigger;"
                " a signer ESCALATE is appealed through [council] appeal"
            )
        options = {"risk": vocab.RISKS, "surface": vocab.SURFACES, "review": vocab.REVIEW_TRIGGERS}.get(kind, ())
        if value not in options:
            raise reader.fail(
                f"council.triggers: unknown trigger {trigger!r}"
                " (use risk:<level>, surface:<s> or review:split-at-limit)"
            )
    return triggers


def project_persona_names(project_root: Path, personas_dir: str) -> frozenset[str]:
    """Names of the project's persona files (`<personas_dir>/<name>.md`). Their contents are loaded with task P4.1."""
    folder = Path(project_root) / personas_dir
    return frozenset(path.stem for path in folder.glob("*.md")) if folder.is_dir() else frozenset()


def _roster(reader: Reader, name: str, raw: Any, templates: dict[str, Template], project: frozenset[str]) -> Roster:
    where = f"council.rosters.{name}"
    if not isinstance(raw, dict):
        raise reader.fail(f"[{where}] must be a table")
    reader.only_keys(raw, _ROSTER_KEYS, f"[{where}]")
    if "order" not in raw:
        raise reader.fail(f"{where}.order is required (unique)")
    trust_labels = reader.boolean(raw, "trust_labels", where, False)
    when_raw = _table(reader, raw, "when", f"{where}.when")
    reader.only_keys(when_raw, set(vocab.ROSTER_WHEN_KEYS), f"{where}.when")
    vocabularies = {"surfaces": vocab.SURFACES, "types": vocab.TICKET_TYPES, "risks": vocab.RISKS}
    when: dict[str, tuple[str, ...]] = {}
    for key in when_raw:
        if key in vocabularies:
            when[key] = _values(reader, when_raw, key, f"{where}.when", vocabularies[key])
            continue
        when[key] = tuple(reader.string_list(when_raw, key, f"{where}.when", []))
        if key == "labels" and not trust_labels:
            raise reader.fail(f"{where}.when.labels needs trust_labels = true (labels come from the requester)")
        if key == "routes":
            unknown = [route for route in when[key] if route not in templates]
            if unknown:
                raise reader.fail(f"{where}.when.routes: unknown template {unknown[0]!r}")
    required = _personas(reader, reader.string_list(raw, "required", where, []), f"{where}.required", project)
    if not required:
        raise reader.fail(f"{where}.required must name at least one persona")
    if "lead" not in raw:
        raise reader.fail(f"{where}.lead is required")
    (lead,) = _personas(reader, [str(reader.string(raw, "lead", where, None))], f"{where}.lead", project)
    if lead not in required:
        raise reader.fail(f"{where}.lead must be one of its required personas ({', '.join(required)})")
    return Roster(
        name=name,
        order=reader.integer(raw, "order", where, 0, 0),
        required=required,
        lead=lead,
        optional=_personas(reader, reader.string_list(raw, "optional", where, []), f"{where}.optional", project),
        when=when,
        trust_labels=trust_labels,
    )


def _council(reader: Reader, data: dict, ctx: _Context, templates: dict[str, Template]) -> CouncilSettings | None:
    if "council" not in data:
        return None
    raw = _table(reader, data, "council", "[council]")
    reader.only_keys(raw, _COUNCIL_KEYS, "[council]")
    group = reader.string(raw, "group", "council", None)
    if group is not None and group not in ctx.groups:
        raise reader.fail(f"council.group: unknown group {group!r}")
    min_seats = reader.integer(raw, "min_seats", "council", 3, 1)
    max_seats = reader.integer(raw, "max_seats", "council", 7, 1)
    if not 3 <= min_seats <= max_seats <= 7:
        raise reader.fail(f"council needs 3 <= min_seats <= max_seats <= 7 (got {min_seats} and {max_seats})")
    quorum = reader.integer(raw, "quorum", "council", 2, 1)
    if not 2 <= quorum <= min_seats:
        raise reader.fail(f"council needs 2 <= quorum <= min_seats (got quorum = {quorum}, min_seats = {min_seats})")
    personas_dir = str(reader.string(raw, "personas_dir", "council", ".forge/council/personas"))
    project = project_persona_names(ctx.project_root, personas_dir)

    rosters: dict[str, Roster] = {}
    orders: dict[int, str] = {}
    for name, table in _table(reader, raw, "rosters", "[council.rosters]").items():
        roster = _roster(reader, name, table, templates, project)
        _unique_order(reader, f"council.rosters.{name}", roster.order, orders, name)
        rosters[name] = roster
    default_roster = str(reader.string(raw, "default_roster", "council", "general"))
    if default_roster not in (rosters or vocab.BUILTIN_ROSTERS):
        raise reader.fail(f"council.default_roster: unknown roster {default_roster!r}")

    members = {member.name for g in ctx.groups.values() for member in g.members}
    assign: dict[str, tuple[str, ...]] = {}
    for persona in _table(reader, raw, "assign", "[council.assign]"):
        (canonical,) = _personas(reader, [persona], "council.assign", project)
        if canonical in assign:
            raise reader.fail(f"council.assign names {canonical} twice (directly or through an alias)")
        listed = reader.string_list(raw["assign"], persona, "council.assign", [])
        for member in listed:
            if member not in members:
                raise reader.fail(f"council.assign.{persona}: unknown member {member!r}")
        assign[canonical] = tuple(listed)

    return CouncilSettings(
        group=group,
        personas_dir=personas_dir,
        default_roster=default_roster,
        baseline=_personas(reader, reader.string_list(raw, "baseline", "council", []), "council.baseline", project),
        min_seats=min_seats,
        max_seats=max_seats,
        pick=_choice(reader, raw, "pick", "council", vocab.COUNCIL_PICKS, "rules"),
        require_distinct_providers=reader.boolean(raw, "require_distinct_providers", "council", False),
        allow_implementer_model=reader.boolean(raw, "allow_implementer_model", "council", False),
        rounds=_bounded(reader, raw, "rounds", "council", 1, 1, 2),
        quorum=quorum,
        approve_threshold=_threshold(reader, raw),
        scoped_veto=reader.boolean(raw, "scoped_veto", "council", True),
        tie=_choice(reader, raw, "tie", "council", vocab.COUNCIL_TIES, "escalate"),
        advisory_seats=_bounded(reader, raw, "advisory_seats", "council", 0, 0, 3),
        max_usd=_number(reader, raw, "max_usd", "council", 1.50, positive=True),
        on_unaffordable=_choice(reader, raw, "on_unaffordable", "council", vocab.ON_UNAFFORDABLE, "escalate"),
        triggers=_triggers(reader, raw),
        mode=_choice(reader, raw, "mode", "council", vocab.COUNCIL_MODES, "replace-signer"),
        appeal=reader.boolean(raw, "appeal", "council", True),
        post_dissent=reader.boolean(raw, "post_dissent", "council", True),
        rosters=rosters,
        assign=assign,
    )


# ---------------------------------------------------------------------------------------------------------------
# [connectors]

_MOS_KEYS = {
    "enabled",
    "base_url",
    "token_env",
    "token_keyring",
    "project_id",
    "timeout_seconds",
    "use",
    "send_body",
    "accept_decisions",
    "jev",
    "allowance",
}


def _connectors(reader: Reader, data: dict, templates: dict[str, Template]) -> dict[str, MahmoudOSConnector]:
    out: dict[str, MahmoudOSConnector] = {}
    for name, raw in _table(reader, data, "connectors", "[connectors]").items():
        if name not in vocab.CONNECTORS:
            raise reader.fail(f"unknown connector {name!r} (known: {', '.join(vocab.CONNECTORS)})")
        where = f"connectors.{name}"
        if not isinstance(raw, dict):
            raise reader.fail(f"[{where}] must be a table")
        reader.only_keys(raw, _MOS_KEYS, f"[{where}]")
        jev = _table(reader, raw, "jev", f"[{where}.jev]")
        reader.only_keys(jev, {"workflow_template"}, f"[{where}.jev]")
        mapping = _table(reader, jev, "workflow_template", f"{where}.jev.workflow_template")
        for workflow, template in mapping.items():
            if template not in templates:
                raise reader.fail(f"{where}.jev.workflow_template.{workflow}: unknown template {template!r}")
        allowance = _table(reader, raw, "allowance", f"[{where}.allowance]")
        reader.only_keys(allowance, {"ledger_id", "units_per_usd"}, f"[{where}.allowance]")
        enabled = reader.boolean(raw, "enabled", where, False)
        for key in ("base_url", "project_id"):
            if enabled and key not in raw:
                raise reader.fail(f"{where}.{key} is required when the connector is enabled")
        project_id = reader.string(raw, "project_id", where, None)
        if enabled and not UUID.match(str(project_id)):
            raise reader.fail(f"{where}.project_id must be the Mahmoud OS project's UUID")
        ledger_id = reader.string(allowance, "ledger_id", f"{where}.allowance", None)
        if enabled and ledger_id is not None and not UUID.match(ledger_id):
            raise reader.fail(f"{where}.allowance.ledger_id must be the Mahmoud OS allowance ledger's UUID")
        base_url = reader.string(raw, "base_url", where, None)
        if base_url is not None:
            parts = urllib.parse.urlsplit(base_url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query:
                raise reader.fail(f"{where}.base_url must be an http(s) URL without credentials or a query")
        uses = raw.get("use", list(vocab.CONNECTOR_USES))
        if not isinstance(uses, list) or any(item not in vocab.CONNECTOR_USES for item in uses):
            raise reader.fail(f"{where}.use must list values from {', '.join(vocab.CONNECTOR_USES)}")
        out[name] = MahmoudOSConnector(
            enabled=enabled,
            base_url=base_url,
            token_env=str(reader.string(raw, "token_env", where, "FORGE_MOS_TOKEN")),
            token_keyring=reader.string(raw, "token_keyring", where, None),
            project_id=project_id,
            timeout_seconds=reader.integer(raw, "timeout_seconds", where, 10, 1),
            use=tuple(uses),
            send_body=reader.boolean(raw, "send_body", where, False),
            accept_decisions=reader.boolean(raw, "accept_decisions", where, True),
            workflow_template=dict(mapping),
            ledger_id=ledger_id,
            units_per_usd=(
                reader.integer(allowance, "units_per_usd", f"{where}.allowance", 1, 1)
                if "units_per_usd" in allowance
                else None
            ),
        )
    return out


# ---------------------------------------------------------------------------------------------------------------


def parse_extensions(
    reader: Reader,
    data: dict,
    *,
    roles: tuple[str, ...],
    known_runtimes: set[str],
    max_cycles: int,
    project_root: Path,
) -> Extensions:
    """Validate every extension table of a parsed config document."""
    groups = _groups(reader, data, known_runtimes)
    budget = _budget(reader, data)
    ctx = _Context(roles, known_runtimes, max_cycles, groups, budget, "council" in data, Path(project_root))
    jev = _jev(reader, data, ctx)
    return Extensions(
        groups=groups,
        group_policy=_group_policy(reader, data, known_runtimes),
        skills=_skills(reader, data, roles),
        jev=jev,
        council=_council(reader, data, ctx, jev.templates),
        budget=budget,
        connectors=_connectors(reader, data, jev.templates),
    )

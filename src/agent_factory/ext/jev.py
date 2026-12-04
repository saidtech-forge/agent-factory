# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""JEV cost-aware routing (design section 6.1-6.8): ticket facts, the template matcher, per-role task weight, the
resolved route snapshot, the diffstat upgrade, the optional router classifier and `forge route` / `forge reroute`.

JEV runs when the config has a `[jev]` table (`cfg.jev.enabled`). Every decision here is a pure function of the
recorded facts, the config and the diffstat; the only model call is the opt-in classifier of 6.5, which may only pick
among tied candidates. After triage every step reads the ticket's route snapshot (`tickets.route`), never the live
templates, so editing the config cannot change an in-flight ticket until `forge reroute`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent_factory import roles
from agent_factory.ext import groups, vocab
from agent_factory.ext.settings import BudgetSettings, GroupSettings, JevSettings, Template

OUTSIDE_ROUTE = ("triager", "router", "skill-ranker")  # run before or outside the route: always [jev.weight]
FLOOR_HEAVY = ("planner", "signer", "council")
TIER_RANK = {tier: rank for rank, tier in enumerate(vocab.TIERS)}
SIGNOFF_RANK = {mode: rank for rank, mode in enumerate(vocab.SIGNOFF_MODES)}
TITLE_PREFIX = re.compile(r"^\s*([A-Za-z]+)(?:\([^)]*\))?!?:")
PREFIX_TYPES = {
    "feat": "feature",
    "feature": "feature",
    "fix": "fix",
    "docs": "docs",
    "doc": "docs",
    "refactor": "refactor",
    "test": "test",
    "tests": "test",
    "chore": "chore",
    "ci": "ci",
    "perf": "perf",
}
ROUTE_ARTIFACT = "route.md"
DEFAULT_MAX_CYCLES = 3


class RoleFailed(RuntimeError):
    """An optional JEV agent call broke a rule that must not be swallowed (a read-only violation)."""

    def __init__(self, role: str, outcome: str, detail: str) -> None:
        super().__init__(f"{role} attempt failed ({outcome}): {detail}")
        self.role, self.outcome, self.detail = role, outcome, detail


class MissingGroup(LookupError):
    """A group named by a ticket's route snapshot no longer exists in the config (6.4 rule 8)."""


def enabled(cfg: Any) -> bool:
    return bool(getattr(getattr(cfg, "jev", None), "enabled", False))


# ---------------------------------------------------------------------------------------------------------------
# J1: facts (6.2)


@dataclass(frozen=True)
class Facts:
    """What JEV routes on. `type` and `size` may come from requester labels or the title prefix (untrusted);
    `trusted_type` / `trusted_size` come from the triager or the defaults only and are what a template without
    `trust_labels = true` sees. Risk and surfaces come from the triager alone: labels can never lower them."""

    risk: str
    surfaces: tuple[str, ...]
    type: str = "feature"
    size: str = "m"
    trusted_type: str = "feature"
    trusted_size: str = "m"
    labels: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    sources: Mapping[str, str] = field(default_factory=dict)

    def view(self, trust_labels: bool) -> dict[str, Any]:
        return {
            "risk": self.risk,
            "surfaces": self.surfaces,
            "type": self.type if trust_labels else self.trusted_type,
            "size": self.size if trust_labels else self.trusted_size,
        }

    @property
    def sensitive(self) -> bool:
        """High risk or the security surface: the safety override and the weight floor apply (6.4 rules 5, 7)."""
        return self.risk == "high" or "security" in self.surfaces

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["sources"] = dict(self.sources)
        return {key: list(value) if isinstance(value, tuple) else value for key, value in data.items()}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Facts:
        tuples = {key: tuple(data.get(key) or ()) for key in ("surfaces", "labels", "paths")}
        plain = {key: data[key] for key in ("risk", "type", "size", "trusted_type", "trusted_size") if key in data}
        return cls(**plain, **tuples, sources=dict(data.get("sources") or {}))


def source_labels(store: Any, ticket_id: str) -> tuple[str, ...]:
    """Requester labels recorded when the ticket was pulled from its source (event `source.labels`)."""
    last = store.last_event(ticket_id, "source.labels")
    return tuple(last["data"].get("labels") or ()) if last else ()


def title_type(title: str) -> str | None:
    match = TITLE_PREFIX.match(title or "")
    return PREFIX_TYPES.get(match.group(1).lower()) if match else None


def derive_facts(cfg: Any, ticket: Any, triage_text: str, labels: tuple[str, ...] = ()) -> Facts:
    """Facts in the 6.2 precedence: label mapping, conventional title prefix, triager `type=` / `size=`, default."""
    risk, surfaces = roles.triage_fields(triage_text)
    extras = roles.triage_extras(triage_text)
    mapping = cfg.jev.labels
    sources: dict[str, str] = {"risk": "triager", "surfaces": "triager"}

    def from_labels(key: str) -> tuple[str, str] | None:
        for label, table in mapping.items():  # config order decides between several mapped labels
            if label in labels and key in table:
                return table[key], f"label:{label}"
        return None

    trusted_type = extras.get("type", "feature")
    trusted_size = extras.get("size", "m")
    prefix = title_type(ticket.title)
    type_pick = (
        from_labels("type")
        or ((prefix, "title") if prefix else None)
        or (trusted_type, "triager" if "type" in extras else "default")
    )
    size_pick = from_labels("size") or (trusted_size, "triager" if "size" in extras else "default")
    sources.update(type=type_pick[1], size=size_pick[1])
    return Facts(
        risk=risk or "medium",
        surfaces=tuple(sorted(surfaces)),
        type=type_pick[0],
        size=size_pick[0],
        trusted_type=trusted_type,
        trusted_size=trusted_size,
        labels=tuple(labels),
        sources=sources,
    )


# ---------------------------------------------------------------------------------------------------------------
# J2: template matcher and task weight (6.4)


@dataclass(frozen=True)
class Choice:
    template: str
    source: str
    candidates: tuple[str, ...] = ()
    tied: tuple[str, ...] = ()
    reason: str = ""


def template_of(jev: JevSettings, name: str) -> Template:
    """A configured template, or the implicit pass-through template when none is configured under that name."""
    return jev.templates.get(name) or Template(name=name, order=0)


def template_matches(template: Template, view: Mapping[str, Any]) -> bool:
    """Every `match` key contains the fact (surfaces: every ticket surface is listed, `[]` = no surfaces), or
    `any_surface` intersects the ticket's surfaces. An empty `match` without `any_surface` matches every ticket."""
    surfaces = set(view["surfaces"])
    if template.any_surface and surfaces & set(template.any_surface):
        return True
    if not template.match and template.any_surface:
        return False
    for key, allowed in template.match.items():
        if key == "surfaces":
            if not surfaces <= set(allowed):
                return False
        elif view[key] not in allowed:
            return False
    return True


def specificity(template: Template) -> int:
    return len(template.match) + (1 if template.any_surface else 0)


def choose_template(jev: JevSettings, facts: Facts) -> Choice:
    """6.4 rules 1-6. A tie that the classifier may settle is returned with `tied` set and the strictest picked."""
    matched = sorted(
        (t for t in jev.templates.values() if template_matches(t, facts.view(t.trust_labels))),
        key=lambda t: t.order,
    )
    names = tuple(t.name for t in matched)
    if not matched:
        return Choice(jev.default_template, "default", (), (), "no template matches")
    if len(matched) == 1:
        return Choice(matched[0].name, "rules", names, (), f"only {matched[0].name} matches")
    if facts.sensitive:
        why = "high risk" if facts.risk == "high" else "security surface"
        return Choice(matched[0].name, "rules-strictest", names, (), f"safety override ({why}): strictest match")
    top = max(specificity(t) for t in matched)
    best = [t for t in matched if specificity(t) == top]
    if len(best) == 1:
        return Choice(best[0].name, "rules-specific", names, (), f"most specific match ({top} keys)")
    tied = tuple(t.name for t in best)
    return Choice(best[0].name, "rules-strictest", names, tied, f"tie at {top} keys: strictest by order")


def _lookup(table: Mapping[str, str], role: str) -> str | None:
    return table.get(role) or (table.get("reviewer-*") if role.startswith("reviewer-") else None)


def role_weight(jev: JevSettings, template: Template, role: str, facts: Facts) -> str:
    """6.4 rule 7: the template's `weight` over `[jev.weight]`, then the safety floor. Roles outside the route keep
    their `[jev.weight]` value."""
    if role in OUTSIDE_ROUTE:
        return _lookup(jev.weight, role) or "standard"
    weight = _lookup(template.weight, role) or _lookup(jev.weight, role) or "standard"
    if facts.sensitive:
        if role in FLOOR_HEAVY:
            return "heavy"
        if weight == "light":
            return "standard"
    return weight


def weight_rule(jev: JevSettings, template: Template, role: str, facts: Facts) -> str:
    """The rule behind a role's weight, as recorded in the `role-tier` decision."""
    if role not in OUTSIDE_ROUTE and _lookup(template.weight, role):
        source = "tier.template"
    else:
        source = "tier.weight" if _lookup(jev.weight, role) else "tier.default"
    unfloored = (_lookup(template.weight, role) if role not in OUTSIDE_ROUTE else None) or _lookup(jev.weight, role)
    if role_weight(jev, template, role, facts) != (unfloored or "standard"):
        return "tier.floor"
    return source


def template_entry(
    jev: JevSettings, template: Template, facts: Facts, caps: Any = None, max_cycles: int | None = None
) -> dict[str, Any]:
    """Everything later steps read from a template, resolved for this ticket (one entry of the route snapshot).
    Limits a template leaves out are resolved here from `caps` (`[budget]`) and `max_cycles` (`[defaults]`), so a
    later config edit cannot change them for an in-flight ticket."""
    upgrade_if = {key: list(value) if isinstance(value, tuple) else value for key, value in template.upgrade_if.items()}
    caps = caps or BudgetSettings()
    budget = {
        "usd": float(template.budget.get("usd", caps.ticket_usd)),
        "attempts": int(template.budget.get("attempts", caps.ticket_attempts)),
    }
    return {
        "order": template.order,
        "groups": dict(template.groups),
        "panel_extra": list(template.panel_extra),
        "signoff": template.signoff,
        "weights": {role: role_weight(jev, template, role, facts) for role in roles.ROLES},
        "skills_max": template.skills_max,
        "budget": budget,
        "max_cycles": template.max_cycles or max_cycles or DEFAULT_MAX_CYCLES,
        "budget_source": "template" if template.budget else "caps",
        "upgrade_if": upgrade_if,
        "upgrade_to": template.upgrade_to,
    }


def effective_of(name: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("panel_extra", "signoff", "weights", "groups", "skills_max", "budget", "max_cycles")
    return {"template": name, **{key: json.loads(json.dumps(entry[key])) for key in keys}}


def join(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """6.6: scrutiny is combined, never replaced. Reviewers are united, signoff and each weight take the stricter
    value; groups, skills, budget and max_cycles come from the new route."""
    weights = dict(old.get("weights") or {})
    for role, weight in (new.get("weights") or {}).items():
        if TIER_RANK[weight] >= TIER_RANK.get(weights.get(role, "light"), 0):
            weights[role] = weight
    signoff = max(old.get("signoff", "signer"), new.get("signoff", "signer"), key=SIGNOFF_RANK.__getitem__)
    return {
        **new,
        "panel_extra": list(dict.fromkeys([*old.get("panel_extra", []), *new.get("panel_extra", [])])),
        "signoff": signoff,
        "weights": weights,
    }


def route_hash(snapshot: Mapping[str, Any]) -> str:
    body = {key: value for key, value in snapshot.items() if key != "sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def build_snapshot(cfg: Any, choice: Choice, facts: Facts) -> dict[str, Any]:
    """The resolved route snapshot (6.4 rule 8): the chosen template and its whole `upgrade_to` chain."""
    jev = cfg.jev
    chain: list[str] = []
    name: str | None = choice.template
    while name is not None and name not in chain:
        chain.append(name)
        name = template_of(jev, name).upgrade_to
    caps, cycles = getattr(cfg, "budget", None), getattr(cfg, "max_cycles", None)
    templates = {item: template_entry(jev, template_of(jev, item), facts, caps, cycles) for item in chain}
    snapshot: dict[str, Any] = {
        "version": 1,
        "template": choice.template,
        "source": choice.source,
        "reason": choice.reason,
        "facts": facts.to_dict(),
        "candidates": list(choice.candidates),
        "tied": list(choice.tied),
        "templates": templates,
        "effective": effective_of(choice.template, templates[choice.template]),
        "upgrades": [],
    }
    from agent_factory.ext import engine

    # the decision tables are frozen with the route, so every later decision of the ticket replays (6.9.5)
    snapshot["rules"], snapshot["rules_sha256"] = engine.snapshot_rules(cfg)
    if getattr(cfg, "council", None) is not None:
        from agent_factory.ext import council

        # roster rules, seat bounds and the persona library are frozen too (7.3.2); a library that cannot be
        # resolved is recorded, and the council fails closed toward the owner when it would sit
        snapshot["council"] = council.snapshot_or_error(cfg)
    snapshot["sha256"] = route_hash(snapshot)
    return snapshot


def ticket_fields(cfg: Any, ticket: Any, effective: Mapping[str, Any]) -> dict[str, Any]:
    """`tickets.budget` and `tickets.max_cycles` from a route's resolved limits; an owner's `forge budget --add` is
    kept. (The config is read only for snapshots recorded before limits were resolved.)"""
    caps = cfg.budget
    limits = effective.get("budget") or {}
    previous = getattr(ticket, "budget", None) or {}
    budget = {
        "usd": float(limits.get("usd", caps.ticket_usd)),
        "attempts": int(limits.get("attempts", caps.ticket_attempts)),
        **{key: previous[key] for key in ("added_usd", "added_attempts") if key in previous},
    }
    return {"budget": budget, "max_cycles": int(effective.get("max_cycles") or cfg.max_cycles)}


def _chain(templates: Mapping[str, Any], start: str) -> list[str]:
    names: list[str] = []
    name: str | None = start
    while name in templates and name not in names:
        names.append(name)
        name = templates[name].get("upgrade_to")
    return names


def _summary(snapshot: Mapping[str, Any]) -> str:
    eff = snapshot["effective"]
    facts = snapshot["facts"]
    sources = facts.get("sources") or {}
    budget = eff.get("budget") or {}
    floor = (snapshot.get("floor") or {}).get("template")
    templates = snapshot["templates"]
    chain = " -> ".join(_chain(templates, snapshot["template"]) if floor else templates)
    weights = ", ".join(f"{role}={eff['weights'][role]}" for role in roles.ROLES)
    lines = [
        f"VERDICT: ROUTE template={snapshot['template']} source={snapshot['source']}",
        "",
        f"Rule: {snapshot.get('reason') or snapshot['source']}",
        f"Facts: risk={facts['risk']} surfaces={','.join(facts['surfaces']) or 'none'}"
        f" type={facts['type']} ({sources.get('type', '?')}) size={facts['size']} ({sources.get('size', '?')})"
        f" labels={','.join(facts['labels']) or 'none'}",
        f"Candidates: {', '.join(snapshot['candidates']) or 'none'}",
        f"Weights: {weights}",
        f"Signoff: {eff['signoff']}; extra reviewers: {', '.join(eff['panel_extra']) or 'none'}",
        f"Budget: usd={budget.get('usd', 'default')} attempts={budget.get('attempts', 'default')};"
        f" max_cycles={eff.get('max_cycles') or 'default'}; skills_max={eff.get('skills_max', 'default')}",
        f"Upgrade chain: {chain}",
    ]
    if floor:
        lines.append(f"Built-in floor (its upgrades still apply): {' -> '.join(_chain(templates, floor))}")
    for hop in snapshot.get("upgrades", []):
        lines.append(f"Upgraded: {hop['from']} -> {hop['to']} ({hop['threshold']} {hop['value']})")
    lines.append(f"Snapshot sha256: {snapshot['sha256']}")
    return "\n".join(lines)


def save_route(cfg: Any, store: Any, ticket: Any, snapshot: dict[str, Any]) -> Any:
    """Record a route before any step uses it: `route.md`, then the ticket's route, budget and max_cycles."""
    from agent_factory.agent import write_artifact

    snapshot["sha256"] = route_hash(snapshot)
    write_artifact(store, ticket.id, ROUTE_ARTIFACT, _summary(snapshot))
    return store.update(ticket.id, route=snapshot, **ticket_fields(cfg, ticket, snapshot["effective"]))


def decide_facts(cfg: Any, store: Any, ticket: Any, triage_text: str) -> Facts:
    """J1 facts with `type` and `size` settled by the `ticket-type` / `ticket-size` decisions (6.9.1): label rules
    compiled from [jev.labels] first, then the title prefix, then the triager's field, then the catch-all."""
    from agent_factory.ext import engine

    labels = source_labels(store, ticket.id)
    facts = derive_facts(cfg, ticket, triage_text, labels)
    extras = roles.triage_extras(triage_text)
    kind = engine.decide(
        cfg,
        store,
        ticket,
        "ticket-type",
        {"labels": list(labels), "type": title_type(ticket.title) or extras.get("type")},
    )
    size = engine.decide(cfg, store, ticket, "ticket-size", {"labels": list(labels), "size": extras.get("size")})
    sources = {**facts.sources, "type": kind.rule_id or kind.decided_by, "size": size.rule_id or size.decided_by}
    title = title_type(ticket.title)
    return Facts(
        risk=facts.risk,
        surfaces=facts.surfaces,
        type=kind.value,
        size=size.value,
        trusted_type=kind.value if not labels and not title else _trusted(cfg, store, ticket, "ticket-type", extras),
        trusted_size=size.value if not labels else _trusted(cfg, store, ticket, "ticket-size", extras),
        labels=facts.labels,
        sources=sources,
    )


def _trusted(cfg: Any, store: Any, ticket: Any, decision: str, extras: Mapping[str, str]) -> str:
    """The decision on the triager's field, without labels or the title prefix: what templates without
    `trust_labels` match on (6.2). The same tables and the same other inputs (risk, surfaces, ...) decide it, so
    project rules apply; no rule gives the default."""
    from agent_factory.ext import engine

    table = engine.tables_for(cfg, store.get(ticket.id))[0][decision]
    key = decision.removeprefix("ticket-")
    inputs = engine.with_context(cfg, store, ticket, table, {key: extras.get(key), "labels": []})
    outcome = engine.evaluate(table, inputs, inputs.get("text_rules_max", cfg.jev.engine.text_rules_max))
    return str(outcome.value) if outcome is not None else str(table.default)


def record_route(cfg: Any, store: Any, ticket: Any, snapshot: Mapping[str, Any]) -> None:
    """Route, per-role tier and budget are decisions too (6.9.1): recorded with the rule that made them."""
    from agent_factory.ext import engine

    facts = Facts.from_dict(snapshot["facts"])
    template = template_of(cfg.jev, snapshot["template"])
    view = {"risk": facts.risk, "surfaces": list(facts.surfaces), "template": template.name}
    engine.record_only(
        store,
        ticket,
        "route-template",
        snapshot["template"],
        f"route.{snapshot['source']}",
        {**facts.view(template.trust_labels), "candidates": snapshot["candidates"], "tied": snapshot["tied"]},
    )
    for role in ("planner", "implementer", *roles.REVIEWERS, "signer", "council"):
        rule = weight_rule(cfg.jev, template, role, facts)
        weight = snapshot["effective"]["weights"][role]
        engine.record_only(store, ticket, "role-tier", weight, rule, {**view, "role": role})
    entry = snapshot["templates"][snapshot["template"]]
    current = store.get(ticket.id).budget or {}
    engine.record_only(
        store,
        ticket,
        "budget",
        f"usd={current.get('usd')} attempts={current.get('attempts')}",
        f"budget.{entry.get('budget_source', 'caps')}",
        {"template": entry["budget"], "caps": {"usd": cfg.budget.ticket_usd, "attempts": cfg.budget.ticket_attempts}},
    )


def decide_route(
    cfg: Any, store: Any, ticket: Any, triage_text: str, remote: Callable[[Facts], str | None] | None = None
) -> dict[str, Any]:
    """Route an accepted ticket (6.4) and record it. A ticket routed before (re-triaged after needs-input) keeps
    its scrutiny: the new route is joined with the old one. `remote` is an optional connector router (9.3)."""
    facts = decide_facts(cfg, store, ticket, triage_text)
    choice = choose_template(cfg.jev, facts)
    if choice.tied and cfg.jev.on_ambiguous == "classifier" and cfg.jev.classifier:
        choice = classify(cfg, store, ticket, facts, choice)
    snapshot = build_snapshot(cfg, choice, facts)
    if remote is not None:
        snapshot = connector_route(cfg, store, ticket, facts, snapshot, remote(facts))
    previous = getattr(ticket, "route", None)
    if previous:
        snapshot["effective"] = join(previous["effective"], snapshot["effective"])
    store.event(
        ticket.id,
        "route.decided",
        {
            "template": snapshot["template"],
            "weights": snapshot["effective"]["weights"],
            "source": snapshot["source"],
            "facts": snapshot["facts"],
            "candidates": snapshot["candidates"],
            "sha256": route_hash(snapshot),
        },
    )
    save_route(cfg, store, ticket, snapshot)
    record_route(cfg, store, ticket, snapshot)
    return snapshot


def connector_route(
    cfg: Any, store: Any, ticket: Any, facts: Facts, snapshot: dict[str, Any], name: str | None
) -> dict[str, Any]:
    """9.2: the built-in route is computed first. A connector's template is accepted only when it is a configured
    template at least as strict (order not higher) as the built-in one, and is then joined with it, so it can never
    remove a reviewer, an approval, a model tier or the safety override."""
    if name is None:
        return snapshot
    builtin = snapshot["template"]
    template = cfg.jev.templates.get(name)
    accepted = template is not None and template.order <= snapshot["templates"][builtin]["order"]
    store.event(ticket.id, "route.connector", {"template": name, "builtin": builtin, "accepted": accepted})
    if not accepted:
        return snapshot
    reason = f"Mahmoud OS mapped the ticket to {name}; joined with the built-in route {builtin}"
    remote = build_snapshot(cfg, Choice(name, "mahmoud-os", tuple(snapshot["candidates"]), (), reason), facts)
    remote["effective"] = join(snapshot["effective"], remote["effective"])
    if name != builtin:
        # the built-in route's own upgrade chain stays an obligation: J4 walks it next to the mapped one
        remote["templates"] = {**snapshot["templates"], **remote["templates"]}
        remote["floor"] = {"template": builtin, "mapped": name}  # one upgrade cursor per chain
    remote["sha256"] = route_hash(remote)
    return remote


# ---------------------------------------------------------------------------------------------------------------
# J3: applying the route


def route_group(cfg: Any, ticket: Any, role: str) -> GroupSettings | None:
    """The group running a role: the route snapshot's group when it names one, else `[roles.<role>] group`."""
    route = getattr(ticket, "route", None)
    name = _lookup((route or {}).get("effective", {}).get("groups") or {}, role) if route else None
    if name is None:
        return groups.role_group(cfg, role)
    found = (getattr(cfg, "groups", None) or {}).get(name)
    if found is None:
        raise MissingGroup(name)
    return found


def task_weight(cfg: Any, role: str, ticket: Any) -> str:
    """Task weight of a role: the route snapshot's weight when routed, else `[jev.weight]` with the floor (G1). The
    high-risk floor is applied again on the ticket as it is now: a risk bump after routing raises frozen weights."""
    route = getattr(ticket, "route", None)
    weight = ((route or {}).get("effective", {}).get("weights") or {}).get(role) if route else None
    if not weight:
        return groups.task_weight(cfg, role, ticket)
    sensitive = getattr(ticket, "risk", None) == "high" or "security" in (getattr(ticket, "surfaces", None) or [])
    if not sensitive or role in OUTSIDE_ROUTE:
        return weight
    if role in FLOOR_HEAVY:
        return "heavy"
    return "standard" if weight == "light" else weight


def skills_limit(ticket: Any) -> int | None:
    """Skills per step (6.4 `skills_max`) from the route snapshot; None (no route, or the template left it out) keeps
    `[skills] max_per_role`."""
    route = getattr(ticket, "route", None)
    value = (route or {}).get("effective", {}).get("skills_max") if route else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def panel_for(cfg: Any, ticket: Any) -> list[str]:
    """6.6: the baseline panel for the ticket's risk and surfaces, plus the route's extra reviewers."""
    baseline = roles.panel_for(cfg, ticket)
    route = getattr(ticket, "route", None)
    extra = (route or {}).get("effective", {}).get("panel_extra") or [] if route else []
    return list(dict.fromkeys([*baseline, *extra]))


def signoff_mode(ticket: Any) -> str:
    route = getattr(ticket, "route", None)
    return (route or {}).get("effective", {}).get("signoff", "signer") if route else "signer"


# ---------------------------------------------------------------------------------------------------------------
# J4: diffstat upgrade at verify -> review


@dataclass(frozen=True)
class Diffstat:
    lines: int
    files: int
    paths: tuple[str, ...]


def diffstat(cfg: Any, ticket: Any) -> Diffstat:
    """`git diff --numstat origin/<base>...HEAD` of the ticket's worktree (binary files count no lines). `-z` gives
    NUL-terminated records with verbatim paths: git would quote and escape a non-ASCII, tab or quote path otherwise."""
    from agent_factory.gitops import git

    out = git(
        Path(ticket.worktree),
        "diff",
        "--numstat",
        "-z",
        "--no-renames",
        f"refs/remotes/origin/{cfg.base_branch}...HEAD",
    ).stdout
    lines, paths = 0, []
    for row in out.split("\0"):
        parts = row.split("\t", 2)
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        lines += (int(added) if added.isdigit() else 0) + (int(deleted) if deleted.isdigit() else 0)
        paths.append(path)
    return Diffstat(lines, len(paths), tuple(paths))


def exceeded(entry: Mapping[str, Any], stat: Diffstat) -> tuple[str, Any] | None:
    """The first threshold of a template entry the diffstat exceeds, as (key, value), or None."""
    from agent_factory.gitops import path_matches

    rule = entry.get("upgrade_if") or {}
    if not rule or not entry.get("upgrade_to"):
        return None
    if "lines_changed" in rule and stat.lines > rule["lines_changed"]:
        return "lines_changed", stat.lines
    if "files_changed" in rule and stat.files > rule["files_changed"]:
        return "files_changed", stat.files
    for path in stat.paths:
        if path_matches(path, list(rule.get("paths") or [])):
            return "paths", path
    return None


def _walk(
    templates: Mapping[str, Any], start: str, stat: Diffstat, effective: dict[str, Any], chain: str | None
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    current = start
    hops: list[dict[str, Any]] = []
    while (hit := exceeded(templates[current], stat)) is not None:
        target = templates[current]["upgrade_to"]
        if target not in templates or templates[target]["order"] >= templates[current]["order"]:
            raise AssertionError(f"route snapshot upgrade {current} -> {target} is not to a stricter template")
        effective = join(effective, effective_of(target, templates[target]))
        hop = {"from": current, "to": target, "threshold": hit[0], "value": hit[1]}
        hops.append({**hop, "chain": chain} if chain else hop)
        current = target
        if len(hops) > len(templates) - 1:
            raise AssertionError("route upgrade did not reach a fixed point")
    return current, effective, hops


def upgrade_hops(snapshot: Mapping[str, Any], stat: Diffstat) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """Apply the upgrade to a fixed point (6.4): (final template, joined effective route, hops). Each hop goes to a
    strictly lower `order`, so the loop ends within (templates - 1) hops; the bound is asserted. A connector route
    keeps the built-in route as its `floor` (9.2): that chain is walked too (hops marked `chain = "built-in"`), and
    the ticket ends on the stricter of the two templates with both joined."""
    templates = snapshot["templates"]
    floor = snapshot.get("floor") or {}
    if floor.get("template") not in templates:
        return _walk(templates, snapshot["template"], stat, dict(snapshot["effective"]), None)
    # each chain continues from its own cursor, so a chain that fell behind keeps its later upgrades
    start = floor.get("mapped") if floor.get("mapped") in templates else snapshot["template"]
    mapped, effective, hops = _walk(templates, start, stat, dict(snapshot["effective"]), "mapped")
    reached, effective, more = _walk(templates, floor["template"], stat, effective, "built-in")
    current = min((snapshot["template"], mapped, reached), key=lambda name: templates[name]["order"])
    # scrutiny is joined from both chains; budget, max_cycles, groups and skills_max are the winning template's
    return current, join(effective, effective_of(current, templates[current])), hops + more


def upgrade(cfg: Any, store: Any, ticket: Any, stat: Diffstat | None = None) -> list[dict[str, Any]]:
    """Upgrade a routed ticket after a green verify and record it before the panel is chosen."""
    snapshot = getattr(ticket, "route", None)
    if not snapshot:
        return []
    from agent_factory.ext import engine

    stat = stat or diffstat(cfg, ticket)
    current, effective, hops = upgrade_hops(snapshot, stat)
    inputs = {"from": snapshot["template"], "lines_changed": stat.lines, "files_changed": stat.files}
    rule = f"upgrade.{hops[-1]['threshold']}" if hops else "upgrade.none"
    engine.record_only(
        store, ticket, "upgrade", current if hops else "stay", rule, {**inputs, "paths": list(stat.paths)}
    )
    if not hops:
        return []
    for hop in hops:
        store.event(ticket.id, "route.upgraded", hop)
    updated = {**snapshot, "template": current, "effective": effective, "upgrades": [*snapshot["upgrades"], *hops]}
    if snapshot.get("floor"):  # both cursors move on: the next check starts each chain where it stopped
        floor = dict(snapshot["floor"])
        for hop in hops:
            floor["template" if hop.get("chain") == "built-in" else "mapped"] = hop["to"]
        updated["floor"] = floor
    save_route(cfg, store, ticket, updated)
    return hops


# ---------------------------------------------------------------------------------------------------------------
# J6: optional router classifier, forge route, forge reroute


def classifier_prompt(cfg: Any, facts: Facts, tied: tuple[str, ...]) -> str:
    lines = ["## Decision: route-template", "Pick the pipeline template for this ticket. Allowed answers:"]
    for name in tied:
        template = template_of(cfg.jev, name)
        match = {key: list(value) for key, value in template.match.items()}
        lines.append(f"- `{name}`: order {template.order}, match {json.dumps(match)}, signoff {template.signoff}")
    view = facts.view(True)
    lines += [
        "",
        f"Facts: risk={view['risk']} surfaces={','.join(view['surfaces']) or 'none'} type={view['type']}"
        f" size={view['size']}",
        "Answer `VERDICT: ROUTE template=<one of the allowed answers>` or `VERDICT: ABSTAIN`.",
    ]
    return "\n".join(lines)


def classify(cfg: Any, store: Any, ticket: Any, facts: Facts, choice: Choice) -> Choice:
    """6.5: the router picks among the tied templates only; anything else keeps the strictest tied template."""
    from agent_factory import agent

    cycle = int(ticket.cycle or 0)
    outcome, verdict = agent.run_role(
        cfg,
        store,
        ticket,
        "router",
        cycle,
        skills=(),
        extra_prompt=classifier_prompt(cfg, facts, choice.tied),
        verdict_context={"templates": list(choice.tied)},
        max_attempts=1,
    )
    if outcome == "violation":  # the checkout is no longer trustworthy: never route on as if nothing happened
        raise RoleFailed("router", outcome, verdict)
    if outcome == "ok" and verdict == "ROUTE":
        text = (Path(store.artifact_dir(ticket.id)) / roles.artifact_name("router", cycle)).read_text(encoding="utf-8")
        _, fields = roles.parse_verdict(text)
        if fields.get("template") in choice.tied:
            return Choice(fields["template"], "classifier", choice.candidates, choice.tied, "router classifier pick")
    store.event(ticket.id, "route.classifier-ignored", {"outcome": outcome, "detail": verdict, "tied": choice.tied})
    return choice


def explain(cfg: Any, facts: Facts) -> list[dict[str, Any]]:
    """Per configured template: does it match this ticket, and how specific is it (`forge route --explain`)."""
    rows = []
    for template in sorted(cfg.jev.templates.values(), key=lambda t: t.order):
        rows.append(
            {
                "template": template.name,
                "order": template.order,
                "trust_labels": template.trust_labels,
                "matches": template_matches(template, facts.view(template.trust_labels)),
                "specificity": specificity(template),
            }
        )
    return rows


def reroute(cfg: Any, store: Any, ticket: Any, name: str, force: bool = False) -> dict[str, Any]:
    """Owner override (6.8): re-resolve the ticket against the current config. Without `force` only a stricter
    template (lower order) or the current one is accepted, and the result is joined with the old route."""
    old = getattr(ticket, "route", None)
    if not old:
        raise ValueError(f"{ticket.id} has no route yet (it is routed when triage accepts it)")
    if ticket.phase in ("landed", "declined"):
        raise ValueError(f"{ticket.id} is {ticket.phase}; a finished ticket cannot be rerouted")
    if name not in cfg.jev.templates:
        raise ValueError(f"unknown template {name!r} (known: {', '.join(cfg.jev.templates) or 'none'})")
    current_order = old["templates"][old["template"]]["order"]
    target = cfg.jev.templates[name]
    if not force and target.order > current_order:
        raise ValueError(
            f"refused: {name} (order {target.order}) is looser than {old['template']} (order {current_order});"
            " use --force to replace the route"
        )
    facts = Facts.from_dict(old["facts"])
    snapshot = build_snapshot(cfg, Choice(name, "override", (name,), (), "owner override"), facts)
    if not force:
        snapshot["effective"] = join(old["effective"], snapshot["effective"])
        snapshot["upgrades"] = list(old.get("upgrades") or [])
        if (old.get("floor") or {}).get("template") in old["templates"]:  # a connector route's built-in floor
            snapshot["templates"] = {**old["templates"], **snapshot["templates"]}
            snapshot["floor"] = {**old["floor"], "mapped": name}
    new_hash = route_hash(snapshot)
    store.event(
        ticket.id,
        "route.override",
        {"from": old["template"], "to": name, "force": force, "old_sha256": old["sha256"], "new_sha256": new_hash},
    )
    save_route(cfg, store, ticket, snapshot)
    _reopen_gates(store, store.get(ticket.id), name, old["effective"], snapshot["effective"])
    return snapshot


GATED = ("signoff", "land")  # phases that come after the review panel and the signoff gate have passed
GATE_ROLES = ("signer", "council")  # with every `reviewer*` role: the roles whose approvals a ticket lands on


def _gate_role(role: str) -> bool:
    return role.startswith("reviewer") or role in GATE_ROLES


def _gates(effective: Mapping[str, Any]) -> tuple[Any, ...]:
    weights = effective.get("weights") or {}
    gate_weights = sorted((role, w) for role, w in weights.items() if _gate_role(role))
    gate_groups = sorted((role, g) for role, g in (effective.get("groups") or {}).items() if _gate_role(role))
    return sorted(effective.get("panel_extra") or []), effective.get("signoff", "signer"), gate_weights, gate_groups


def _reopen_gates(store: Any, ticket: Any, name: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> None:
    """A route whose review panel, signoff, gate weights or reviewer/signer/council groups changed sends a ticket
    past review back to review: approvals given under the old route do not count for the new one, and landing never
    re-checks them."""
    past_review = ticket.phase in GATED or (ticket.phase == "needs-owner" and ticket.resume_phase in GATED)
    if _gates(old) == _gates(new) or not past_review:
        return
    note = f"rerouted to {name}: review and signoff run again"
    if ticket.phase != "needs-owner":
        ticket = store.move(ticket.id, "needs-owner", note, resume_phase="review")
    store.move(ticket.id, "review", note)


def _open(args: argparse.Namespace) -> tuple[Any, Any]:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    root = Path(getattr(args, "project_root", None) or Path.cwd())
    return load_config(root), open_store(root)


def cmd_route(args: argparse.Namespace) -> int:
    cfg, store = _open(args)
    with store:
        ticket = store.get(args.ticket)
    route = ticket.route
    if not route:
        print(f"{ticket.id}: not routed yet ({'JEV is off: no [jev] table' if not enabled(cfg) else ticket.phase})")
        return 1
    if args.json:
        print(json.dumps(route, indent=2, sort_keys=True))
        return 0
    print(_summary(route))
    if args.explain:
        print("\nTemplates in the current config (the ticket keeps its snapshot until forge reroute):")
        for row in explain(cfg, Facts.from_dict(route["facts"])):
            mark = "match" if row["matches"] else "no match"
            print(
                f"  {row['template']:<16} order {row['order']:<4} specificity {row['specificity']}  {mark}"
                f"{'  (trust_labels)' if row['trust_labels'] else ''}"
            )
    return 0


def cmd_reroute(args: argparse.Namespace) -> int:
    cfg, store = _open(args)
    with store:
        snapshot = reroute(cfg, store, store.get(args.ticket), args.template, force=args.force)
    print(f"{args.ticket}: routed to {snapshot['template']} ({'replaced' if args.force else 'joined'})")
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("route", help="show a ticket's JEV route: facts, candidates, rule and weights")
    parser.add_argument("ticket")
    parser.add_argument("--explain", action="store_true", help="also match every template of the current config")
    parser.add_argument("--json", action="store_true", help="the route snapshot as JSON")
    parser.set_defaults(func=cmd_route)
    parser = subparsers.add_parser(
        "reroute", help="owner: route a ticket to another template (stricter unless --force)"
    )
    parser.add_argument("ticket")
    parser.add_argument("--template", required=True)
    parser.add_argument("--force", action="store_true", help="replace the route instead of joining it")
    parser.set_defaults(func=cmd_reroute)

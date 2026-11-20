# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""JEV decision engine (design section 6.9, owner decision D7): every small decision is settled by a declarative rule
table with zero model calls, recorded with the rule that made it, and replayable.

- `resolve()` builds the effective tables: the built-in `jev_rules.toml`, the compiled short forms ([jev.labels],
  [council] triggers and appeal) and the project's `[jev.decisions.*]` (low impact: replaced; safety `strictest` /
  `union`: added to; `failure-action`: replaced, validated).
- `evaluate()` is the pure evaluator for the four semantics.
- `decide()` evaluates, falls back only when no rule decides (strict default, needs-owner, or for low-impact
  decisions one constrained `router` call), combines scrutiny decisions monotonically per ticket, and records the
  decision (row, `jev.decided` event, `decisions.md` line) before returning it.
- `replay()`, `report()` and `explain()` read the records; they never write config.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

from agent_factory import __version__, roles
from agent_factory.ext import vocab
from agent_factory.ext.settings import DecisionRule, DecisionTable, parse_decision, when_vocabularies

BUILTIN_RULES = Path(__file__).resolve().parents[1] / "jev_rules.toml"
DECISIONS_ARTIFACT = "decisions.md"
# Decisions whose rules live in a table; the others have their own config form and are recorded only.
TABLE_DRIVEN = (
    "ask-or-proceed",
    "ticket-type",
    "ticket-size",
    "risk-bump",
    "review-panel",
    "council-needed",
    "failure-action",
    "wait-backoff",
    "signoff-weight",
)
CONFIGURED_ELSEWHERE = {
    "route-template": "[jev.templates]",
    "role-tier": "[jev.weight] and the templates' weight",
    "budget": "[budget] and the templates' budget",
    "upgrade": "the templates' upgrade_if and upgrade_to",
    "skills": "[skills]",
    "member": "[groups]",
    "council-roster": "[council.rosters]",
}
# Scrutiny decisions never decrease for a ticket (6.9.3): the new value is combined with the previous one.
MONOTONE = ("risk-bump", "review-panel", "council-needed")
# Held from fallback admission to the record of its decision (re-entrant: the router step may decide its own retries).
FALLBACK_ADMISSION = threading.RLock()
FIXED_WAIT_MINUTES = 15
MAX_BACKOFF_MINUTES = 240


class EngineError(ValueError):
    """The effective rule tables are inconsistent (reported as a configuration error)."""


class NeedsOwner(Exception):
    """A decision in `needs-owner` fallback mode found no rule: the ticket goes to the owner (6.9.4)."""

    def __init__(self, decision: str, reason: str = "") -> None:
        super().__init__(f"JEV decision {decision} needs the owner: {reason or 'no rule decides it'}")
        self.decision = decision


@dataclass(frozen=True)
class Outcome:
    """A decision. `value` is a string, or a tuple for `union` tables; None only when `decided_by == "owner"`."""

    value: Any
    rule_id: str | None
    decided_by: str
    reason: str = ""
    prompt_sha256: str | None = None
    attempt_id: int | None = None
    cost_usd: float | None = None


# ---------------------------------------------------------------------------------------------------------------
# J8: tables


class _Reader:
    def __init__(self, where: str) -> None:
        self.where = where

    def fail(self, message: str) -> EngineError:
        return EngineError(f"{self.where}: {message}")

    def only_keys(self, data: dict, allowed: set[str], where: str) -> None:
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise self.fail(f"unknown key(s) in {where}: {', '.join(unknown)}")

    def string(self, data: dict, key: str, where: str, default: str | None) -> str | None:
        value = data.get(key, default)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise self.fail(f"{where}.{key} must be a non-empty string")
        return value

    def integer(self, data: dict, key: str, where: str, default: int, minimum: int) -> int:
        value = data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise self.fail(f"{where}.{key} must be an integer >= {minimum}")
        return value

    def boolean(self, data: dict, key: str, where: str, default: bool) -> bool:
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise self.fail(f"{where}.{key} must be true or false")
        return value

    def string_list(self, data: dict, key: str, where: str, default: list[str]) -> list[str]:
        value = data.get(key, default)
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise self.fail(f"{where}.{key} must be a list of non-empty strings")
        return list(value)


def builtin_tables() -> dict[str, DecisionTable]:
    data = tomllib.loads(BUILTIN_RULES.read_text(encoding="utf-8"))
    reader = _Reader(str(BUILTIN_RULES.name))
    vocabularies = when_vocabularies(roles.ROLES, ())
    return {name: parse_decision(reader, name, raw, vocabularies) for name, raw in data["jev"]["decisions"].items()}


def _label_rules(cfg: Any, key: str) -> tuple[DecisionRule, ...]:
    labels = getattr(getattr(cfg, "jev", None), "labels", None) or {}
    return tuple(
        DecisionRule(f"{key}.label.{label}", {"labels": (label,)}, table[key])
        for label, table in labels.items()
        if key in table
    )


def _council_rules(cfg: Any) -> tuple[DecisionRule, ...]:
    council = getattr(cfg, "council", None)
    if council is None:
        return ()
    rules = []
    for trigger in council.triggers:
        kind, _, value = trigger.partition(":")
        when_key = {"risk": "risk", "surface": "surfaces", "review": "review"}[kind]
        rule_id = "council.trigger.split-at-limit" if kind == "review" else f"council.trigger.{kind}-{value}"
        rules.append(DecisionRule(rule_id, {when_key: (value,)}, "council"))
    if council.appeal:
        rules.append(DecisionRule("council.appeal", {"signer_verdict": ("ESCALATE",)}, "council"))
    return tuple(rules)


def _stricter(values: Sequence[str], one: Any, other: Any) -> Any:
    return one if values.index(one) >= values.index(other) else other


def resolve(cfg: Any) -> dict[str, DecisionTable]:
    """The effective decision tables of a config. Raises EngineError on an inconsistent merge."""
    tables = builtin_tables()
    for key, name in (("type", "ticket-type"), ("size", "ticket-size")):
        tables[name] = replace(tables[name], rules=_label_rules(cfg, key) + tables[name].rules)
    tables["council-needed"] = replace(
        tables["council-needed"], rules=tables["council-needed"].rules + _council_rules(cfg)
    )
    project = getattr(getattr(cfg, "jev", None), "decisions", None) or {}
    for name, own in project.items():
        if name in CONFIGURED_ELSEWHERE:
            raise EngineError(f"jev.decisions.{name}: this decision is configured through {CONFIGURED_ELSEWHERE[name]}")
        base = tables[name]
        if base.impact == "safety" and base.semantics in ("strictest", "union"):
            if own.semantics != base.semantics or not set(own.values) <= set(base.values):
                raise EngineError(
                    f"jev.decisions.{name}: project rules are added to the built-in table, so its semantics must"
                    f" stay {base.semantics} and its values come from {', '.join(base.values)}"
                )
            known = {rule.id: rule for rule in base.rules}
            added = []
            for rule in own.rules:
                if rule.id in known:
                    if known[rule.id] != rule:
                        raise EngineError(f"jev.decisions.{name}: rule {rule.id} would change a built-in safety rule")
                    continue
                added.append(rule)
            default = base.default if base.semantics == "union" else _stricter(base.values, own.default, base.default)
            fallback = own.fallback if own.fallback != "llm" else base.fallback
            tables[name] = replace(
                base,
                rules=base.rules + tuple(added),
                default=default,
                fallback=fallback,
                trust_labels=base.trust_labels or own.trust_labels,
            )
        else:
            tables[name] = own
    return tables


def tables_json(tables: Mapping[str, DecisionTable]) -> dict[str, Any]:
    def plain(value: Any) -> Any:
        if isinstance(value, tuple):
            return [plain(item) for item in value]
        if isinstance(value, dict):
            return {key: plain(item) for key, item in value.items()}
        return value

    out = {}
    for name in sorted(tables):
        table = tables[name]
        out[name] = {
            "impact": table.impact,
            "semantics": table.semantics,
            "values": list(table.values),
            "default": plain(table.default),
            "fallback": table.fallback,
            "tie": table.tie,
            "trust_labels": table.trust_labels,
            "rules": [{"id": rule.id, "when": plain(rule.when), "then": plain(rule.then)} for rule in table.rules],
        }
    return out


def tables_from_json(data: Mapping[str, Any]) -> dict[str, DecisionTable]:
    def when(raw: Mapping[str, Any]) -> dict[str, Any]:
        return {key: dict(value) if isinstance(value, dict) else tuple(value) for key, value in raw.items()}

    def value(raw: Any) -> Any:
        return tuple(raw) if isinstance(raw, list) else raw

    return {
        name: DecisionTable(
            decision=name,
            impact=raw["impact"],
            semantics=raw["semantics"],
            values=tuple(raw["values"]),
            default=value(raw["default"]),
            fallback=raw["fallback"],
            tie=raw["tie"],
            trust_labels=raw["trust_labels"],
            rules=tuple(DecisionRule(r["id"], when(r["when"]), value(r["then"])) for r in raw["rules"]),
        )
        for name, raw in data.items()
    }


def rules_sha256(rules: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of the tables plus the package version (6.9.5)."""
    body = json.dumps({"version": __version__, "rules": rules}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def snapshot_rules(cfg: Any) -> tuple[dict[str, Any], str]:
    rules = tables_json(resolve(cfg))
    return rules, rules_sha256(rules)


def tables_for(cfg: Any, ticket: Any) -> tuple[dict[str, DecisionTable], dict[str, Any], str]:
    """A routed ticket decides with the rules frozen in its route snapshot; before routing, the current config."""
    route = getattr(ticket, "route", None) or {}
    if route.get("rules"):
        return tables_from_json(route["rules"]), route["rules"], route["rules_sha256"]
    rules, sha = snapshot_rules(cfg)
    return tables_from_json(rules), rules, sha


# ---------------------------------------------------------------------------------------------------------------
# J8: evaluation


def tokens(text: str) -> list[str]:
    """`text_any` keyword features: the 8.4 tokeniser (lower-case words, stop words dropped), sorted."""
    from agent_factory.ext import skills

    return sorted(skills.tokens(text or ""))


def request_tokens(store: Any, ticket: Any) -> list[str]:
    """Keyword features of the request: its title, body and the requester's answers (6.9.5)."""
    current = store.get(ticket.id)
    return tokens(f"{current.title}\n{request_text(store, current)}")


def _compare(actual: Any, condition: Mapping[str, float]) -> bool:
    if isinstance(actual, bool) or not isinstance(actual, int | float):
        return False
    checks = {
        "lt": lambda limit: actual < limit,
        "le": lambda limit: actual <= limit,
        "gt": lambda limit: actual > limit,
        "ge": lambda limit: actual >= limit,
    }
    return all(checks[op](limit) for op, limit in condition.items())


def holds(when: Mapping[str, Any], inputs: Mapping[str, Any]) -> bool:
    """A rule holds when every `when` key holds; a missing input never holds; a list means "any of"."""
    from agent_factory.gitops import path_matches

    for key, condition in when.items():
        actual = inputs.get(key)
        if actual is None:
            return False
        if key in vocab.WHEN_NUMBER_KEYS:
            if not _compare(actual, condition):
                return False
            continue
        items = list(actual) if isinstance(actual, list | tuple | set) else [actual]
        if key in ("paths", "protected"):
            if not any(path_matches(str(path), list(condition)) for path in items):
                return False
        elif key == "template_missing":
            missing = {str(item).lower() for item in items}
            wanted = {str(item).lower() for item in condition}
            if not (missing & wanted or ("*" in wanted and missing)):  # "*": any required heading is missing
                return False
        elif not set(map(str, items)) & set(condition):
            return False
    return True


def evaluate(table: DecisionTable, inputs: Mapping[str, Any], text_rules_max: int = 1) -> Outcome | None:
    """Apply the table's semantics. None means no rule decided (a fallback is needed). A `union` table with no
    matching rule decides the empty set (`<decision>.none`)."""
    matched: list[DecisionRule] = []
    text_rules = 0
    for rule in table.rules:
        if not holds(rule.when, inputs):
            continue
        if "text_any" in rule.when:
            if text_rules >= text_rules_max:
                continue
            text_rules += 1
        matched.append(rule)
        if table.semantics == "first-match":
            return Outcome(rule.then, rule.id, "rule")
    rank = {value: index for index, value in enumerate(table.values)}
    if table.semantics == "union":
        picked = {item for rule in matched for item in rule.then}
        value = tuple(item for item in table.values if item in picked)
        rule_id = ",".join(rule.id for rule in matched) or f"{table.decision}.none"
        return Outcome(value, rule_id, "rule")
    if not matched:
        return None
    if table.semantics == "most-specific":
        top = max(len(rule.when) for rule in matched)
        best = [rule for rule in matched if len(rule.when) == top]
        if len(best) > 1:
            if table.tie == "fallback":
                return None
            if table.tie == "first":
                return Outcome(best[0].then, best[0].id, "rule")
        matched = best
    winner = max(matched, key=lambda rule: rank[rule.then])
    first = next(rule for rule in matched if rule.then == winner.then)
    return Outcome(first.then, first.id, "rule")


def combine(table: DecisionTable, outcome: Outcome, previous: Any) -> Outcome:
    """Scrutiny decisions never decrease for a ticket (6.9.3)."""
    if previous is None or outcome.value is None:
        return outcome
    if table.semantics == "union":
        merged = tuple(item for item in table.values if item in set(outcome.value) | set(previous))
        return replace(outcome, value=merged)
    if table.values.index(previous) > table.values.index(outcome.value):
        return replace(outcome, value=previous, rule_id=f"previous:{outcome.rule_id}")
    return outcome


def with_base(table: DecisionTable, outcome: Outcome, base: Sequence[str] | None) -> Outcome:
    """A `union` decision may start from a computed base (review-panel: the baseline panel and `panel_extra`)."""
    if not base or table.semantics != "union" or outcome.value is None:
        return outcome
    merged = set(outcome.value) | set(base)
    return replace(outcome, value=tuple(item for item in table.values if item in merged))


def as_text(value: Any) -> str:
    if isinstance(value, tuple | list):
        return ",".join(value) or "none"
    return str(value)


def from_text(table: DecisionTable, text: str) -> Any:
    if table.semantics == "union":
        return () if text == "none" else tuple(text.split(","))
    return text


# ---------------------------------------------------------------------------------------------------------------
# J9: deciding and recording


def _previous(store: Any, ticket_id: str, decision: str) -> str | None:
    found = store.decisions(ticket_id, decision)
    return found[-1]["value"] if found else None


def _append_line(store: Any, ticket_id: str, line: str) -> None:
    path = Path(store.artifact_dir(ticket_id)) / DECISIONS_ARTIFACT
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")


def _keep_rules(store: Any, ticket_id: str, rules: Mapping[str, Any], sha: str) -> None:
    """Keep the tables a decision used next to the ticket, so `forge jev replay` can re-run it later."""
    path = Path(store.artifact_dir(ticket_id)) / f"rules-{sha[:12]}.json"
    if not path.exists():
        path.write_text(json.dumps(rules, sort_keys=True, indent=1), encoding="utf-8", newline="\n")


def record(
    store: Any,
    ticket: Any,
    decision: str,
    outcome: Outcome,
    inputs: Mapping[str, Any],
    *,
    rules_sha: str | None,
    allowed: Sequence[str] | None = None,
    cycle: int | None = None,
) -> None:
    current = store.get(ticket.id)
    value = "needs-owner" if outcome.decided_by == "owner" else as_text(outcome.value)
    store.record_decision(
        current.id,
        cycle=cycle if cycle is not None else current.cycle,
        phase=current.phase,
        decision=decision,
        value=value,
        rule_id=outcome.rule_id,
        decided_by=outcome.decided_by,
        rules_sha256=rules_sha,
        inputs=dict(inputs),
        allowed=list(allowed) if allowed is not None else None,
        prompt_sha256=outcome.prompt_sha256,
        attempt_id=outcome.attempt_id,
        cost_usd=outcome.cost_usd,
    )
    rule = f"rule {outcome.rule_id}" if outcome.rule_id else "no rule"
    rules = f", rules {rules_sha[:8]}" if rules_sha else ""
    reason = f"; {outcome.reason}" if outcome.reason else ""
    _append_line(store, current.id, f"- {decision} = {value} ({rule}, by {outcome.decided_by}{rules}{reason})")


def record_only(store: Any, ticket: Any, decision: str, value: Any, rule_id: str, inputs: Mapping[str, Any]) -> None:
    """Decisions with their own config form (route, tier, budget, upgrade, member) are recorded as decided by rule."""
    record(store, ticket, decision, Outcome(value, rule_id, "rule"), inputs, rules_sha=None)


def decide(
    cfg: Any,
    store: Any,
    ticket: Any,
    decision: str,
    inputs: Mapping[str, Any],
    *,
    cycle: int | None = None,
) -> Outcome:
    """Evaluate a table-driven decision, fall back only when no rule decides, record it, and return it."""
    tables, rules, sha = tables_for(cfg, store.get(ticket.id))
    table = tables[decision]
    inputs = with_context(cfg, store, ticket, table, inputs)
    if decision in MONOTONE:
        previous = _previous(store, ticket.id, decision)
        inputs["previous"] = previous
    outcome = evaluate(table, inputs, inputs.get("text_rules_max", cfg.jev.engine.text_rules_max))
    if outcome is None:
        # Admission, the router call and its record are one step, so the fallback caps see every paid call
        # (the run lock allows one runner per project, so a process-wide lock is enough).
        with FALLBACK_ADMISSION:
            outcome = fallback(cfg, store, ticket, table, inputs, cycle)
            return _settle(store, ticket, decision, table, outcome, inputs, rules, sha, cycle)
    return _settle(store, ticket, decision, table, outcome, inputs, rules, sha, cycle)


# Ticket-level inputs a rule may test but a caller did not pass: filled in (and recorded, so replay sees them)
# only when a rule of the table uses the key. `protected` globs over the touched paths, like `paths`.
CONTEXT: dict[str, Any] = {
    "risk": lambda cfg, store, ticket, table, inputs: ticket.risk or "medium",
    "surfaces": lambda cfg, store, ticket, table, inputs: list(ticket.surfaces),
    "template": lambda cfg, store, ticket, table, inputs: (ticket.route or {}).get("template"),
    "signoff": lambda cfg, store, ticket, table, inputs: ((ticket.route or {}).get("effective") or {}).get("signoff"),
    "phase": lambda cfg, store, ticket, table, inputs: ticket.phase,
    "cycle": lambda cfg, store, ticket, table, inputs: int(ticket.cycle or 0),
    "protected": lambda cfg, store, ticket, table, inputs: inputs.get("paths"),
    "labels": lambda cfg, store, ticket, table, inputs: list(_source_labels(store, ticket.id)),
    "text_any": lambda cfg, store, ticket, table, inputs: request_tokens(store, ticket),
    "type": lambda cfg, store, ticket, table, inputs: _route_fact(ticket, table, "type"),
    "size": lambda cfg, store, ticket, table, inputs: _route_fact(ticket, table, "size"),
    "cost_usd": lambda cfg, store, ticket, table, inputs: _spend(cfg, store, ticket)[0],
    "budget_used": lambda cfg, store, ticket, table, inputs: _spend(cfg, store, ticket)[1],
    "paths": lambda cfg, store, ticket, table, inputs: _diff(cfg, ticket, "paths"),
    "lines_changed": lambda cfg, store, ticket, table, inputs: _diff(cfg, ticket, "lines"),
    "files_changed": lambda cfg, store, ticket, table, inputs: _diff(cfg, ticket, "files"),
    "body_chars": lambda cfg, store, ticket, table, inputs: len(request_text(store, ticket)),
    "template_missing": lambda cfg, store, ticket, table, inputs: missing_headings(
        cfg, ticket, request_text(store, ticket)
    ),
}


def _diff(cfg: Any, ticket: Any, field: str) -> Any:
    """The ticket's diff against its base (J4 diffstat), once a worktree exists."""
    from agent_factory.ext import jev

    if not ticket.worktree or not Path(ticket.worktree).is_dir():
        return None
    value = getattr(jev.diffstat(cfg, ticket), field)
    return list(value) if isinstance(value, tuple) else value


def _source_labels(store: Any, ticket_id: str) -> tuple[str, ...]:
    from agent_factory.ext import jev

    return jev.source_labels(store, ticket_id)


def _route_fact(ticket: Any, table: DecisionTable, key: str) -> str | None:
    """The routed ticket's type or size: label- and title-derived values only for `trust_labels` tables (6.2)."""
    facts = (ticket.route or {}).get("facts") or {}
    return facts.get(key) if table.trust_labels else facts.get(f"trusted_{key}")


def _spend(cfg: Any, store: Any, ticket: Any) -> tuple[float, float]:
    """The ticket's USD so far and the fraction of its USD limit it has used."""
    from agent_factory.ext import budget

    spent = budget.ticket_meter(store, ticket.id).usd
    limit = budget.ticket_limits(cfg, ticket).usd
    return spent, round(spent / limit, 6) if limit else 1.0


def with_context(cfg: Any, store: Any, ticket: Any, table: DecisionTable, given: Mapping[str, Any]) -> dict[str, Any]:
    inputs = dict(given)
    used = {key for rule in table.rules for key in rule.when}
    current = store.get(ticket.id)
    for key in sorted(used & CONTEXT.keys() - inputs.keys()):
        value = CONTEXT[key](cfg, store, current, table, inputs)
        if value is not None:
            inputs[key] = value
    if "text_any" in used:
        inputs.setdefault("text_rules_max", cfg.jev.engine.text_rules_max)  # replay applies the same limit
    return inputs


def _settle(
    store: Any,
    ticket: Any,
    decision: str,
    table: DecisionTable,
    outcome: Outcome,
    inputs: dict[str, Any],
    rules: Mapping[str, Any],
    sha: str,
    cycle: int | None,
) -> Outcome:
    outcome = with_base(table, outcome, inputs.get("base"))
    if decision in MONOTONE and inputs.get("previous") is not None:
        outcome = combine(table, outcome, from_text(table, inputs["previous"]))
    _keep_rules(store, ticket.id, rules, sha)
    record(store, ticket, decision, outcome, inputs, rules_sha=sha, allowed=table.values, cycle=cycle)
    if outcome.decided_by == "owner":
        shown = {key: value for key, value in inputs.items() if key not in ("previous", "text_any", "text_rules_max")}
        raise NeedsOwner(
            decision,
            f"no rule decides it (inputs {json.dumps(shown, sort_keys=True, default=str)};"
            f" allowed {', '.join(table.values)})",
        )
    return outcome


# ---------------------------------------------------------------------------------------------------------------
# J10: constrained fallback


def decision_prompt(table: DecisionTable, inputs: Mapping[str, Any]) -> str:
    shown = {key: value for key, value in inputs.items() if key not in ("previous", "text_any", "text_rules_max")}
    lines = [
        f"## Decision: {table.decision}",
        "The tool's rules could not settle this decision. Allowed answers, least strict first:",
        *[f"- `{value}`" for value in table.values],
        "",
        "Structured inputs (data):",
        "```json",
        json.dumps(shown, sort_keys=True, indent=1, default=str),
        "```",
        "",
        "Answer `VERDICT: DECIDE value=<one allowed answer>`"
        + (" (a comma list, or none)" if table.semantics == "union" else "")
        + " or `VERDICT: ABSTAIN`.",
    ]
    return "\n".join(lines)


def _fallback_spend(store: Any, since: Any) -> tuple[float, list[float]]:
    from agent_factory.state import from_iso

    # Every paid router call counts, also one whose answer was unusable (recorded as decided by `default`).
    costs = [row for row in store.decisions() if row["cost_usd"] is not None]
    recent = sum(row["cost_usd"] for row in costs if from_iso(row["created_at"]) >= since)
    return recent, [row["cost_usd"] for row in costs]


def fallback(
    cfg: Any, store: Any, ticket: Any, table: DecisionTable, inputs: Mapping[str, Any], cycle: int | None
) -> Outcome:
    """6.9.4: strict default, needs-owner, or one constrained router call (low impact only, capped, no retry)."""
    from agent_factory.state import utcnow

    default = Outcome(table.default, None, "default")
    mode = table.fallback
    reason = "no rule matched, or a tie the table leaves to its fallback"
    store.event(ticket.id, "jev.fallback", {"decision": table.decision, "mode": mode, "reason": reason})
    if mode == "needs-owner":
        return Outcome(None, None, "owner", reason=f"no rule decides {table.decision}")
    if mode != "llm":
        return replace(default, reason="no rule matched")
    if table.impact != "low":  # validation already forbids it; a safety decision never reaches a model
        return replace(default, reason="safety decisions never use a model")
    engine = cfg.jev.engine
    spent_today, history = _fallback_spend(store, utcnow() - timedelta(hours=24))
    estimate = sum(history) / len(history) if history else 0.0
    if estimate > engine.fallback_max_usd or spent_today + estimate > engine.fallback_daily_usd:
        return replace(default, reason=f"fallback refused: estimate ${estimate:.2f} over the cap")
    from agent_factory import agent

    prompt = decision_prompt(table, inputs)
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    step = int(cycle if cycle is not None else store.get(ticket.id).cycle or 0)
    before = {row["id"] for row in store.attempts(ticket.id)}
    outcome, verdict = agent.run_role(
        cfg,
        store,
        ticket,
        "router",
        step,
        weight=engine.fallback_weight,
        skills=(),
        extra_prompt=prompt,
        verdict_context={"allowed": list(table.values), "set_valued": table.semantics == "union"},
        max_attempts=1,
    )
    attempts = [row for row in store.attempts(ticket.id) if row["id"] not in before and row["role"] == "router"]
    attempt_id = attempts[-1]["id"] if attempts else None
    cost = round(sum(row.get("cost_usd") or 0.0 for row in attempts), 6) if attempts else None
    trace = {"prompt_sha256": prompt_sha, "attempt_id": attempt_id, "cost_usd": cost}
    if outcome == "violation":
        from agent_factory.ext import jev

        raise jev.RoleFailed("router", outcome, verdict)
    if outcome == "ok" and verdict == "DECIDE":
        text = (Path(store.artifact_dir(ticket.id)) / roles.artifact_name("router", step)).read_text(encoding="utf-8")
        _, fields = roles.parse_verdict(text)
        value = from_text(table, fields["value"])
        return Outcome(value, None, "fallback", "router answer", **trace)
    return Outcome(table.default, None, "default", f"router gave no usable answer ({outcome}: {verdict})", **trace)


# ---------------------------------------------------------------------------------------------------------------
# J9: inputs of the decision points


def missing_headings(cfg: Any, ticket: Any, text: str) -> list[str]:
    """Headings the ticket's source marks required (`[sources.<source>] required_headings`) that the text lacks."""
    required = ((getattr(cfg, "sources", None) or {}).get(ticket.source) or {}).get("required_headings") or []
    present = {m.group(1).strip().lower() for m in re.finditer(r"^\s*#+\s*(.+?)\s*#*\s*$", text, re.M)}
    return [heading for heading in required if heading.lower() not in present]


def request_text(store: Any, ticket: Any) -> str:
    """The request body plus the requester's answers so far (an answer can complete a request)."""
    folder = Path(store.artifact_dir(ticket.id))
    answers = [path.read_text(encoding="utf-8") for path in sorted(folder.glob("answer-*.md"))]
    return "\n".join([store.get_body(ticket.id), *answers]).strip()


def ask_inputs(cfg: Any, store: Any, ticket: Any) -> dict[str, Any]:
    from agent_factory.ext import jev

    text = request_text(store, ticket)
    return {
        "body_chars": len(text),
        "template_missing": missing_headings(cfg, ticket, text),
        "labels": list(jev.source_labels(store, ticket.id)),
    }


def _plain_path(path: str) -> str:
    """A path as written, without a leading `./` or trailing punctuation; leading dots (`.github/`) stay."""
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("./")


def plan_paths(text: str) -> list[str]:
    """File paths named in plan.md: backticked tokens and words with a slash or a file extension."""
    found = re.findall(r"`([^`\s]+)`", text) + re.findall(
        r"(?<![\w/.-])([\w.-]+(?:/[\w.-]+)+|[\w-]+\.[A-Za-z]\w*)", text
    )
    return sorted({_plain_path(path) for path in found if "/" in path or "." in path.strip(".")} - {""})


def apply_risk_bump(store: Any, ticket: Any, value: Sequence[str]) -> Any:
    """Raise only: add surfaces and lift the risk (6.9.1 risk-bump)."""
    current = store.get(ticket.id)
    surfaces = sorted(set(current.surfaces) | {item for item in value if item in vocab.SURFACES})
    risk = current.risk or "medium"
    for item in value:
        if item.startswith("risk-") and vocab.RISKS.index(item[5:]) > vocab.RISKS.index(risk):
            risk = item[5:]
    if surfaces == sorted(current.surfaces) and risk == current.risk:
        return current
    return store.update(current.id, risk=risk, surfaces=surfaces)


def backoff_until(outcome_value: str, failure: Any, now: Any, policy: Any, consecutive: int) -> Any:
    """`next_check_at` for a `wait-backoff` value."""
    if outcome_value == "backoff":
        if getattr(failure, "reset_after", None):
            return now + failure.reset_after
        minutes = min(policy.rate_limit_minutes * 2 ** max(0, consecutive - 1), MAX_BACKOFF_MINUTES)
        return now + timedelta(minutes=minutes)
    if outcome_value == "credit":
        return now + timedelta(hours=policy.credit_hours)
    return now + timedelta(minutes=FIXED_WAIT_MINUTES)


def ticket_inputs(store: Any, ticket: Any, paths: Sequence[str]) -> dict[str, Any]:
    current = store.get(ticket.id)
    route = current.route or {}
    return {
        "risk": current.risk or "medium",
        "surfaces": list(current.surfaces),
        "paths": list(paths),
        "template": route.get("template"),
    }


def review_panel(cfg: Any, store: Any, ticket: Any, paths: Sequence[str]) -> list[str]:
    """6.9.1 review-panel: baseline panel + the route's extra reviewers + path rules, never shrinking."""
    current = store.get(ticket.id)
    extra = ((current.route or {}).get("effective") or {}).get("panel_extra") or []
    inputs = {**ticket_inputs(store, current, paths), "base": [*roles.panel_for(cfg, current), *extra]}
    return list(decide(cfg, store, current, "review-panel", inputs).value)


def council_needed(
    cfg: Any,
    store: Any,
    ticket: Any,
    paths: Sequence[str],
    *,
    signer_verdict: str | None = None,
    review: str | None = None,
) -> Outcome:
    """6.9.3 council-needed: signer, council or signer+council, strictest over the rules, never decreasing."""
    current = store.get(ticket.id)
    signoff = ((current.route or {}).get("effective") or {}).get("signoff", "signer")
    inputs = {**ticket_inputs(store, current, paths), "signoff": signoff}
    if signer_verdict:
        inputs["signer_verdict"] = signer_verdict
    if review:
        inputs["review"] = review
    return decide(cfg, store, current, "council-needed", inputs)


def failure_inputs(
    cfg: Any, store: Any, ticket: Any, role: str, outcome: str, attempt: int, failure_class: str | None, healthy: int
) -> dict[str, Any]:
    from agent_factory.ext import budget

    current = store.get(ticket.id)
    spent = budget.ticket_meter(store, current.id).usd
    limit = budget.ticket_limits(cfg, current).usd
    return {
        "outcome": outcome,
        "failure_class": failure_class,
        "attempt": attempt,
        "role": role,
        "phase": current.phase,
        "cycle": current.cycle,
        "cost_usd": spent,
        "budget_used": round(spent / limit, 6) if limit else 1.0,
        "healthy_members": healthy,
    }


def consecutive_failures(store: Any, member: str, failure_class: str) -> int:
    """How many of the member's latest attempts in a row failed with this class (the backoff exponent n)."""
    count = 0
    for row in reversed([a for a in store.attempts() if a.get("member") == member]):
        if row.get("failure_class") != failure_class:
            break
        count += 1
    return max(count, 1)


# ---------------------------------------------------------------------------------------------------------------
# J11: replay


def _rules_at(store: Any, ticket: Any, sha: str) -> dict[str, DecisionTable] | None:
    route = getattr(ticket, "route", None) or {}
    if route.get("rules_sha256") == sha:
        return tables_from_json(route["rules"])
    path = Path(store.artifact_dir(ticket.id)) / f"rules-{sha[:12]}.json"
    if path.is_file():
        return tables_from_json(json.loads(path.read_text(encoding="utf-8")))
    return None


def replay(cfg: Any, store: Any, ticket_id: str) -> dict[str, Any]:
    """Recompute every rule decision of a ticket from its recorded inputs and rules (6.9.5)."""
    ticket = store.get(ticket_id)
    current_sha = snapshot_rules(cfg)[1]
    rows = []
    for row in store.decisions(ticket.id):
        item = {"id": row["id"], "decision": row["decision"], "recorded": row["value"], "by": row["decided_by"]}
        if row["decision"] not in TABLE_DRIVEN or row["rules_sha256"] is None:
            rows.append({**item, "status": "recorded"})
            continue
        if row["decided_by"] in ("fallback", "owner"):
            rows.append({**item, "status": "kept", "replayed": row["value"]})  # never re-asked
            continue
        tables = _rules_at(store, ticket, row["rules_sha256"])
        if tables is None:
            rows.append({**item, "status": "missing-rules"})
            continue
        table = tables[row["decision"]]
        inputs = row["inputs"]
        outcome = evaluate(table, inputs, inputs.get("text_rules_max", cfg.jev.engine.text_rules_max))
        if outcome is None:
            outcome = Outcome(table.default, None, "default")
        outcome = with_base(table, outcome, inputs.get("base"))
        if row["decision"] in MONOTONE and inputs.get("previous") is not None:
            outcome = combine(table, outcome, from_text(table, inputs["previous"]))
        replayed = as_text(outcome.value)
        same = replayed == row["value"] and outcome.decided_by == row["decided_by"]
        rows.append({**item, "status": "same" if same else "differs", "replayed": replayed})
    shas = {row["rules_sha256"] for row in store.decisions(ticket.id) if row["rules_sha256"]}
    return {
        "ticket": ticket.id,
        "decisions": rows,
        "differences": sum(1 for row in rows if row["status"] in ("differs", "missing-rules")),
        "rules_changed": sorted(sha for sha in shas if sha != current_sha),
        "current_rules_sha256": current_sha,
    }


# ---------------------------------------------------------------------------------------------------------------
# J12: report and explain


def _pattern(table: DecisionTable, inputs: Mapping[str, Any]) -> dict[str, Any]:
    """The inputs a table can match on, normalised: paths cut to their first two segments, numbers left out."""
    out: dict[str, Any] = {}
    for key, value in inputs.items():
        if key not in vocab.WHEN_LIST_KEYS or key == "text_any" or value in (None, [], ()):
            continue
        if key == "labels" and not value:
            continue
        items = value if isinstance(value, list | tuple) else [value]
        if key in ("paths", "protected"):
            items = sorted({"/".join(str(p).split("/")[:2]) + ("/**" if str(p).count("/") >= 2 else "") for p in items})
        out[key] = sorted(map(str, items))
    return out


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, Mapping):
        return (
            "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items()) + " }" if value else "{}"
        )
    return "[" + ", ".join(_toml_value(item) for item in value) + "]"


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def _rule_toml(name: str, rule_id: str, when: Mapping[str, Any], then: Any, comment: str = "") -> list[str]:
    return [
        f"[[jev.decisions.{name}.rules]]",
        f"id = {json.dumps(rule_id)}" + (f"   # {comment}" if comment else ""),
        f"when = {_toml_value(when)}",
        f"then = {_toml_value(list(then) if isinstance(then, tuple) else then)}",
        "",
    ]


def proposals(cfg: Any, store: Any, since_days: int, decision: str | None = None) -> list[dict[str, Any]]:
    """Groups of fallback / default / needs-owner decisions by decision and normalised input pattern (6.9.6)."""
    from agent_factory.state import from_iso, utcnow

    tables = resolve(cfg)
    since = utcnow() - timedelta(days=since_days)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for row in store.decisions():
        if row["decided_by"] == "rule" or row["decision"] not in TABLE_DRIVEN:
            continue
        if decision and row["decision"] != decision:
            continue
        if from_iso(row["created_at"]) < since:
            continue
        table = tables[row["decision"]]
        pattern = _pattern(table, row["inputs"])
        key = (row["decision"], json.dumps(pattern, sort_keys=True))
        group = groups.setdefault(
            key,
            {"decision": row["decision"], "pattern": pattern, "count": 0, "values": Counter(), "cost": 0.0, "n": {}},
        )
        group["count"] += 1
        if row["decided_by"] != "owner":
            group["values"][row["value"]] += 1
        group["cost"] += row["cost_usd"] or 0.0
        for nkey in vocab.WHEN_NUMBER_KEYS:
            number = row["inputs"].get(nkey)
            if isinstance(number, int | float) and not isinstance(number, bool):
                low, high = group["n"].get(nkey, (number, number))
                group["n"][nkey] = (min(low, number), max(high, number))
    out = []
    for (name, text), group in sorted(groups.items()):
        table = tables[name]
        when: dict[str, Any] = dict(group["pattern"])
        for nkey, (low, high) in sorted(group["n"].items()):
            when[nkey] = {"ge": low, "le": high}
        if group["values"]:
            then_text = group["values"].most_common(1)[0][0]
        else:
            then_text = as_text(table.default)
        then = from_text(table, then_text)
        digest = hashlib.sha256(f"{name}|{text}".encode()).hexdigest()[:4]
        if _adopted(table, f"proposed.{name}.{digest}", when):
            continue  # the owner already pasted this rule: proposing it again would repeat its id
        out.append(
            {
                "decision": name,
                "id": f"proposed.{name}.{digest}",
                "count": group["count"],
                "values": dict(group["values"]),
                "fallback_cost_usd": round(group["cost"], 6),
                "when": when,
                "then": then,
                "uses_labels": "labels" in when,
            }
        )
    return out


def _adopted(table: DecisionTable, rule_id: str, when: Mapping[str, Any]) -> bool:
    """A proposal the configured table already holds: the same rule id, or a rule with the same `when`."""
    normal = json.dumps(when, sort_keys=True, default=dict)
    return any(
        rule.id == rule_id or (rule.when and json.dumps(dict(rule.when), sort_keys=True, default=dict) == normal)
        for rule in table.rules
    )


def report_toml(cfg: Any, items: Sequence[Mapping[str, Any]], since_days: int) -> str:
    """Complete, pasteable tables: a low-impact (or failure-action) table replaces the built-in one, so it is printed
    whole with the proposals before its catch-all; an additive safety table prints only the project's own rules plus
    the proposals. `trust_labels = true` is printed whenever a rule matches on labels (6.9.2)."""
    tables = resolve(cfg)
    project = cfg.jev.decisions
    lines: list[str] = []
    for name in sorted({item["decision"] for item in items}):
        table = tables[name]
        existing_ids = {rule.id for rule in table.rules}
        mine = [item for item in items if item["decision"] == name and item["id"] not in existing_ids]
        additive = table.impact == "safety" and table.semantics in ("strictest", "union")
        existing = (
            list(project[name].rules) if additive and name in project else ([] if additive else list(table.rules))
        )
        trust = (
            table.trust_labels
            or any(item["uses_labels"] for item in mine)
            or any("labels" in rule.when for rule in existing)
        )
        lines += [
            f"[jev.decisions.{name}]",
            f"impact = {json.dumps(table.impact)}",
            f"semantics = {json.dumps(table.semantics)}",
            f"values = {_toml_value(list(table.values))}",
            f"default = {_toml_value(list(table.default) if isinstance(table.default, tuple) else table.default)}",
            f"fallback = {json.dumps(table.fallback)}",
        ]
        if table.semantics == "most-specific":
            lines.append(f"tie = {json.dumps(table.tie)}")
        if trust:
            lines.append("trust_labels = true")
        lines.append("")
        catch_all = [rule for rule in existing if not rule.when]
        body = [rule for rule in existing if rule.when]
        for rule in body:
            lines += _rule_toml(name, rule.id, rule.when, rule.then)
        for item in mine:
            values = ", ".join(f'{count} answered "{value}"' for value, count in item["values"].items())
            comment = f"{item['count']} undecided in {since_days} days" + (f", {values}" if values else "")
            lines += _rule_toml(name, item["id"], item["when"], item["then"], comment)
        for rule in catch_all:
            lines += _rule_toml(name, rule.id, rule.when, rule.then)
    return "\n".join(lines).rstrip() + "\n" if lines else ""


def explain(cfg: Any, store: Any, ticket_id: str, decision: str | None = None) -> list[dict[str, Any]]:
    """Per recorded decision: inputs, the rules that hold for them, and the winner (`forge jev explain`)."""
    ticket = store.get(ticket_id)
    out = []
    for row in store.decisions(ticket.id, decision):
        tables = _rules_at(store, ticket, row["rules_sha256"]) if row["rules_sha256"] else None
        table = (tables or {}).get(row["decision"])
        matching = [rule.id for rule in table.rules if holds(rule.when, row["inputs"])] if table else []
        out.append(
            {
                "decision": row["decision"],
                "value": row["value"],
                "rule_id": row["rule_id"],
                "decided_by": row["decided_by"],
                "inputs": row["inputs"],
                "matching_rules": matching,
                "phase": row["phase"],
                "cycle": row["cycle"],
            }
        )
    return out


def _since_days(text: str) -> int:
    match = re.fullmatch(r"(\d+)d?", text.strip())
    if not match:
        raise ValueError(f"--since takes a number of days such as 30d, not {text!r}")
    return int(match.group(1))


def cmd_jev(args: argparse.Namespace) -> int:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    root = Path(getattr(args, "project_root", None) or Path.cwd())
    cfg = load_config(root)
    with open_store(root) as store:
        if args.jev_command == "replay":
            result = replay(cfg, store, args.ticket)
            for row in result["decisions"]:
                extra = f" -> {row['replayed']}" if row.get("replayed") not in (None, row["recorded"]) else ""
                print(f"{row['status']:<13} {row['decision']:<16} {row['recorded']} ({row['by']}){extra}")
            for sha in result["rules_changed"]:
                print(f"note: rules {sha[:8]} differ from the current config ({result['current_rules_sha256'][:8]})")
            print(f"{result['ticket']}: {len(result['decisions'])} decisions, {result['differences']} differences")
            return 1 if result["differences"] else 0
        if args.jev_command == "explain":
            rows = explain(cfg, store, args.ticket, args.decision)
            if args.json:
                print(json.dumps(rows, indent=2, sort_keys=True))
                return 0
            for row in rows:
                print(
                    f"{row['decision']} = {row['value']} (rule {row['rule_id'] or '-'}, by {row['decided_by']},"
                    f" {row['phase']} cycle {row['cycle']})"
                )
                print(f"  inputs: {json.dumps(row['inputs'], sort_keys=True)}")
                print(f"  rules that hold: {', '.join(row['matching_rules']) or 'none'}")
            return 0
        days = _since_days(args.since)
        items = proposals(cfg, store, days, args.decision)
    if not items:
        print(f"# No fallback, default or needs-owner decisions in the last {days} days.")
        return 0
    print(f"# forge jev report: {sum(i['count'] for i in items)} undecided decisions in {days} days.")
    print("# Proposed rules only; forge never edits config. Paste a table into .forge/config.toml to adopt it.\n")
    print(report_toml(cfg, items, days), end="")
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("jev", help="JEV decisions: report proposed rules, explain or replay a ticket")
    sub = parser.add_subparsers(dest="jev_command", required=True)
    report = sub.add_parser("report", help="group undecided decisions and print proposed rules (read-only)")
    report.add_argument("--since", default="30d", help="window in days, such as 30d (default)")
    report.add_argument("--decision", help="only this decision id")
    explain_cmd = sub.add_parser("explain", help="a ticket's decisions with inputs and the rules that hold")
    explain_cmd.add_argument("ticket")
    explain_cmd.add_argument("--decision")
    explain_cmd.add_argument("--json", action="store_true")
    replay_cmd = sub.add_parser("replay", help="recompute a ticket's rule decisions and report any difference")
    replay_cmd.add_argument("ticket")
    parser.set_defaults(func=cmd_jev)

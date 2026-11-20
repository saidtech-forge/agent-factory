# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Budgets (design section 6.7): cost normalisation, the ticket / run / day meters, preflight and `forge budget`.

Both ticket meters are computed from the `attempts` table, nothing is stored twice: `attempts` counts every attempt
of the ticket (validity retries and infra fallbacks included, priced or not) and `usd` adds up `attempts.cost_usd`.
An attempt's cost is the CLI-reported cost, else its tokens priced by the member's `price` table, else
`[budget] unknown_attempt_usd` when the owner set it, else it is `unpriced` and adds no USD (no built-in guess, P6).

Budgets are enforced when the config has a `[jev]` or a `[budget]` table; without either forge behaves as before.
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent_factory.state import from_iso, utcnow

COST_KEYS = ("cost_usd", "total_cost_usd", "cost")
# Defaults for a member `price` without cache rates, as fractions of `input_per_mtok`: Anthropic lists cache reads at
# 0.1x and 5-minute cache writes at 1.25x the input rate, and OpenAI lists cached input at 0.1x for its current
# models. Set `cache_read_per_mtok` / `cache_write_per_mtok` when a provider differs (Claude Code writes the 1-hour
# cache, 2x; the recorded opus and sonnet rows read cache at 0.05x).
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25
# Adapters whose CLI may finish without a reported cost (design 2: Codex reports tokens only, a command template
# reports what its `usage` parser finds, Hermes `--query-file` reports nothing).
MAY_BE_UNPRICED = ("codex", "command", "hermes")
# Preflight and start_attempt run under this lock, so parallel reviewers and tickets of one `forge run` (the run lock
# allows one runner per project) are admitted one at a time and each sees the attempts admitted before it.
ADMISSION = threading.Lock()
# A run or daily hold latches for the rest of the run (keyed by database, run owner and start): an attempt that finishes
# cheaply releases its reservation, and that must not reopen admissions for retries or fallbacks of a held run.
LATCHED: dict[tuple[str, str, str], Block] = {}


@dataclass(frozen=True)
class Meter:
    attempts: int
    usd: float
    unpriced: int = 0
    estimated_usd: float = 0.0
    running: int = 0  # started, not finished: each holds `reserve_per_attempt_usd` until its cost is known


@dataclass(frozen=True)
class Limits:
    usd: float
    attempts: int


@dataclass(frozen=True)
class Block:
    """Why an attempt may not start: `ticket` limits send the ticket to needs-owner, `run` and `day` hold the run."""

    scope: str
    reason: str


def enforced(cfg: Any) -> bool:
    jev = getattr(cfg, "jev", None)
    budget = getattr(cfg, "budget", None)
    return bool(getattr(jev, "enabled", False) or getattr(budget, "configured", False))


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def usage_record(cfg: Any, usage: dict | None, runtime: str | None = None) -> dict[str, int | None] | None:
    """The normalised usage of an attempt (P1.3): the record its adapter stored, else (attempts recorded before P1.3,
    or usage built outside an adapter) derived from the raw counts with the convention of `runtime`'s adapter."""
    from agent_factory import roles
    from agent_factory.runtimes import BUILTINS
    from agent_factory.runtimes.base import normalised_usage

    usage = usage or {}
    recorded = usage.get("normalised")
    if isinstance(recorded, dict):
        return recorded
    adapter = BUILTINS.get(roles.runtime_identity(cfg, runtime)) if runtime else None
    if adapter is not None:
        return adapter.normalise(usage)
    return normalised_usage(usage, None)


def price_rates(price: dict[str, float]) -> dict[str, float]:
    """USD per million tokens of each kind. Cache rates default to the provider list ratios of the input rate."""
    rate_in = float(price.get("input_per_mtok", 0.0))
    return {
        "fresh_input": rate_in,
        "cache_read": float(price.get("cache_read_per_mtok", rate_in * CACHE_READ_FACTOR)),
        "cache_write": float(price.get("cache_write_per_mtok", rate_in * CACHE_WRITE_FACTOR)),
        "output": float(price.get("output_per_mtok", 0.0)),
    }


def priced_usd(record: dict[str, int | None], price: dict[str, float]) -> float:
    """A normalised record priced per token kind. Without a known cache split (`fresh_input` None) the whole prompt
    is charged at the input rate."""
    rates = price_rates(price)
    if record.get("fresh_input") is None:
        tokens = {"fresh_input": record.get("prompt_total"), "output": record.get("output")}
    else:
        tokens = {kind: record.get(kind) for kind in rates}
    usd = sum((tokens.get(kind) or 0) * rate for kind, rate in rates.items())
    return round(usd / 1_000_000, 6)


def attempt_cost(cfg: Any, usage: dict | None, member: Any = None) -> tuple[float | None, str]:
    """(cost_usd, cost_source) of a finished attempt."""
    usage = usage or {}
    for key in COST_KEYS:
        reported = _number(usage.get(key))
        if reported is not None:
            return round(reported, 6), "reported"
    price = getattr(member, "price", None) or {}
    record = usage_record(cfg, usage, getattr(member, "runtime", None)) if price else None
    if record is not None and (record.get("prompt_total") is not None or record.get("output") is not None):
        return priced_usd(record, price), "priced"
    unknown = getattr(getattr(cfg, "budget", None), "unknown_attempt_usd", None)
    if unknown is not None:
        return float(unknown), "estimated"
    return None, "unpriced"


def ticket_meter(store: Any, ticket_id: str) -> Meter:
    rows = store.attempts(ticket_id)
    return Meter(
        attempts=len(rows),
        usd=round(sum(row.get("cost_usd") or 0.0 for row in rows), 6),
        unpriced=sum(1 for row in rows if row.get("cost_source") == "unpriced"),
        estimated_usd=round(
            sum(row.get("cost_usd") or 0.0 for row in rows if row.get("cost_source") == "estimated"), 6
        ),
        running=sum(1 for row in rows if row.get("ended_at") is None),
    )


def ticket_limits(cfg: Any, ticket: Any) -> Limits:
    """The ticket's limits: its route's budget (6.4) else the `[budget]` caps, plus what the owner added."""
    caps = cfg.budget
    recorded = getattr(ticket, "budget", None) or {}
    usd = float(recorded.get("usd", caps.ticket_usd)) + float(recorded.get("added_usd", 0.0))
    attempts = int(recorded.get("attempts", caps.ticket_attempts)) + int(recorded.get("added_attempts", 0))
    return Limits(round(usd, 6), attempts)


def run_started_at(store: Any) -> datetime | None:
    """Start of the current `forge run`: the last time a runner took the project lock (None outside a run)."""
    lock = store.lock_info()
    return from_iso(lock["acquired_at"]) if lock else None


def run_boundary(store: Any) -> int | None:
    """Last attempt id before the current `forge run` took the lock, recorded in its `lock-acquired` event (None
    outside a run, or for a lock taken by a forge that did not record it)."""
    if store.lock_info() is None:
        return None
    acquired = store.events(None, "lock-acquired")
    after = acquired[-1]["data"].get("after_attempt") if acquired else None
    return int(after) if isinstance(after, int) else None


def run_spent(store: Any, reserve: float = 0.0) -> float:
    """USD of this run's attempts: those started after the run took the lock (running ones count at `reserve`).
    Membership is by attempt id, so a run restarted within the second of the last one starts at zero."""
    boundary = run_boundary(store)
    if boundary is None:
        return spent_since(store, run_started_at(store), reserve)
    total = sum(
        reserve if row.get("ended_at") is None else (row.get("cost_usd") or 0.0)
        for row in store.attempts()
        if row["id"] > boundary
    )
    return round(total, 6)


def spent_since(store: Any, since: datetime | None, reserve: float = 0.0) -> float:
    """USD of the attempts since `since`; attempts still running count at `reserve` each (released on finish)."""
    if since is None:
        return 0.0
    total = 0.0
    for row in store.attempts():
        stamp = row.get("ended_at") or row.get("started_at")
        if stamp and from_iso(stamp) >= since:
            total += reserve if row.get("ended_at") is None else (row.get("cost_usd") or 0.0)
    return round(total, 6)


def preflight(cfg: Any, store: Any, ticket: Any, now: datetime | None = None) -> Block | None:
    """Refuse an attempt that would cross a limit (checked before every attempt, retries and fallbacks included).
    Call it under `ADMISSION` together with `start_attempt`; running attempts hold a reservation each."""
    now = now or utcnow()
    caps = cfg.budget
    ticket = store.get(ticket.id)
    limits = ticket_limits(cfg, ticket)
    meter = ticket_meter(store, ticket.id)
    if meter.attempts >= limits.attempts:
        return Block("ticket", f"budget exhausted: {meter.attempts} of {limits.attempts} attempts")
    reserve = caps.reserve_per_attempt_usd
    held = meter.usd + meter.running * reserve
    if held + reserve > limits.usd:
        return Block("ticket", f"budget exhausted: ${held:.2f} of ${limits.usd:.2f}")
    started = run_started_at(store)
    lock = store.lock_info() or {}
    key = (str(store.db_path), str(lock.get("owner")), str(lock.get("acquired_at"))) if started else None
    if key in LATCHED:
        return LATCHED[key]
    block = _run_block(store, caps, started, now, reserve)
    if block is not None and key is not None:
        LATCHED[key] = block
    return block


def reset_latch(store: Any) -> None:
    """Forget the holds latched for this database: called when a run takes the lock."""
    for key in [key for key in LATCHED if key[0] == str(store.db_path)]:
        del LATCHED[key]


def _run_block(store: Any, caps: Any, started: datetime | None, now: datetime, reserve: float) -> Block | None:
    spent = run_spent(store, reserve) if started is not None else 0.0
    if spent + reserve > caps.run_usd:
        return Block("run", f"run budget exhausted: ${spent:.2f} of ${caps.run_usd:.2f} this run")
    day_spent = spent_since(store, now - timedelta(hours=24), reserve)
    if day_spent + reserve > caps.daily_usd:
        return Block("day", f"daily budget exhausted: ${day_spent:.2f} of ${caps.daily_usd:.2f} in 24 h")
    return None


def unpriced_sources(cfg: Any) -> list[str]:
    """Members (and group-less roles) that can produce unpriced attempts: doctor warns about each (6.7)."""
    from agent_factory import roles

    found: list[str] = []
    for group in (getattr(cfg, "groups", None) or {}).values():
        for member in group.members:
            if roles.runtime_identity(cfg, member.runtime) in MAY_BE_UNPRICED and not member.price:
                found.append(f"{group.name}/{member.name} ({member.runtime})")
    for role, entry in sorted((getattr(cfg, "roles", None) or {}).items()):
        if entry.get("group"):
            continue
        runtime = entry.get("runtime") or "claude"
        if roles.runtime_identity(cfg, runtime) in MAY_BE_UNPRICED:
            found.append(f"role {role} ({runtime})")
    return found


# ---------------------------------------------------------------------------------------------------------------
# CLI: forge budget [<ticket>] [--add USD]


def report(cfg: Any, store: Any, ticket_id: str | None, now: datetime) -> dict[str, Any]:
    from agent_factory import preflight
    from agent_factory.ext import signoff

    caps = cfg.budget
    tickets = [store.get(ticket_id)] if ticket_id else store.list()
    rows = []
    for ticket in tickets:
        meter = ticket_meter(store, ticket.id)
        limits = ticket_limits(cfg, ticket)
        rows.append(
            {
                "ticket": ticket.id,
                "phase": ticket.phase,
                "usd": meter.usd,
                "usd_limit": limits.usd,
                "attempts": meter.attempts,
                "attempts_limit": limits.attempts,
                "unpriced_attempts": meter.unpriced,
                "estimated_usd": meter.estimated_usd,
            }
        )
    return {
        "enforced": enforced(cfg),
        "run_usd": {"spent": run_spent(store), "limit": caps.run_usd},
        "daily_usd": {"spent": spent_since(store, now - timedelta(hours=24)), "limit": caps.daily_usd},
        "tickets": rows,
        # W9: what sign-off costs per ticket risk and the weight its signer was chosen for
        "signer_by_risk": signoff.cost_by_risk(store, tickets),
        # P1.1: attempts that made no progress / all attempts, and the attempts preflight refused before spawning
        "waste": preflight.waste(store, [t.id for t in tickets]),
        "run_waste": preflight.run_waste(store),
    }


def raise_budget(store: Any, ticket_id: str, usd: float) -> Any:
    """Owner command: add USD to a ticket's limit (event `budget.raised`); resume with `forge retry`."""
    if usd <= 0:
        raise ValueError("--add must be a positive amount in USD")
    ticket = store.get(ticket_id)
    recorded = dict(ticket.budget or {})
    recorded["added_usd"] = round(float(recorded.get("added_usd", 0.0)) + usd, 6)
    store.update(ticket.id, budget=recorded)
    store.event(ticket.id, "budget.raised", {"added_usd": usd, "total_added_usd": recorded["added_usd"]})
    return store.get(ticket.id)


# ---------------------------------------------------------------------------------------------------------------
# Per member: prompt floor, USD and latency (context economy P1.2, `forge budget --by-member`)


def _members(cfg: Any) -> dict[str, Any]:
    return {m.name: m for g in (getattr(cfg, "groups", None) or {}).values() for m in g.members}


def _seconds(row: dict[str, Any]) -> float | None:
    if not row.get("started_at") or not row.get("ended_at"):
        return None
    return (from_iso(row["ended_at"]) - from_iso(row["started_at"])).total_seconds()


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 1) if values else None


def member_report(cfg: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Finished attempts per group member (or per runtime, for attempts run without a group), from the normalised
    usage: average prompt tokens over all attempts and over read-only ones (the member's prompt floor for light
    review steps), cache-read share, USD, p50 seconds, and how far the price table is from a reported cost."""
    from agent_factory import roles

    members = _members(cfg)
    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("ended_at") is None:
            continue
        usage = row.get("usage")
        usage = json.loads(usage) if isinstance(usage, str) else (usage or {})
        name, group = row.get("member") or row["runtime"], row.get("group_name") or "-"
        member = members.get(row["member"]) if row.get("member") else None
        entry = stats.setdefault(
            (group, name),
            {
                "member": name,
                "group": group,
                "runtime": roles.runtime_identity(cfg, row["runtime"]),
                "prompts": [],
                "read_only": [],
                "cache_read": 0,
                "usd": 0.0,
                "unpriced": 0,
                "seconds": [],
                "deltas": [],
                "attempts": 0,
            },
        )
        entry["attempts"] += 1
        record = usage_record(cfg, usage, row["runtime"]) if usage else None
        prompt = (record or {}).get("prompt_total")
        if prompt is not None:
            entry["prompts"].append(prompt)
            entry["cache_read"] += (record or {}).get("cache_read") or 0
            if row["role"] not in roles.WRITE_ROLES:
                entry["read_only"].append(prompt)
        if row.get("cost_source"):
            usd, source = row.get("cost_usd"), row["cost_source"]
        else:  # attempts recorded before costs were stored: the cost they would have been given
            usd, source = attempt_cost(cfg, usage, member)
        entry["usd"] += usd or 0.0
        entry["unpriced"] += source == "unpriced"
        if source == "reported" and record and getattr(member, "price", None):
            entry["deltas"].append(abs(priced_usd(record, member.price) - (usd or 0.0)))
        seconds = _seconds(row)
        if seconds is not None:
            entry["seconds"].append(seconds)
    report = []
    for entry in stats.values():
        prompts, deltas = entry.pop("prompts"), entry.pop("deltas")
        read_only, seconds, cache_read = entry.pop("read_only"), entry.pop("seconds"), entry.pop("cache_read")
        report.append(
            {
                **entry,
                "measured": len(prompts),
                "avg_prompt_tokens": _mean(prompts),
                "read_only_attempts": len(read_only),
                "read_only_prompt_tokens": _mean(read_only),
                "cache_read_share": round(cache_read / sum(prompts), 3) if sum(prompts) else None,
                "usd": round(entry["usd"], 6),
                "avg_usd": round(entry["usd"] / entry["attempts"], 6),
                "p50_seconds": round(statistics.median(seconds), 1) if seconds else None,
                "meter_checked": len(deltas),
                "meter_max_delta_usd": round(max(deltas), 6) if deltas else None,
            }
        )
    unmeasured = float("inf")
    return sorted(
        report,
        key=lambda e: (e["group"], unmeasured if e["read_only_prompt_tokens"] is None else e["read_only_prompt_tokens"],
                       e["member"]),
    )  # fmt: skip


@dataclass(frozen=True)
class LightStep:
    """A read-only role that runs at the `light` weight, and the group it runs in (None: its own runtime)."""

    role: str
    group: Any = None
    template: str | None = None  # the JEV template that makes it light or picks its group; None for the base config


def _weight_of(table: dict[str, str], role: str) -> str | None:
    return table.get(role) or (table.get("reviewer-*") if role.startswith("reviewer-") else None)


def light_steps(cfg: Any, rows: list[dict[str, Any]] = ()) -> list[LightStep]:
    """Read-only roles that run at the `light` weight, with the group each runs in: `[jev.weight]` with the role's
    group, and every JEV template's weights and groups (as `jev.role_weight` and `jev.route_group` resolve them for a
    ticket routed there); (W9) a signer with a group under JEV. Extension roles count once they have run."""
    from agent_factory import roles
    from agent_factory.ext import groups, jev

    settings = getattr(cfg, "jev", None)
    weights = getattr(settings, "weight", None) or {}
    enabled = bool(getattr(settings, "enabled", False))
    ran = {row["role"] for row in rows}
    found: dict[tuple[str, str | None], LightStep] = {}

    def add(role: str, weight: str | None, group: Any, template: str | None) -> None:
        if weight == "light" or (role == "signer" and enabled and group is not None):
            found.setdefault((role, getattr(group, "name", None)), LightStep(role, group, template))

    for role in roles.ROLES:
        if role in roles.WRITE_ROLES or (role not in roles.LIFECYCLE_ROLES and role not in ran):
            continue
        add(role, _weight_of(weights, role), groups.role_group(cfg, role), None)
        if role in jev.OUTSIDE_ROUTE:
            continue
        for template in (getattr(settings, "templates", None) or {}).values():
            name = _weight_of(dict(template.groups), role)
            group = (getattr(cfg, "groups", None) or {}).get(name) if name else groups.role_group(cfg, role)
            add(role, _weight_of(dict(template.weight), role) or _weight_of(weights, role), group, template.name)
    return list(found.values())


def light_member(cfg: Any, step: LightStep) -> tuple[str, str, list[str] | None]:
    """(group or "-", member or runtime) a light step runs on (its group's cheapest, health aside), and the members
    it could use instead; for a step without a group, its runtime and None (any runtime measured without a group)."""
    from agent_factory import roles
    from agent_factory.ext import groups

    if step.group is None:
        return "-", roles.role_settings(cfg, step.role).runtime, None
    chosen = groups.select_member(cfg, step.group, step.role, "light", {}, utcnow()).member
    members = [m.name for m in step.group.members]
    return step.group.name, (chosen.name if chosen else members[0]), members


def floor_warnings(cfg: Any, rows: list[dict[str, Any]]) -> list[str]:
    """P1.2: a light read-only role that runs on the member (or runtime) with the highest measured prompt floor,
    among at least two measured alternatives it could use."""
    measured = {
        (e["group"], e["member"]): e["read_only_prompt_tokens"]
        for e in member_report(cfg, rows)
        if e["read_only_prompt_tokens"] is not None
    }
    warnings = []
    for step in light_steps(cfg, rows):
        group, used, options = light_member(cfg, step)
        if options is None:
            options = [name for where, name in measured if where == "-"]
        floors = {name: measured[(group, name)] for name in options if (group, name) in measured}
        if used not in floors or len(floors) < 2:
            continue
        lowest = min(floors, key=floors.__getitem__)
        if floors[used] == max(floors.values()) and floors[used] > floors[lowest]:
            how = (
                f"give {lowest} the lowest cost_rank in group {group}"
                if group != "-"
                else f"set [roles.{step.role}] runtime"
            )
            where = f" in template {step.template}" if step.template else ""
            warnings.append(
                f"{step.role} (light{where}, read-only) runs on {used}, the highest measured prompt floor"
                f" ({floors[used]:,.0f} tokens per read-only attempt; {lowest}: {floors[lowest]:,.0f}): {how}"
                " (see `forge budget --by-member`)"
            )
    return warnings


def _cell(value: float | None, spec: str) -> str:
    return "-" if value is None else format(value, spec)


def print_by_member(rows: list[dict[str, Any]], warnings: list[str], as_json: bool) -> int:
    if as_json:
        print(json.dumps({"members": rows, "floor_warnings": warnings}, indent=2))
        return 0
    print(
        f"{'member':<22} {'group':<10} {'runtime':<9} {'attempts':>8} {'avg prompt':>11} {'read-only':>10}"
        f" {'cache read':>10} {'USD':>8} {'USD/att':>8} {'p50 s':>6}"
    )
    for row in rows:
        unpriced = f"  {row['unpriced']} unpriced" if row["unpriced"] else ""
        meter = (
            f"  meter vs reported: max ${row['meter_max_delta_usd']:.6f} over {row['meter_checked']}"
            if row["meter_checked"]
            else ""
        )
        print(
            f"{row['member']:<22} {row['group']:<10} {row['runtime']:<9} {row['attempts']:>8}"
            f" {_cell(row['avg_prompt_tokens'], ',.0f'):>11} {_cell(row['read_only_prompt_tokens'], ',.0f'):>10}"
            f" {_cell(row['cache_read_share'], '.0%'):>10} {row['usd']:>8.2f} {row['avg_usd']:>8.3f}"
            f" {_cell(row['p50_seconds'], '.0f'):>6}{unpriced}{meter}"
        )
    print("read-only: average prompt tokens per read-only attempt, the floor of a light review or sign step")
    for warning in warnings:
        print(f"warning: {warning}")
    return 0


def cmd_budget(args: argparse.Namespace) -> int:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    root = Path(getattr(args, "project_root", None) or Path.cwd())
    cfg = load_config(root)
    with open_store(root) as store:
        if args.add is not None:
            if not args.ticket:
                print("forge budget: --add needs a ticket")
                return 2
            ticket = raise_budget(store, args.ticket, args.add)
            limits = ticket_limits(cfg, ticket)
            print(f"{ticket.id}: budget raised by ${args.add:.2f} to ${limits.usd:.2f}; resume with forge retry")
            return 0
        if args.by_member:
            rows = store.attempts(args.ticket)
            return print_by_member(member_report(cfg, rows), floor_warnings(cfg, rows), args.json)
        data = report(cfg, store, args.ticket, utcnow())
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if not data["enforced"]:
        print("Budgets are not enforced: add a [budget] or [jev] table to .forge/config.toml.")
    run, day = data["run_usd"], data["daily_usd"]
    print(f"run: ${run['spent']:.2f} of ${run['limit']:.2f}   day: ${day['spent']:.2f} of ${day['limit']:.2f}")
    for row in data["tickets"]:
        unpriced = f", {row['unpriced_attempts']} unpriced" if row["unpriced_attempts"] else ""
        print(
            f"{row['ticket']:<7} {row['phase']:<12} ${row['usd']:.2f} of ${row['usd_limit']:.2f}  "
            f"{row['attempts']} of {row['attempts_limit']} attempts{unpriced}"
        )
    if data["signer_by_risk"]:
        print("signer cost by risk:")
        for row in data["signer_by_risk"]:
            print(f"  {row['risk']:<7} {row['weight']:<9} {row['attempts']} attempts  ${row['usd']:.2f}")
    for label, waste in (("wasted attempts", data["waste"]), ("this run", data["run_waste"])):
        if waste:
            print(
                f"{label}: {waste['wasted']} of {waste['attempts']} ({waste['share']:.1%}) made no progress;"
                f" {waste['refused_by_preflight']} refused by preflight before spawning"
            )
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("budget", help="budget meters per ticket, run and day; raise a ticket's budget")
    parser.add_argument("ticket", nargs="?", help="one ticket (default: all)")
    parser.add_argument("--add", type=float, help="owner: add this many USD to the ticket's limit")
    parser.add_argument(
        "--by-member",
        action="store_true",
        help="prompt tokens (all and read-only), USD and p50 seconds per group member or runtime",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.set_defaults(func=cmd_budget)

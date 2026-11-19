# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Agent groups (design section 5): member selection, failure classification, member health and signer diversity.

The deciders are pure functions of their inputs (group settings, health rows, cursor, implementer identity and the
clock); `agent.run_role` and the orchestrator call them and record every choice before it is used.

CLI: `forge groups list`, `forge groups health [--json]`, `forge groups reset <group>[/<member>]`.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent_factory.ext.settings import GroupSettings, Member

COOLING, BLOCKED = "cooling", "blocked"
TIER_RANK = {"light": 0, "standard": 1, "heavy": 2}

# Built-in failure signatures (5.4), matched case-insensitively on failed attempts only. Order of the classes is the
# order of precedence when several match: a login problem hides everything else, then money, then rate limits.
BUILTIN_SIGNATURES: dict[str, tuple[str, ...]] = {
    "auth": (r"\b401\b", r"\bunauthori[sz]ed\b", r"not logged in", r"invalid api key", r"run .{0,40}\blogin\b"),
    "credit": (r"insufficient balance", r"insufficient_quota", r"credit balance is too low", r"\bbilling\b"),
    "rate_limit": (r"\b429\b", r"rate[ _-]?limit", r"usage limit reached", r"provider_rate_limit"),
}
_RESET = re.compile(r"resets? in\s*(?:(\d+)\s*h(?:ours?)?)?\s*(?:(\d+)\s*m(?:in(?:utes?)?)?)?", re.I)
LOG_SCAN_LIMIT = 64_000


@dataclass(frozen=True)
class Failure:
    failure_class: str
    reset_after: timedelta | None = None


@dataclass(frozen=True)
class Identity:
    """Who actually ran an attempt: used for signer diversity (5.5)."""

    runtime: str
    model: str | None
    provider: str
    member: str | None = None


@dataclass(frozen=True)
class Selection:
    member: Member | None
    policy: str = ""
    wait_until: datetime | None = None
    reason: str = ""
    skipped: tuple[tuple[str, str], ...] = ()


# ---------------------------------------------------------------------------------------------------------------
# G2: failure classification


def classify_failure(
    exit_code: int | None,
    timed_out: bool,
    final_text: str,
    log_text: str,
    extra: Mapping[str, Sequence[str]] | None = None,
) -> Failure | None:
    """Infrastructure class of a failed attempt, or None. A successful attempt is never classified."""
    if not (exit_code not in (0, None) or timed_out or not (final_text or "").strip()):
        return None
    if exit_code == 127:
        return Failure("unavailable")
    text = f"{log_text[-LOG_SCAN_LIMIT:]}\n{final_text or ''}"
    for failure_class in ("auth", "credit", "rate_limit"):
        patterns = (*BUILTIN_SIGNATURES[failure_class], *((extra or {}).get(failure_class, ())))
        if any(re.search(pattern, text, re.I) for pattern in patterns):
            return Failure(failure_class, _reset_after(text) if failure_class == "rate_limit" else None)
    unavailable = (extra or {}).get("unavailable", ())
    if any(re.search(pattern, text, re.I) for pattern in unavailable):
        return Failure("unavailable")
    return None


def _reset_after(text: str) -> timedelta | None:
    for match in _RESET.finditer(text):
        hours, minutes = match.group(1), match.group(2)
        if hours or minutes:
            return timedelta(hours=int(hours or 0), minutes=int(minutes or 0))
    return None


def cooldown(failure: Failure, now: datetime, policy: Any) -> tuple[str, datetime | None]:
    """Member state and `until` after an infra failure (5.4 table)."""
    if failure.failure_class == "auth":
        return BLOCKED, None
    if failure.failure_class == "credit":
        return COOLING, now + timedelta(hours=policy.credit_hours)
    if failure.failure_class == "rate_limit" and failure.reset_after:
        return COOLING, now + failure.reset_after
    # rate limits without a parsed reset and missing binaries: the run preflight clears a binary found again
    return COOLING, now + timedelta(minutes=policy.rate_limit_minutes)


# ---------------------------------------------------------------------------------------------------------------
# G1 + G5: selection


def member_identity(cfg: Any, member: Member) -> Identity:
    from agent_factory import roles

    runtime = roles.runtime_identity(cfg, member.runtime)
    model = member.model or ((getattr(cfg, "runtimes", None) or {}).get(member.runtime) or {}).get("model")
    return Identity(runtime, model, member.provider or member.runtime, member.name)


def differs(candidate: Identity, implementer: Identity, diversity: str) -> bool:
    if diversity == "runtime":
        return candidate.runtime != implementer.runtime
    if diversity == "provider":
        return candidate.provider != implementer.provider
    return (candidate.runtime, candidate.model) != (implementer.runtime, implementer.model)


def _health_state(row: Mapping[str, Any] | None, now: datetime) -> tuple[str, datetime | None]:
    if not row:
        return "ok", None
    from agent_factory.state import from_iso

    until = from_iso(row["until"]) if row.get("until") else None
    if row.get("state") == BLOCKED:
        return BLOCKED, None
    if row.get("state") == COOLING and (until is None or until > now):
        return COOLING, until
    return "ok", None


def select_member(
    cfg: Any,
    group: GroupSettings,
    role: str,
    weight: str,
    health: Mapping[str, Mapping[str, Any]],
    now: datetime,
    *,
    cursor: str | None = None,
    sticky: str | None = None,
    implementer: Identity | None = None,
    exclude: Sequence[str] = (),
) -> Selection:
    """Pick the member for one attempt (5.3), or say why none can run: wait until a cooldown ends, or needs-owner."""
    skipped: list[tuple[str, str]] = []
    eligible: list[Member] = []
    for member in group.members:
        if implementer is not None and not differs(member_identity(cfg, member), implementer, group.diversity):
            skipped.append((member.name, f"same {group.diversity} as implementer"))
            continue
        eligible.append(member)
    if not eligible:
        who = implementer.member or implementer.runtime if implementer else "?"
        reason = f"{group.name}: no member differs from implementer {who} by {group.diversity}"
        return Selection(None, reason=reason, skipped=tuple(skipped))
    pool = eligible
    if weight == "heavy":
        top = max(TIER_RANK[m.tier] for m in eligible)
        pool = [m for m in eligible if TIER_RANK[m.tier] == top]
        skipped += [(m.name, "below the heavy tier") for m in eligible if m not in pool]
    candidates: list[Member] = []
    waits: list[datetime] = []
    for member in pool:
        state, until = _health_state(health.get(member.name), now)
        if member.name in exclude:
            skipped.append((member.name, "already failed in this step"))
            if until:
                waits.append(until)
        elif state == COOLING:
            skipped.append((member.name, f"cooling until {until.isoformat() if until else 'reset'}"))
            if until:
                waits.append(until)
        elif state == BLOCKED:
            skipped.append((member.name, "blocked until forge groups reset"))
        else:
            candidates.append(member)
    if not candidates:
        if waits:
            return Selection(None, wait_until=min(waits), skipped=tuple(skipped))
        tier = "every heavy-tier member" if weight == "heavy" else "every member"
        lower = "; lower tiers not used" if weight == "heavy" and len(pool) < len(eligible) else ""
        reason = f"{group.name}: {tier} is blocked (auth) or unusable{lower}"
        return Selection(None, reason=reason, skipped=tuple(skipped))
    policy = "cheapest" if weight == "light" else group.policy
    if role == "implementer" and group.sticky and sticky:
        chosen = next((m for m in candidates if m.name == sticky), None)
        if chosen is not None:
            return Selection(chosen, policy="sticky", skipped=tuple(skipped))
    if policy == "cheapest":
        ranked = sorted(enumerate(candidates), key=lambda pair: (_cost(pair[1]), pair[0]))
        chosen = ranked[0][1]
    elif policy == "round-robin" and cursor:
        names = [m.name for m in group.members]
        start = names.index(cursor) + 1 if cursor in names else 0
        order = names[start:] + names[:start]
        chosen = next(m for name in order for m in candidates if m.name == name)
    else:
        chosen = candidates[0]
    return Selection(chosen, policy=policy, skipped=tuple(skipped))


def _cost(member: Member) -> int:
    return member.cost_rank if member.cost_rank is not None else 1_000_000


def task_weight(cfg: Any, role: str, ticket: Any) -> str:
    """Task weight of a role (6.4 rule 7, without templates until J2): `[jev.weight]`, then the high-risk floor."""
    weights = getattr(getattr(cfg, "jev", None), "weight", None) or {}
    weight = weights.get(role) or (weights.get("reviewer-*") if role.startswith("reviewer-") else None) or "standard"
    surfaces = getattr(ticket, "surfaces", None) or []
    if getattr(ticket, "risk", None) == "high" or "security" in surfaces:
        if role in ("planner", "signer", "council"):
            return "heavy"
        if weight == "light" and role not in ("triager", "router", "skill-ranker"):
            return "standard"
    return weight


def role_group(cfg: Any, role: str) -> GroupSettings | None:
    name = ((getattr(cfg, "roles", None) or {}).get(role) or {}).get("group")
    return (getattr(cfg, "groups", None) or {}).get(name) if name else None


def executed_identity(cfg: Any, settings: Any, member: Member | None) -> dict[str, Any]:
    """Identity an attempt runs with, recorded on its `attempt-start` event (runtime adapter, model, provider)."""
    from agent_factory import roles

    runtime = roles.runtime_identity(cfg, settings.runtime)
    provider = (member.provider or member.runtime) if member is not None else runtime
    return {"runtime": runtime, "model": roles.effective_model(cfg, settings), "provider": provider}


def actual_implementer(cfg: Any, store: Any, ticket: Any) -> Identity | None:
    """Identity of the last successful implementer attempt (5.5) as it was executed, or None before any.

    The identity recorded on the attempt's `attempt-start` event wins, so editing a member after the attempt cannot
    change the independence check; attempts recorded without one fall back to the attempt row."""
    from agent_factory import roles

    attempts = [a for a in store.attempts(ticket.id) if a["role"] == "implementer" and a["outcome"] == "ok"]
    if not attempts:
        return None
    last = attempts[-1]
    started = next(
        (e["data"] for e in store.events(ticket.id, "attempt-start") if e["data"].get("attempt") == last["id"]), {}
    )
    recorded = started.get("identity")
    if recorded:
        return Identity(recorded["runtime"], recorded.get("model"), recorded["provider"], last.get("member"))
    runtime_cfg = (getattr(cfg, "runtimes", None) or {}).get(last["runtime"]) or {}
    runtime = roles.runtime_identity(cfg, last["runtime"])
    return Identity(runtime, last.get("model") or runtime_cfg.get("model"), runtime, last.get("member"))


def wake_waiting(store: Any, group_name: str) -> list[str]:
    """Tickets waiting on this group's cooldowns run again now (after `forge groups reset` or a preflight that
    found a runtime again). Landing waits are left alone."""
    woken = []
    for ticket in store.list():
        if ticket.phase in ("land", "landed", "declined", "needs-input", "needs-owner") or not ticket.next_check_at:
            continue
        # every group the ticket waited on since it entered this phase (a review panel can wait on several)
        events = store.events(ticket.id)
        since = max((i for i, e in enumerate(events) if e["kind"] == "move"), default=-1)
        waited = {e["data"].get("group") for e in events[since + 1 :] if e["kind"] == "group.wait"}
        if group_name in waited:
            store.update(ticket.id, next_check_at=None)
            woken.append(ticket.id)
    return woken


def configured_implementer(cfg: Any) -> Identity:
    """Identity of `[roles.implementer]`, used before any implementer attempt exists."""
    from agent_factory import roles

    settings = roles.role_settings(cfg, "implementer")
    runtime = roles.runtime_identity(cfg, settings.runtime)
    return Identity(runtime, roles.effective_model(cfg, settings), runtime)


def clear_unavailable(cfg: Any, store: Any) -> list[str]:
    """Run preflight: members cooled down for a missing binary are healthy again once the binary is found."""
    from agent_factory.runtimes import get_runtime

    health = store.member_health()
    cleared = []
    for group in (getattr(cfg, "groups", None) or {}).values():
        for member in group.members:
            row = health.get(member.name) or {}
            if row.get("failure_class") == "unavailable" and get_runtime(cfg, member.runtime).available()[0]:
                store.reset_member_health(member.name, group.name, reason="preflight found the runtime")
                wake_waiting(store, group.name)
                cleared.append(member.name)
    return cleared


# ---------------------------------------------------------------------------------------------------------------
# G6: CLI


def _open(args: argparse.Namespace) -> tuple[Any, Any]:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    root = Path(getattr(args, "project_root", None) or Path.cwd())
    return load_config(root), open_store(root)


def health_report(cfg: Any, store: Any, now: datetime) -> list[dict[str, Any]]:
    rows = store.member_health()
    out = []
    for group in (getattr(cfg, "groups", None) or {}).values():
        for member in group.members:
            state, until = _health_state(rows.get(member.name), now)
            row = rows.get(member.name) or {}
            out.append(
                {
                    "group": group.name,
                    "member": member.name,
                    "runtime": member.runtime,
                    "model": member.model,
                    "profile": member.profile,
                    "provider": member.provider,
                    "tier": member.tier,
                    "cost_rank": member.cost_rank,
                    "state": state,
                    "failure_class": row.get("failure_class") if state != "ok" else None,
                    "until": until.isoformat() if until else None,
                }
            )
    return out


def cmd_groups(args: argparse.Namespace) -> int:
    from agent_factory.state import utcnow

    cfg, store = _open(args)
    with store:
        if args.groups_command == "list":
            roles_by_group: dict[str, list[str]] = {}
            for role, entry in sorted(cfg.roles.items()):
                if entry.get("group"):
                    roles_by_group.setdefault(entry["group"], []).append(role)
            if not cfg.groups:
                print("No groups configured ([groups.<name>] in .forge/config.toml).")
            for group in cfg.groups.values():
                used = ", ".join(roles_by_group.get(group.name, [])) or "no role"
                print(f"{group.name}  policy={group.policy} diversity={group.diversity} roles: {used}")
                for member in group.members:
                    rank = "-" if member.cost_rank is None else member.cost_rank
                    model = member.model or member.profile or "(runtime default)"
                    print(
                        f"  - {member.name}: {member.runtime} {model} provider={member.provider} "
                        f"tier={member.tier} cost_rank={rank}"
                    )
            return 0
        if args.groups_command == "health":
            report = health_report(cfg, store, utcnow())
            if args.json:
                print(json.dumps(report, indent=2))
                return 0
            for row in report:
                detail = f" ({row['failure_class']}, until {row['until'] or 'reset'})" if row["state"] != "ok" else ""
                print(f"{row['group']}/{row['member']}: {row['state']}{detail}")
            return 0
        group_name, _, member_name = args.target.partition("/")
        group = cfg.groups.get(group_name)
        if group is None:
            print(f"forge groups reset: unknown group {group_name!r}")
            return 2
        names = [m.name for m in group.members]
        if member_name and member_name not in names:
            print(f"forge groups reset: {group_name} has no member {member_name!r}")
            return 2
        for name in [member_name] if member_name else names:
            store.reset_member_health(name, group_name)
            print(f"reset {group_name}/{name}")
        for ticket_id in wake_waiting(store, group_name):
            print(f"{ticket_id} no longer waits for {group_name}")
        return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("groups", help="agent groups: members, health and cooldown resets")
    sub = parser.add_subparsers(dest="groups_command", required=True)
    sub.add_parser("list", help="resolved groups and the roles that use them")
    health = sub.add_parser("health", help="member health: ok, cooling or blocked")
    health.add_argument("--json", action="store_true")
    reset = sub.add_parser("reset", help="clear a cooldown or auth block (owner command, logged)")
    reset.add_argument("target", help="<group> or <group>/<member>")
    parser.set_defaults(func=cmd_groups)

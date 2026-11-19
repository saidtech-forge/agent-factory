# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Council runner (design sections 7.4-7.9): convenes a council at `signoff`, records the roster decision, seats,
ballots and tally before each is used, and answers `forge council`.

A sitting is one council on one ticket at one cycle and head. Its roster is recorded (`council.roster`, the J9
`council-roster` decision and `council-<cycle>-roster.md`) before any seat runs, and its seats (`council.convened`)
before any ballot; every ballot is a `council_seats` row. A crash between ballots resumes the same sitting: seats
with a recorded ballot are not asked again and the roster is never recomputed. A decided sitting is final for its
head: only the owner's `forge council <ticket>` convenes another one (the next sitting of the cycle, `s<k>-` ids).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from agent_factory import roles
from agent_factory.ext import budget, council, engine, groups, jev
from agent_factory.ext.council import Ballot, Ident, Library, RosterFacts, RosterPick, Rule, Saved, Seat
from agent_factory.ext.settings import GroupSettings, Member

ROSTER_DECISION = "council-roster"
NOT_CONVENED = "not-convened"
DECIDED = "decided"


@dataclass(frozen=True)
class Sitting:
    cycle: int
    number: int  # 1 for the first council of the cycle, 2.. for owner-requested ones

    @property
    def prefix(self) -> str:
        return "" if self.number == 1 else f"s{self.number}-"

    @property
    def tag(self) -> str:
        """`<cycle>` or `<cycle>-s<k>`: the part of every artifact name that identifies the sitting."""
        return f"{self.cycle}" if self.number == 1 else f"{self.cycle}-s{self.number}"

    def matches(self, data: Mapping[str, Any]) -> bool:
        return data.get("cycle") == self.cycle and data.get("sitting", 1) == self.number


@dataclass(frozen=True)
class Result:
    """What a council step ended with. `status`: decided | not-convened | unaffordable | wait | hold | violation."""

    status: str
    outcome: str | None = None
    reason: str = ""
    until: str | None = None
    tally_line: str = ""
    dissent: str = ""
    fresh: bool = True  # False when a recorded result of an earlier step is applied again


@dataclass(frozen=True)
class Request:
    """How the council was asked to sit: `trigger` (template, risk, path rule, appeal, split-at-limit, owner, ...),
    whether the SPEC section 5 floor applies, and whether `on_unaffordable = "signer"` may replace it."""

    trigger: str
    mode: str
    spec_floor: bool
    signer_fallback: bool = False
    appeal: bool = False  # the council answers an escalating signer: notes carry the signer's reason too

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Request:
        return cls(**{key: data[key] for key in ("trigger", "mode", "spec_floor", "signer_fallback", "appeal")})


# ---------------------------------------------------------------------------------------------------------------
# Records


def gates_opened(store: Any, ticket_id: str) -> int:
    """Event id of the ticket's last move into `review`. Review runs once per cycle; a second move in the same cycle
    is `forge reroute` reopening the gates (`jev._reopen_gates`), and sittings before it do not count any more."""
    moves = [e["id"] for e in store.events(ticket_id, "move") if e["data"].get("to") == "review"]
    return moves[-1] if moves else 0


def sitting_events(store: Any, ticket_id: str, cycle: int, *, current: bool = True) -> list[dict[str, Any]]:
    """Roster and result events of this cycle's sittings, oldest first; `current` keeps only those recorded since the
    gates last opened (a reroute that changed the gates voids every earlier sitting of the cycle)."""
    since = gates_opened(store, ticket_id) if current else 0
    events = [*store.events(ticket_id, "council.roster"), *store.events(ticket_id, "council.result")]
    return sorted((e for e in events if e["data"].get("cycle") == cycle and e["id"] > since), key=lambda e: e["id"])


def sittings(store: Any, ticket_id: str, cycle: int, *, current: bool = True) -> list[int]:
    """Sitting numbers of this cycle that recorded a roster or a result, oldest first."""
    return sorted({e["data"].get("sitting", 1) for e in sitting_events(store, ticket_id, cycle, current=current)})


def sitting_request(store: Any, ticket_id: str, cycle: int) -> Request | None:
    """The request this cycle's latest current sitting was convened for: the orchestrator resumes it (or applies its
    recorded result again) instead of starting the signoff flow over."""
    found = [e for e in sitting_events(store, ticket_id, cycle) if e["data"].get("request")]
    return Request.from_dict(found[-1]["data"]["request"]) if found else None


def result_event(store: Any, ticket_id: str, sitting: Sitting) -> dict[str, Any] | None:
    found = [e for e in store.events(ticket_id, "council.result") if sitting.matches(e["data"])]
    return found[-1] if found else None


def pending_request(store: Any, ticket_id: str) -> dict[str, Any] | None:
    """The latest `council.requested` (owner or split-at-limit) that no council result answered yet."""
    requests = store.events(ticket_id, "council.requested")
    if not requests:
        return None
    last = requests[-1]
    answered = [e for e in store.events(ticket_id, "council.result") if e["id"] > last["id"]]
    return None if answered else last


def current_sitting(store: Any, ticket: Any, cycle: int, fresh: bool) -> Sitting:
    """The sitting to (re)enter: the latest one of the cycle when it has no result yet, else a new one when the owner
    asked for it (`fresh`), else the latest (its recorded result applies again)."""
    numbers = sittings(store, ticket.id, cycle)
    if not numbers:
        # none since the gates opened: a new sitting, numbered after any voided one so its seat ids are new
        voided = sittings(store, ticket.id, cycle, current=False)
        return Sitting(cycle, (voided[-1] + 1) if voided else 1)
    latest = Sitting(cycle, numbers[-1])
    if result_event(store, ticket.id, latest) is None or not fresh:
        return latest
    return Sitting(cycle, latest.number + 1)


def settings_snapshot(cfg: Any, store: Any, ticket: Any, *, record: bool = True) -> dict[str, Any]:
    """The council settings the ticket decides with: its route's `council` key, else the first recorded
    `council.snapshot` of the ticket (tickets routed without JEV), else a new snapshot (recorded when `record`)."""
    route = getattr(ticket, "route", None) or {}
    if route.get("council"):
        return route["council"]
    recorded = store.events(ticket.id, "council.snapshot")
    if recorded:
        return recorded[0]["data"]
    snap = council.snapshot_or_error(cfg)
    if record:
        store.event(ticket.id, "council.snapshot", snap)
    return snap


def saved_roster(store: Any, ticket_id: str, before: Sitting | None = None) -> Saved | None:
    """The roster saved by the latest earlier sitting of the ticket (7.3.2): later councils merge with it."""
    events = [e for e in store.events(ticket_id, "council.roster") if not (before and before.matches(e["data"]))]
    for event in reversed(events):
        saved = Saved.from_dict(event["data"].get("saved"))
        if saved is not None:
            return saved
    return None


def facts_of(cfg: Any, store: Any, ticket: Any, paths: Sequence[str]) -> RosterFacts:
    """Roster inputs (7.3.2): the triager's risk and surfaces as the ticket holds them now (risk bumps included),
    the trusted type, the requester labels (only `trust_labels` rosters read them), the changed paths and the
    route's template."""
    route = getattr(ticket, "route", None) or {}
    facts = route.get("facts") or {}
    return RosterFacts(
        risk=ticket.risk or "medium",
        surfaces=tuple(sorted(ticket.surfaces or ())),
        type=facts.get("trusted_type") or "feature",
        labels=tuple(jev.source_labels(store, ticket.id)),
        paths=tuple(sorted(paths)),
        route=route.get("template"),
    )


# ---------------------------------------------------------------------------------------------------------------
# Members and identities


def implicit_member(cfg: Any) -> Member:
    """Without any council group the seats run on `[roles.council]` (runtime, model, profile)."""
    settings = roles.role_settings(cfg, "council")
    return Member("roles.council", settings.runtime, "", settings.model, settings.profile, settings.runtime)


def council_group(cfg: Any, ticket: Any) -> list[Member]:
    """`[council] group`, else the route's (or `[roles.council]`'s) group, else the implicit `[roles.council]`."""
    name = cfg.council.group
    if name:
        return list(cfg.groups[name].members)
    found = jev.route_group(cfg, ticket, "council")
    return list(found.members) if found is not None else [implicit_member(cfg)]


def all_members(cfg: Any) -> dict[str, Member]:
    return {member.name: member for group in (cfg.groups or {}).values() for member in group.members}


def reported_model(rows: Sequence[Mapping[str, Any]], member: str | None) -> str | None:
    """The model a member's most recent attempt reported in its usage (Hermes `--usage-file`), if any."""
    for row in reversed(rows):
        if member is not None and row.get("member") == member and (row.get("usage") or {}).get("model"):
            return str(row["usage"]["model"])
    return None


def member_ident(cfg: Any, member: Member, rows: Sequence[Mapping[str, Any]]) -> Ident:
    identity = groups.member_identity(cfg, member)
    model = identity.model or reported_model(rows, member.name) or ""
    return Ident(identity.runtime, model, member.profile or "", identity.provider)


def implementer_ident(cfg: Any, store: Any, ticket: Any) -> Ident:
    """The actual implementer (5.5) with its profile; its model is the recorded one, else the reported one."""
    actual = groups.actual_implementer(cfg, store, ticket) or groups.configured_implementer(cfg)
    rows = store.attempts()
    profile = roles.role_settings(cfg, "implementer").profile
    if actual.member:
        found = all_members(cfg).get(actual.member)
        profile = found.profile if found is not None else profile
    built = [a for a in store.attempts(ticket.id) if a["role"] == "implementer" and a["outcome"] == "ok"]
    # the model the last successful implementer attempt reported (ungrouped runtimes report it only in usage)
    used = ((built[-1].get("usage") or {}).get("model") if built else None) or None
    model = actual.model or used or reported_model(rows, actual.member) or ""
    return Ident(actual.runtime, model, profile or "", actual.provider)


# ---------------------------------------------------------------------------------------------------------------
# Roster (P4.2) and its decision record (J9)


def roster_prompt(library: Library, pick: RosterPick, facts: RosterFacts) -> str:
    lines = [
        "## Decision: council-roster",
        f"Pick exactly {pick.open_places} optional personas for this council. Candidates (name: mandate):",
        *[f"- `{name}`: {library.personas[name].mandate}" for name in pick.fill_candidates],
        "",
        f"Already seated (required): {', '.join(pick.required)}",
        f"Facts: risk={facts.risk} surfaces={','.join(facts.surfaces) or 'none'} type={facts.type}",
        f"Answer `VERDICT: ROSTER picks=<{pick.open_places} names, comma separated>` or `VERDICT: ABSTAIN`.",
    ]
    return "\n".join(lines)


def router_picks(cfg: Any, store: Any, ticket: Any, cycle: int, library: Library, pick: RosterPick, facts) -> Any:
    """`pick = "agent"` (owner opt-in): one read-only router call among the optional candidates. Returns
    (picks or None, decided_by, reason)."""
    from agent_factory import agent

    outcome, verdict = agent.run_role(
        cfg,
        store,
        ticket,
        "router",
        cycle,
        weight=cfg.jev.engine.fallback_weight,
        skills=(),
        extra_prompt=roster_prompt(library, pick, facts),
        verdict_context={"personas": list(pick.fill_candidates), "picks": pick.open_places},
        max_attempts=1,
    )
    if outcome == "violation":
        raise jev.RoleFailed("router", outcome, verdict)
    if outcome == "ok" and verdict == "ROSTER":
        path = Path(store.artifact_dir(ticket.id)) / roles.artifact_name("router", cycle)
        _, fields = roles.parse_verdict(path.read_text(encoding="utf-8"))
        return fields["picks"].split(","), "fallback", "router pick"
    return None, "default", f"router gave no usable answer ({outcome}: {verdict}); rules order"


def roster_artifact(sitting: Sitting, pick: RosterPick, facts: RosterFacts, decided_by: str, reason: str) -> str:
    decisive = ",".join(pick.decisive) or "none"
    lines = [
        f"VERDICT: ROSTER rosters={','.join(pick.rosters)} seats={len(pick.deciding)} decisive={decisive}"
        f" source={pick.source}",
        "",
        f"Written by the tool (not an agent). Sitting {sitting.tag}; decided by {decided_by}"
        + (f" ({reason})" if reason else "")
        + ".",
        f"Facts: {json.dumps(facts.to_dict(), sort_keys=True)}",
        "Rosters matched: "
        + (", ".join(f"{name} ({', '.join(keys)})" for name, keys in pick.fired.items()) or "none (default roster)"),
        f"Required: {', '.join(pick.required)}",
        f"Optional candidates: {', '.join(pick.candidates) or 'none'}; picked: {', '.join(pick.picked) or 'none'}",
        f"Label seats: {', '.join(pick.label_seats) or 'none'}"
        + (f" (from {', '.join(pick.label_rosters)})" if pick.label_rosters else ""),
    ]
    lines += [f"Skipped: {persona} ({why})" for persona, why in pick.skipped]
    if pick.error:
        lines.append(f"Not convened: {pick.error}")
    return "\n".join(lines)


def decide_roster(
    cfg: Any,
    store: Any,
    ticket: Any,
    sitting: Sitting,
    snap: Mapping[str, Any],
    library: Library,
    facts: RosterFacts,
    limit_ok: Callable[[], bool],
    request: Request,
) -> RosterPick:
    """7.3.2, recorded before any seat runs: `council.roster`, the `council-roster` decision and the artifact."""
    from agent_factory.agent import write_artifact

    saved = saved_roster(store, ticket.id, before=sitting)
    pick = council.select_roster(snap, library, facts, saved=saved)
    decided_by, reason = "rule", ""
    if snap["pick"] == "agent" and pick.error is None and len(pick.fill_candidates) > pick.open_places > 0:
        if limit_ok():
            picks, decided_by, reason = router_picks(cfg, store, ticket, sitting.cycle, library, pick, facts)
            pick = council.select_roster(snap, library, facts, saved=saved, picks=picks)
        else:
            decided_by, reason = "default", "router pick skipped: the council cost limit leaves no room for it"
    inputs = {
        "facts": facts.to_dict(),
        "saved": saved.to_dict() if saved else None,
        "snapshot_sha256": snap.get("sha256"),
        "picked": list(pick.picked),
        "sitting": sitting.number,
    }
    outcome = engine.Outcome(pick.deciding, f"council-roster.{pick.source}", decided_by, reason)
    engine.record(store, ticket, ROSTER_DECISION, outcome, inputs, rules_sha=None, cycle=sitting.cycle)
    store.event(
        ticket.id,
        "council.roster",
        {
            "cycle": sitting.cycle,
            "sitting": sitting.number,
            "head": ticket.head_sha,
            "rosters": list(pick.rosters),
            "required": list(pick.required),
            "optional": list(pick.candidates),
            "picked": list(pick.picked),
            "label_seats": list(pick.label_seats),
            "decisive": list(pick.decisive),
            "source": pick.source,
            "pick": pick.to_dict(),
            "facts": facts.to_dict(),
            "saved": pick.saved().to_dict() if pick.error is None else (saved.to_dict() if saved else None),
            "decided_by": decided_by,
            "request": request.to_dict(),
        },
    )
    write_artifact(
        store, ticket.id, f"council-{sitting.tag}-roster.md", roster_artifact(sitting, pick, facts, decided_by, reason)
    )
    return pick


def recorded_pick(store: Any, ticket_id: str, sitting: Sitting) -> RosterPick | None:
    for event in reversed(store.events(ticket_id, "council.roster")):
        if sitting.matches(event["data"]):
            raw = event["data"]["pick"]
            return RosterPick(
                source=raw["source"],
                rosters=tuple(raw["rosters"]),
                fired={name: tuple(keys) for name, keys in raw["fired"].items()},
                required=tuple(raw["required"]),
                decisive=tuple(raw["decisive"]),
                candidates=tuple(raw["candidates"]),
                picked=tuple(raw["picked"]),
                label_rosters=tuple(raw["label_rosters"]),
                label_seats=tuple(raw["label_seats"]),
                skipped=tuple(tuple(pair) for pair in raw["skipped"]),
                error=raw["error"],
                kept=tuple(raw.get("kept") or ()),
            )
    return None


# ---------------------------------------------------------------------------------------------------------------
# Cost (P4.7)


def cost_limit(cfg: Any, store: Any, ticket: Any) -> float:
    """The smallest of `[council] max_usd` and, when budgets are enforced, the ticket's, the run's and the day's
    remaining USD (6.7)."""
    from agent_factory.state import utcnow

    limits = [cfg.council.max_usd]
    if budget.enforced(cfg):
        caps = cfg.budget
        meter = budget.ticket_meter(store, ticket.id)
        limits.append(budget.ticket_limits(cfg, store.get(ticket.id)).usd - meter.usd)
        if budget.run_started_at(store) is not None:
            limits.append(caps.run_usd - budget.run_spent(store))
        limits.append(caps.daily_usd - budget.spent_since(store, utcnow() - timedelta(hours=24)))
    return round(max(0.0, min(limits)), 6)


def cost_of(cfg: Any, store: Any) -> Callable[[Member], float]:
    rows = store.attempts()
    reserve = cfg.budget.reserve_per_attempt_usd
    return lambda member: council.member_estimate(rows, member.name, reserve)


# ---------------------------------------------------------------------------------------------------------------
# Seats (P4.3)


def seat_payload(seat: Seat, library: Library) -> dict[str, Any]:
    persona = library.personas[seat.persona]
    return {**seat.to_dict(), "title": persona.title, "runtime": seat.member.runtime, "model": seat.member.model,
            "profile": seat.member.profile, "provider": seat.member.provider}  # fmt: skip


def recorded_seats(store: Any, ticket_id: str, sitting: Sitting, cfg: Any) -> list[Seat] | None:
    found = [e for e in store.events(ticket_id, "council.convened") if sitting.matches(e["data"])]
    if not found:
        return None
    members = all_members(cfg)
    out = []
    for raw in found[-1]["data"]["seats"]:
        pool = tuple(members[name] for name in raw["pool"] if name in members)
        member = members.get(raw["member"]) or Member(
            raw["member"], raw["runtime"], "", raw.get("model"), raw.get("profile"), raw.get("provider") or ""
        )
        out.append(Seat(raw["seat"], raw["persona"], raw["kind"], raw["decisive"], member, pool or (member,)))
    return out


def seat_up(cfg: Any, store: Any, ticket: Any, pick: RosterPick, high_risk: bool) -> council.Seating:
    from agent_factory.state import utcnow

    rows = store.attempts()
    group = council_group(cfg, ticket)
    members = {**all_members(cfg), **{m.name: m for m in group}}
    return council.assign_seats(
        cfg.council,
        pick,
        members=members,
        group=group,
        identity=lambda member: member_ident(cfg, member, rows),
        implementer=implementer_ident(cfg, store, ticket),
        high_risk=high_risk,
        weight=jev.task_weight(cfg, "council", ticket),
        health=store.member_health(),
        now=utcnow(),
    )


# ---------------------------------------------------------------------------------------------------------------
# Ballots (P4.6)


def seat_name(sitting: Sitting, seat: Seat, round_no: int) -> str:
    """The `seat` given to `run_role`: it names the ballot artifact, `council-<cycle>-[s<k>-][r2-]<seat>.md`."""
    return f"{sitting.prefix}{'r2-' if round_no == 2 else ''}{seat.seat}"


def persona_section(persona: council.Persona, seat: Seat) -> str:
    lines = [
        f"## Persona: {persona.name} ({persona.title})",
        f"- Seat: {seat.seat}" + (" (advisory: recorded, never counted)" if seat.advisory else ""),
        f"- Mandate: {persona.mandate}",
        f"- Veto scope: {', '.join(persona.veto_scope)}" + (" (decisive seat)" if seat.decisive else ""),
        "- Checks:",
        *[f"  - {check}" for check in persona.checks],
        f"- Evidence you need: {'; '.join(persona.evidence)}",
        "",
        persona.body.strip(),
    ]
    return "\n".join(lines)


def run_seat(
    cfg: Any,
    store: Any,
    ticket: Any,
    sitting: Sitting,
    seat: Seat,
    persona: council.Persona,
    library: Library,
    round_no: int,
    extra: str,
    data_sections: Sequence[tuple[str, str]],
) -> tuple[str, str, dict[str, Any] | None]:
    """One seat's attempt(s): its persona prompt and pinned skills, fallback within its tier-eligible pool on infra
    failures. Returns (outcome, detail, the attempt event of the seat's last attempt)."""
    from agent_factory import agent

    seat_cfg = cfg
    if persona.skills:
        pins = {**cfg.skills.pin, "council": (*cfg.skills.pin.get("council", ()), *persona.skills)}
        seat_cfg = dataclasses.replace(cfg, skills=dataclasses.replace(cfg.skills, pin=pins))
    name = seat_name(sitting, seat, round_no)
    pool = GroupSettings(f"council/{seat.persona}", seat.pool, policy="priority", max_fallbacks=len(seat.pool))
    outcome, detail = agent.run_role(
        seat_cfg,
        store,
        ticket,
        "council",
        sitting.cycle,
        seat=name,
        group=pool,
        weight="standard",  # the pool is already the seat's tier-eligible, healthy members in order
        persona=persona_section(persona, seat),
        skill_query=f"{persona.name} {persona.mandate}",
        verdict_context={"scopes": list(library.scopes)},
        data_sections=data_sections,
        extra_prompt=extra or None,
    )
    attempts = [
        e for e in store.events(ticket.id) if e["kind"].startswith("attempt.") and e["data"].get("seat") == name
    ]
    return outcome, detail, attempts[-1]["data"] if attempts else None


def ballot_row(
    cfg: Any,
    store: Any,
    ticket: Any,
    sitting: Sitting,
    seat: Seat,
    persona: council.Persona,
    round_no: int,
    outcome: str,
    attempt: Mapping[str, Any] | None,
    implementer: Ident,
) -> dict[str, Any]:
    """The `council_seats` row of one finished seat (absent unless the attempt produced a valid ballot)."""
    verdict, scope = council.ABSENT, ()
    if outcome == "ok":
        path = Path(store.artifact_dir(ticket.id)) / roles.artifact_name(
            "council", sitting.cycle, seat=seat_name(sitting, seat, round_no)
        )
        word, fields = roles.parse_verdict(path.read_text(encoding="utf-8"))
        verdict, scope = word, tuple(fields.get("scope", "").split(",")) if fields.get("scope") else ()
    attempt_id = attempt.get("attempt_id") if attempt else None
    started = next(
        (e["data"] for e in store.events(ticket.id, "attempt-start") if e["data"].get("attempt") == attempt_id), {}
    )
    identity = started.get("identity") or {}
    member_name = (attempt or {}).get("member") or seat.member.name
    member = all_members(cfg).get(member_name) or seat.member
    runtime = identity.get("runtime") or roles.runtime_identity(cfg, member.runtime)
    row = next((a for a in store.attempts(ticket.id) if a["id"] == attempt_id), None) if attempt_id else None
    # the model the seat actually ran: recorded at start, else reported in its usage, else configured (SPEC 5)
    model = identity.get("model") or ((row or {}).get("usage") or {}).get("model") or member.model
    independent = (runtime, model or "") != (implementer.runtime, implementer.model)
    ballot = Ballot(seat.seat, seat.persona, verdict, scope, persona.veto_scope)
    return {
        "cycle": sitting.cycle,
        "round": round_no,
        "seat": f"{sitting.prefix}{seat.seat}",
        "persona": seat.persona,
        "mandate": persona.mandate,
        "persona_source": persona.source,
        "persona_sha256": persona.sha256,
        "veto_scope": ",".join(persona.veto_scope),
        "required": seat.required,
        "decisive": seat.decisive,
        "advisory": seat.advisory,
        "independent": independent,
        "member": member_name,
        "runtime": runtime,
        "model": model,
        "profile": member.profile,
        "attempt_id": attempt_id,
        "verdict": verdict,
        "scope": ",".join(scope),
        "veto": council.veto_of(ballot, cfg.council.scoped_veto) if verdict != council.ABSENT else "none",
        "outcome": outcome,
        "head_sha": ticket.head_sha,
    }


# ---------------------------------------------------------------------------------------------------------------
# Convening a sitting (P4.5-P4.7)


def split_seat(seat_id: str) -> tuple[int, str]:
    """(`sitting`, seat) of a `council_seats.seat` value: `qa-lead` -> (1, `qa-lead`), `s2-qa-lead` -> (2, ...)."""
    head, _, rest = seat_id.partition("-")
    if head[:1] == "s" and head[1:].isdigit() and rest:
        return int(head[1:]), rest
    return 1, seat_id


def rows_of(store: Any, ticket_id: str, sitting: Sitting, round_no: int) -> dict[str, dict[str, Any]]:
    """Ballot rows of a sitting's round, keyed by seat id (without the sitting prefix)."""
    out = {}
    for row in store.council_seats(ticket_id):
        number, seat = split_seat(row["seat"])
        if row["cycle"] == sitting.cycle and number == sitting.number and row["round"] == round_no:
            out[seat] = row
    return out


def _first_line(text: str, prefix: str) -> str:
    for line in text.splitlines():
        if line.strip().startswith(prefix):
            return line.strip()
    return ""


def ballot_note(store: Any, ticket: Any, sitting: Sitting, row: Mapping[str, Any], round_no: int) -> str:
    """The first finding or reason line of a recorded ballot (for the tally and the dissent list)."""
    _, seat = split_seat(row["seat"])
    name = f"{sitting.prefix}{'r2-' if round_no == 2 else ''}{seat}"
    path = Path(store.artifact_dir(ticket.id)) / roles.artifact_name("council", sitting.cycle, seat=name)
    if not path.is_file() or row["verdict"] == council.ABSENT:
        return ""
    text = path.read_text(encoding="utf-8")
    return _first_line(text, "Reason:") or _first_line(text, "- ") or ""


def tally_artifact(
    sitting: Sitting,
    request: Request,
    pick_rosters: Sequence[str],
    seats: Sequence[Seat],
    rows: Mapping[str, Mapping[str, Any]],
    notes: Mapping[str, str],
    result: council.Tally,
) -> str:
    lines = [
        council.verdict_line(result, pick_rosters),
        "",
        f"Written by the tool (not an agent). Sitting {sitting.tag}; trigger {request.trigger}; mode {request.mode};"
        f" SPEC §5 floor {'applies' if request.spec_floor else 'not needed'}.",
        f"Outcome: {result.outcome} ({result.reason})",
        "",
        "## Seats",
    ]
    for seat in seats:
        row = rows.get(seat.seat) or {}
        marks = [
            m for m, on in (("required", seat.required), ("decisive", seat.decisive), ("advisory", seat.advisory)) if on
        ]
        member = f"{row.get('member')} ({row.get('runtime')}/{row.get('model') or '-'}/{row.get('profile') or '-'})"
        scope = f" scope={row['scope']}" if row.get("scope") else ""
        veto = f" [{row['veto']}]" if row.get("veto") not in (None, "none") else ""
        lines.append(
            f"- {seat.seat}: {row.get('verdict', council.ABSENT)}{scope}{veto} by {member}"
            f"{' (' + ', '.join(marks) + ')' if marks else ''}"
        )
    lines += ["", "## Dissent"]
    lines += [
        dissent_line(seat, rows.get(seat.seat) or {}, notes.get(seat.seat, ""))
        for seat in seats
        if seat.seat in result.dissent
    ]
    if not result.dissent:
        lines.append("none")
    advisory = [seat for seat in seats if seat.advisory]
    if advisory:
        lines += ["", "## Advisory ballots (recorded, never counted)"]
        lines += [dissent_line(seat, rows.get(seat.seat) or {}, notes.get(seat.seat, "")) for seat in advisory]
    return "\n".join(lines)


def dissent_line(seat: Seat, row: Mapping[str, Any], note: str) -> str:
    veto = {"in-scope": "in-scope veto", "out-of-scope": "out-of-scope"}.get(str(row.get("veto")), "")
    identity = f"{row.get('member')}, {row.get('runtime')}/{row.get('model') or '-'}/{row.get('profile') or '-'}"
    scope = f" scope={row['scope']}" if row.get("scope") else ""
    return (
        f"- {seat.persona} ({identity}): {row.get('verdict', council.ABSENT)}{scope}"
        + (f" [{veto}]" if veto else "")
        + (f": {note}" if note else "")
    )


def finish(store: Any, ticket: Any, sitting: Sitting, request: Request, status: str, **data: Any) -> Result:
    """Record the final result of a sitting (`council.result`): it is never re-run for this head."""
    store.event(
        ticket.id,
        "council.result",
        {
            "cycle": sitting.cycle,
            "sitting": sitting.number,
            "head": ticket.head_sha,
            "status": status,
            "trigger": request.trigger,
            "mode": request.mode,
            "request": request.to_dict(),
            **data,
        },
    )
    return Result(
        status,
        data.get("outcome"),
        data.get("reason", ""),
        tally_line=data.get("tally_line", ""),
        dissent=data.get("dissent_text", ""),
    )


def from_event(event: Mapping[str, Any]) -> Result:
    data = event["data"]
    return Result(
        data["status"], data.get("outcome"), data.get("reason", ""), tally_line=data.get("tally_line", ""),
        dissent=data.get("dissent_text", ""), fresh=False,
    )  # fmt: skip


def not_convened(
    store: Any, ticket: Any, sitting: Sitting, request: Request, reason: str, status: str = NOT_CONVENED
) -> Result:
    store.event(ticket.id, "council.skipped", {"cycle": sitting.cycle, "sitting": sitting.number, "reason": reason})
    return finish(store, ticket, sitting, request, status, reason=reason)


def convene(cfg: Any, store_factory: Callable[[], Any], ticket: Any, request: Request, paths: Sequence[str]) -> Result:
    """Run (or resume, or re-read) the council sitting of the ticket's current cycle."""
    store = store_factory()
    ticket = store.get(ticket.id)
    cycle = max(1, int(ticket.cycle or 0))
    # only an unanswered owner request opens a new sitting; an answered one resumes and replays its result
    fresh = request.trigger == "owner" and pending_request(store, ticket.id) is not None
    sitting = current_sitting(store, ticket, cycle, fresh=fresh)
    done = result_event(store, ticket.id, sitting)
    if done is not None:  # a decided sitting is final for its head: its recorded result applies again
        return from_event(done)
    snap = settings_snapshot(cfg, store, ticket)
    if snap.get("error"):
        return not_convened(store, ticket, sitting, request, snap["error"])
    try:
        library = council.snapshot_library(cfg, snap)
    except council.CouncilError as exc:
        return not_convened(store, ticket, sitting, request, str(exc))
    rules = cfg.council
    high_risk = (ticket.risk or "") == "high"
    seats = recorded_seats(store, ticket.id, sitting, cfg)
    pick = recorded_pick(store, ticket.id, sitting)
    if seats is None:
        limit = cost_limit(cfg, store, ticket)
        cost = cost_of(cfg, store)
        if pick is None:
            facts = facts_of(cfg, store, ticket, paths)

            def router_fits() -> bool:
                trial = seat_up(cfg, store, ticket, council.select_roster(snap, library, facts), high_risk)
                spare = cfg.budget.reserve_per_attempt_usd
                return trial.error is None and council.estimate(trial.seats, cost, rules.rounds, spare) <= limit

            pick = decide_roster(cfg, store, ticket, sitting, snap, library, facts, router_fits, request)
        if pick.error:
            return not_convened(store, ticket, sitting, request, pick.error)
        seating = seat_up(cfg, store, ticket, pick, high_risk)
        for persona, why in seating.skipped:
            store.event(
                ticket.id,
                "council.seat",
                {"cycle": cycle, "sitting": sitting.number, "persona": persona, "skipped": why},
            )
        if seating.wait_until is not None:
            from agent_factory.state import to_iso

            return Result(
                "wait", until=to_iso(seating.wait_until), reason="a required council seat's members cool down"
            )
        if seating.error:
            return not_convened(store, ticket, sitting, request, seating.error)
        trimmed = council.trim(seating.seats, cost, rules.rounds, limit, rules.quorum)
        if trimmed.dropped:
            store.event(
                ticket.id,
                "council.trimmed",
                {"cycle": cycle, "sitting": sitting.number, "dropped": list(trimmed.dropped),
                 "estimate": trimmed.estimate, "limit": trimmed.limit},
            )  # fmt: skip
        if not trimmed.affordable:
            reason = f"council estimate ${trimmed.estimate:.2f} is over the limit ${trimmed.limit:.2f}"
            return not_convened(store, ticket, sitting, request, reason, status="unaffordable")
        seats = list(trimmed.seats)
        for seat in seats:
            store.event(
                ticket.id,
                "council.seat",
                {"cycle": cycle, "sitting": sitting.number, "persona": seat.persona, "seat": seat.seat,
                 "member": seat.member.name, "decisive": seat.decisive, "kind": seat.kind},
            )  # fmt: skip
        store.event(
            ticket.id,
            "council.convened",
            {
                "cycle": cycle,
                "sitting": sitting.number,
                "head": ticket.head_sha,
                "trigger": request.trigger,
                "mode": request.mode,
                "roster": list(pick.rosters),
                "seats": [seat_payload(seat, library) for seat in seats],
                "estimate": trimmed.estimate,
                "limit": trimmed.limit,
            },
        )
    return vote(cfg, store_factory, store, ticket, sitting, request, library, list(seats), pick)


SUMMARY_POINTS = 5
SUMMARY_POINT_CHARS = 300


def ballot_summary(text: str) -> str:
    """A round-1 ballot as round 2 reads it in the shared-prefix layout (owner decision W8): the verdict line (verdict,
    persona, scope) and at most five points, the `Reason:` line and the `- ` findings first, else the first line of
    the summary. Each point is cut at 300 characters."""
    lines = text.replace("\r\n", "\n").strip().split("\n")
    body = [line.strip() for line in lines[1:] if line.strip()]
    reasons = [line for line in body if line.lower().startswith("reason:")]
    findings = [line for line in body if line.startswith("- ")]
    points = [*reasons, *findings] or body[:1]
    out = [lines[0].strip(), *(f"- {p.removeprefix('- ')}"[:SUMMARY_POINT_CHARS] for p in points[:SUMMARY_POINTS])]
    if len(points) > SUMMARY_POINTS:
        out.append(f"(+{len(points) - SUMMARY_POINTS} more points in the full ballot)")
    return "\n".join(out)


def round_one_section(cfg: Any, store: Any, ticket: Any, sitting: Sitting, seats: Sequence[Seat]) -> tuple[str, str]:
    """What every round-2 seat reads: the round-1 ballots labelled by persona, members withheld. One text for every
    seat of the round, so it belongs to their shared ticket pack; in the shared-prefix layout each ballot is reduced
    to `ballot_summary`."""
    summarise = roles.prompt_layout(cfg) == roles.SHARED_PREFIX
    first = rows_of(store, ticket.id, sitting, 1)
    texts = []
    for seat in seats:
        row = first.get(seat.seat)
        name = f"{sitting.prefix}{seat.seat}"
        path = Path(store.artifact_dir(ticket.id)) / roles.artifact_name("council", sitting.cycle, seat=name)
        body = path.read_text(encoding="utf-8").strip() if row and path.is_file() else "(no valid ballot)"
        if summarise and row and path.is_file():
            body = ballot_summary(body)
        texts.append(f"### {seat.seat} ({seat.persona})\n{body}")
    heading = "Round-1 ballots (labelled by persona, members withheld)"
    if summarise:
        heading = "Round-1 ballots, summarised: verdict line and at most 5 points each (labelled by persona, members"
        heading += " withheld)"
    return heading, "\n\n".join(texts)


def vote(
    cfg: Any,
    store_factory: Callable[[], Any],
    store: Any,
    ticket: Any,
    sitting: Sitting,
    request: Request,
    library: Library,
    seats: list[Seat],
    pick: RosterPick | None,
) -> Result:
    """Ballots of every seat that has none yet, round by round, then the tally (recorded before it is used)."""
    from agent_factory.agent import write_artifact

    rules = cfg.council
    implementer = implementer_ident(cfg, store, ticket)
    extra = ""
    if request.trigger == "split-at-limit":
        extra = (
            "## Why this council sits\nThe review panel split at the cycle limit: no implement cycle is left. Decide"
            " whether the CHANGES findings in the review artifacts must be fixed before this change may land."
        )
    for round_no in range(1, rules.rounds + 1):
        done = rows_of(store, ticket.id, sitting, round_no)
        todo = [seat for seat in seats if seat.seat not in done]
        sections: list[tuple[str, str]] = []
        if round_no == 2:
            sections = [round_one_section(cfg, store, ticket, sitting, seats)]

        def one(seat: Seat, round_no: int = round_no, sections=sections) -> tuple[Seat, str, str, Any]:
            local = store_factory()
            current = local.get(ticket.id)
            persona = library.personas[seat.persona]
            outcome, detail, attempt = run_seat(
                cfg, local, current, sitting, seat, persona, library, round_no, extra, sections
            )
            return seat, outcome, detail, attempt

        if todo:
            with ThreadPoolExecutor(max_workers=len(todo), thread_name_prefix=f"forge-council-{ticket.id}") as pool:
                results = list(pool.map(one, todo))
        else:
            results = []
        waits, holds, violations = [], [], []
        for seat, outcome, detail, attempt in results:
            if outcome == "wait":
                waits.append(detail)
                continue
            if outcome == "budget-hold":
                holds.append(detail)
                continue
            persona = library.personas[seat.persona]
            row = ballot_row(cfg, store, ticket, sitting, seat, persona, round_no, outcome, attempt, implementer)
            store.record_council_seat(ticket.id, **row)
            store.event(
                ticket.id,
                "council.ballot",
                {"cycle": sitting.cycle, "sitting": sitting.number, "round": round_no, "seat": seat.seat,
                 "persona": seat.persona, "verdict": row["verdict"], "scope": row["scope"], "veto": row["veto"],
                 "advisory": seat.advisory, "outcome": outcome},
            )  # fmt: skip
            if outcome == "violation":
                violations.append(f"{seat.seat}: {detail}")
        if violations:
            return finish(store, ticket, sitting, request, "violation", reason="; ".join(violations))
        if holds:
            return Result("hold", reason=holds[0])
        if waits:
            return Result("wait", until=min(waits), reason="a council seat waits for its agent-group member")
    rows = rows_of(store, ticket.id, sitting, rules.rounds)
    notes = {
        seat.seat: ballot_note(store, ticket, sitting, rows[seat.seat], rules.rounds)
        for seat in seats
        if seat.seat in rows
    }
    ballots = [
        Ballot(
            seat.seat,
            seat.persona,
            rows[seat.seat]["verdict"] if seat.seat in rows else council.ABSENT,
            tuple(filter(None, (rows.get(seat.seat) or {}).get("scope", "").split(","))),
            library.personas[seat.persona].veto_scope,
            required=seat.required,
            advisory=seat.advisory,
            independent=bool((rows.get(seat.seat) or {}).get("independent")),
        )
        for seat in seats
    ]
    rule = Rule(rules.quorum, rules.approve_threshold, rules.scoped_veto, request.spec_floor)
    result = council.tally(ballots, rule)
    rosters = list(pick.rosters) if pick is not None else []
    line = council.verdict_line(result, rosters)
    write_artifact(
        store,
        ticket.id,
        f"council-{sitting.tag}.md",
        tally_artifact(sitting, request, rosters, seats, rows, notes, result),
    )
    dissent = [
        dissent_line(seat, rows.get(seat.seat) or {}, notes.get(seat.seat, ""))
        for seat in seats
        if seat.seat in result.dissent
    ]
    advisory = [
        dissent_line(seat, rows.get(seat.seat) or {}, notes.get(seat.seat, "")) for seat in seats if seat.advisory
    ]
    text = ""
    if dissent or advisory:
        text = "\n".join(
            [f"Agent Factory council on {ticket.id} (sitting {sitting.tag}): {result.outcome}.", "", line, ""]
            + (["Dissent:", *dissent] if dissent else [])
            + (["", "Advisory (never counted):", *advisory] if advisory else [])
        )
    return finish(
        store,
        ticket,
        sitting,
        request,
        DECIDED,
        outcome=result.outcome,
        reason=result.reason,
        tally=result.counts,
        dissent=[seats_by_id.persona for seats_by_id in seats if seats_by_id.seat in result.dissent],
        rule=rule.to_dict(),
        tally_line=line,
        dissent_text=text,
    )


# ---------------------------------------------------------------------------------------------------------------
# Signer records used by the orchestrator


def signer_verdict(store: Any, ticket_id: str) -> str | None:
    """The verdict of a signer that ran since the ticket last entered `signoff` (7.4 "a signer ran" is read from the
    record): a council that waits or resumes never runs the signer a second time."""
    entries = [e["id"] for e in store.events(ticket_id, "move") if e["data"].get("to") == "signoff"]
    since = entries[-1] if entries else 0
    found = [
        e["data"].get("detail")
        for e in store.events(ticket_id, "attempt.ok")
        if e["id"] > since and e["data"].get("role") == "signer"
    ]
    return found[-1] if found else None


def request(store: Any, ticket: Any, trigger: str, **data: Any) -> None:
    store.event(ticket.id, "council.requested", {"trigger": trigger, "cycle": int(ticket.cycle or 0), **data})


# ---------------------------------------------------------------------------------------------------------------
# Replay, show, dry run (P4.8)


def replay(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    """Recompute every decided sitting's tally from its recorded ballots and recorded rule; report differences."""
    out = []
    for event in store.events(ticket_id, "council.result"):
        data = event["data"]
        if data.get("status") != DECIDED:
            continue
        sitting = Sitting(data["cycle"], data.get("sitting", 1))
        convened = [e for e in store.events(ticket_id, "council.convened") if sitting.matches(e["data"])]
        seats = convened[-1]["data"]["seats"] if convened else []
        rounds = max([row["round"] for row in store.council_seats(ticket_id)] or [1])
        rows = rows_of(store, ticket_id, sitting, rounds) or rows_of(store, ticket_id, sitting, 1)
        ballots = [
            Ballot(
                seat["seat"],
                seat["persona"],
                (rows.get(seat["seat"]) or {}).get("verdict", council.ABSENT),
                tuple(filter(None, (rows.get(seat["seat"]) or {}).get("scope", "").split(","))),
                tuple(filter(None, (rows.get(seat["seat"]) or {}).get("veto_scope", "").split(","))),
                required=seat["kind"] == "required",
                advisory=seat["kind"] == "advisory",
                independent=bool((rows.get(seat["seat"]) or {}).get("independent")),
            )
            for seat in seats
        ]
        again = council.tally(ballots, Rule.from_dict(data["rule"]))
        out.append(
            {"cycle": sitting.cycle, "sitting": sitting.number, "recorded": data["outcome"],
             "replayed": again.outcome, "same": again.outcome == data["outcome"] and again.counts == data["tally"]}
        )  # fmt: skip
    return out


def show(store: Any, ticket_id: str) -> dict[str, Any]:
    ticket = store.get(ticket_id)
    return {
        "ticket": ticket.id,
        "phase": ticket.phase,
        "rosters": [e["data"] for e in store.events(ticket.id, "council.roster")],
        "convened": [e["data"] for e in store.events(ticket.id, "council.convened")],
        "seats": store.council_seats(ticket.id),
        "results": [e["data"] for e in store.events(ticket.id, "council.result")],
        "replay": replay(store, ticket.id),
    }


def dry_run(cfg: Any, store: Any, ticket: Any) -> dict[str, Any]:
    """`forge council roster <ticket>`: 7.3.2 and 7.6 for the current head with no model call and no write."""
    snap = settings_snapshot(cfg, store, ticket, record=False)
    if snap.get("error"):
        return {"ticket": ticket.id, "error": snap["error"]}
    library = council.snapshot_library(cfg, snap)
    paths = jev.diffstat(cfg, ticket).paths if Path(ticket.worktree).is_dir() else ()
    facts = facts_of(cfg, store, ticket, paths)
    cycle = max(1, int(ticket.cycle or 0))
    numbers = sittings(store, ticket.id, cycle)
    saved = saved_roster(store, ticket.id)
    pick = council.select_roster(snap, library, facts, saved=saved)
    out: dict[str, Any] = {"ticket": ticket.id, "facts": facts.to_dict(), "roster": pick.to_dict(),
                           "pick_mode": snap["pick"], "sittings_this_cycle": numbers}  # fmt: skip
    if pick.error:
        return out
    seating = seat_up(cfg, store, ticket, pick, (ticket.risk or "") == "high")
    out["seating"] = {
        "seats": [seat_payload(seat, library) for seat in seating.seats],
        "skipped": [list(pair) for pair in seating.skipped],
        "wait_until": seating.wait_until.isoformat() if seating.wait_until else None,
        "error": seating.error,
    }
    if seating.error is None and seating.wait_until is None:
        trimmed = council.trim(
            seating.seats, cost_of(cfg, store), cfg.council.rounds, cost_limit(cfg, store, ticket), cfg.council.quorum
        )
        out["cost"] = {"estimate": trimmed.estimate, "limit": trimmed.limit, "dropped": list(trimmed.dropped),
                       "affordable": trimmed.affordable}  # fmt: skip
    return out


def board_card(
    events: Sequence[Mapping[str, Any]], seats: Sequence[Mapping[str, Any]], attempts: Sequence[Mapping[str, Any]]
) -> dict[str, Any] | None:
    """The board's council card of one ticket (7.9), from its `council.*` events and `council_seats` rows."""
    results = [e for e in events if e["kind"] == "council.result"]
    rosters = [e for e in events if e["kind"] == "council.roster"]
    if not rosters and not results:
        return None
    convened = [e for e in events if e["kind"] == "council.convened"]
    last = results[-1]["data"] if results else {}
    roster = rosters[-1]["data"] if rosters else {}
    current = convened[-1]["data"] if convened else {}
    titles = {seat["seat"]: seat for seat in current.get("seats", [])}
    cost = {row.get("id"): row.get("cost_usd") or 0.0 for row in attempts}
    grid = []
    for row in seats:
        number, seat = split_seat(row["seat"])
        if (row["cycle"], number) != (current.get("cycle"), current.get("sitting", 1)):
            continue
        grid.append(
            {
                "seat": seat,
                "round": row["round"],
                "persona": row["persona"],
                "title": (titles.get(seat) or {}).get("title"),
                "member": row["member"],
                "runtime": row["runtime"],
                "model": row["model"],
                "profile": row["profile"],
                "required": bool(row["required"]),
                "decisive": bool(row["decisive"]),
                "advisory": bool(row["advisory"]),
                "verdict": row["verdict"],
                "scope": row["scope"],
                "veto": row["veto"],
            }
        )
    return {
        "rosters": roster.get("rosters", []),
        "fired": (roster.get("pick") or {}).get("fired", {}),
        "trigger": current.get("trigger") or last.get("trigger"),
        "seats": grid,
        "outcome": last.get("outcome") or last.get("status"),
        "reason": last.get("reason"),
        "dissent": last.get("dissent", []),
        "estimate_usd": current.get("estimate"),
        "cost_usd": round(sum(cost.get(row["attempt_id"], 0.0) for row in seats if row.get("attempt_id")), 4),
    }


# ---------------------------------------------------------------------------------------------------------------
# Doctor (P4.8)


def doctor_checks(cfg: Any) -> list[tuple[str, str, str]]:
    """(level, name, detail): the resolved library with source and SHA-256, and decisive personas with no member that
    passes the independence guard for some possible implementer."""
    if getattr(cfg, "council", None) is None:
        return []
    from agent_factory.config import ConfigError

    try:
        library = council.load_library(cfg)
        council.snapshot_settings(cfg, library)
    except (council.CouncilError, ConfigError) as exc:
        return [("fail", "council personas", str(exc))]
    out = [
        (
            "ok",
            "council personas",
            "; ".join(f"{p.name} ({p.source}, {p.sha256[:12]})" for p in library.personas.values()),
        )
    ]
    group = list(cfg.groups[cfg.council.group].members) if cfg.council.group else []
    role_group = groups.role_group(cfg, "council")
    group = group or (list(role_group.members) if role_group else [implicit_member(cfg)])
    members = all_members(cfg)
    implementers = [
        council.Ident(i.runtime, i.model or "", "", i.provider) for i in [groups.configured_implementer(cfg)]
    ]
    impl_group = groups.role_group(cfg, "implementer")
    if impl_group is not None:
        implementers = [member_ident(cfg, m, []) for m in impl_group.members]
    decisive = [name for name in library.personas if library.personas[name].decisive_for]
    bare = []
    for persona in decisive:
        candidates = [
            m for m in council.seat_candidates(cfg.council, persona, members, group) if not council.advisory_only(m)
        ]
        idents = [member_ident(cfg, m, []) for m in candidates]
        if cfg.council.allow_implementer_model:
            continue
        if any(all(ident.key() == impl.key() for ident in idents) for impl in implementers):
            bare.append(persona)
    if bare:
        out.append(
            ("warn", "council guard",
             f"decisive personas with no member that differs from a possible implementer: {', '.join(bare)}"
             " (high-risk tickets would go to needs-owner)")
        )  # fmt: skip
    return out


# ---------------------------------------------------------------------------------------------------------------
# CLI: forge council <ticket> [--json] | personas [--json] | roster <ticket> [--json] | replay <ticket>


def _open(args: argparse.Namespace) -> tuple[Any, Any]:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    root = Path(getattr(args, "project_root", None) or Path.cwd())
    return load_config(root), open_store(root)


def persona_row(persona: council.Persona) -> dict[str, Any]:
    return {
        "name": persona.name,
        "title": persona.title,
        "source": persona.source,
        "sha256": persona.sha256,
        "aliases": list(persona.aliases),
        "veto_scope": list(persona.veto_scope),
        "decisive_for": list(persona.decisive_for),
        "mandate": persona.mandate,
    }


def cmd_council(args: argparse.Namespace) -> int:
    cfg, store = _open(args)
    with store:
        if args.target == "personas":
            library = council.load_library(cfg)
            rows = [persona_row(p) for p in library.personas.values()]
            if args.json:
                print(json.dumps({"base": library.base, "personas": rows}, indent=2))
                return 0
            for row in rows:
                aliases = f" (aliases {', '.join(row['aliases'])})" if row["aliases"] else ""
                decisive = f"; decisive for {', '.join(row['decisive_for'])}" if row["decisive_for"] else ""
                print(f"{row['name']}{aliases}: {row['title']} [{row['source']} {row['sha256'][:12]}]")
                print(f"  veto scope {', '.join(row['veto_scope'])}{decisive}; {row['mandate']}")
            return 0
        if args.target in ("roster", "replay"):
            if not args.ticket:
                raise ValueError(f"forge council {args.target} needs a ticket")
            ticket = store.get(args.ticket)
            if args.target == "replay":
                rows = replay(store, ticket.id)
                for row in rows:
                    state = "same" if row["same"] else "DIFFERS"
                    print(
                        f"{ticket.id} cycle {row['cycle']} sitting {row['sitting']}:"
                        f" {row['recorded']} -> {row['replayed']} ({state})"
                    )
                if not rows:
                    print(f"{ticket.id}: no decided council")
                return 0 if all(row["same"] for row in rows) else 1
            if cfg.council is None:
                raise ValueError("no [council] table in .forge/config.toml")
            report = dry_run(cfg, store, ticket)
            if args.json:
                print(json.dumps(report, indent=2, default=str))
                return 0
            print_dry_run(report)
            return 0
        ticket = store.get(args.target)
        if ticket.phase == "needs-owner" and not args.json:
            if cfg.council is None:
                raise ValueError("no [council] table in .forge/config.toml")
            if int(ticket.cycle or 0) < 1 or not ticket.head_sha:
                raise ValueError(f"{ticket.id} has not been implemented yet; a council judges a built change")
            request(store, ticket, "owner")
            moved = store.move(ticket.id, "signoff", "council requested by owner")
            print(f"{moved.id}: moved to signoff; the next forge run convenes a council (sitting asked by the owner)")
            return 0
        data = show(store, ticket.id)
    if args.json:
        print(json.dumps(data, indent=2, default=str))
        return 0
    print_show(data)
    return 0


def print_dry_run(report: Mapping[str, Any]) -> None:
    if report.get("error"):
        print(f"{report['ticket']}: council not convened: {report['error']}")
        return
    roster = report["roster"]
    print(
        f"{report['ticket']}: rosters {', '.join(roster['rosters'])} ({roster['source']}); pick = {report['pick_mode']}"
    )
    print(f"  required: {', '.join(roster['required'])}; decisive: {', '.join(roster['decisive'])}")
    print(
        f"  optional picked: {', '.join(roster['picked']) or 'none'};"
        f" label seats: {', '.join(roster['label_seats']) or 'none'}"
    )
    if roster["error"]:
        print(f"  not convened: {roster['error']}")
        return
    seating = report["seating"]
    for seat in seating["seats"]:
        print(f"  seat {seat['seat']}: {seat['member']} ({seat['kind']}{', decisive' if seat['decisive'] else ''})")
    for persona, why in seating["skipped"]:
        print(f"  skipped {persona}: {why}")
    if seating["error"] or seating["wait_until"]:
        print(f"  not convened: {seating['error'] or 'waits until ' + seating['wait_until']}")
        return
    cost = report["cost"]
    verdict = "affordable" if cost["affordable"] else "unaffordable"
    print(
        f"  estimate ${cost['estimate']:.2f} of ${cost['limit']:.2f} ({verdict});"
        f" dropped: {', '.join(cost['dropped']) or 'none'}"
    )


def print_show(data: Mapping[str, Any]) -> None:
    if not data["results"] and not data["rosters"]:
        print(f"{data['ticket']}: no council yet ({data['phase']})")
        return
    for result in data["results"]:
        print(
            f"{data['ticket']} cycle {result['cycle']} sitting {result.get('sitting', 1)}: "
            f"{result.get('outcome') or result['status']} ({result.get('reason', '')})"
        )
        if result.get("tally_line"):
            print(f"  {result['tally_line']}")
    for row in data["seats"]:
        print(
            f"  r{row['round']} {row['seat']}: {row['verdict']}"
            + (f" scope={row['scope']}" if row["scope"] else "")
            + (f" [{row['veto']}]" if row["veto"] not in (None, "none") else "")
            + f" by {row['member']} ({row['runtime']}/{row['model'] or '-'})"
        )


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "council", help="council: show a ticket's councils (and convene one from needs-owner), personas, roster"
    )
    parser.add_argument("target", help="a ticket id, or: personas | roster <ticket> | replay <ticket>")
    parser.add_argument("ticket", nargs="?", help="the ticket of `roster` and `replay`")
    parser.add_argument("--json", action="store_true", help="machine-readable output (never convenes)")
    parser.set_defaults(func=cmd_council)

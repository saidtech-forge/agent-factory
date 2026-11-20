# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""W9 (owner, 2026-11-20): a cheaper signer for low-risk sign-off, a full one for medium and high risk (design 6.9.8).

The `signoff-weight` decision (a JEV rule table, `jev_rules.toml`) says whether the signer of a ticket runs at the
`light` weight (the cheapest capable member of its group, 5.3) or at the weight frozen in its route. Sign-off is never
skipped. Three things hold whatever the table says:

- the floor: a high-risk or security-surface ticket (now, or when it was routed) keeps the route weight (rule
  `signoff.floor`);
- the escalation guard: a light signer whose answer is invalid, times out or is ESCALATE (it disagrees with the
  review panel that passed the ticket) is asked again once at the route weight, and the reason is recorded
  (`signoff.escalate.*`);
- only a grouped signer is affected: without a signer group there is no member to choose, so nothing changes.

Everything is read back from the ticket's events since it last entered `signoff`, so a resumed step (after a crash, a
group wait or a budget hold) neither repeats a light signer that already answered nor skips the escalation it owes.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_factory.ext import engine, vocab

DECISION = "signoff-weight"
LIGHT, ROUTE = vocab.SIGNOFF_WEIGHTS
ESCALATE = "ESCALATE"
FAILED = ("invalid", "timeout")  # light step outcomes that are re-run at the route weight (never a violation)
LIGHT_ARTIFACT = "signoff-light.md"  # a light signer's ESCALATE answer, kept when the route-weight signer re-signs


@dataclass(frozen=True)
class State:
    """What the signer did since the ticket last entered `signoff`.

    `verdict` is the latest signer verdict; `trigger` is set (`invalid` or `ESCALATE`) when that answer came from a
    light signer and the route-weight signer still has to be asked; `escalated` once it was asked."""

    verdict: str | None = None
    escalated: bool = False
    trigger: str | None = None


def state(store: Any, ticket_id: str) -> State:
    events = store.events(ticket_id)
    entries = [e["id"] for e in events if e["kind"] == "move" and e["data"].get("to") == "signoff"]
    since = entries[-1] if entries else 0
    verdict, escalated, trigger, light = None, False, None, False
    for event in events:
        if event["id"] <= since:
            continue
        kind, data = event["kind"], event["data"]
        if kind == "signoff.weight":
            light, trigger = bool(data.get("lightened")), None
        elif kind == "signoff.escalated":
            verdict, escalated, trigger, light = None, True, None, False
        elif data.get("role") != "signer":
            continue
        elif kind == "attempt.ok":
            verdict = data.get("detail")
            trigger = ESCALATE if light and verdict == ESCALATE else None
        elif kind == "role.failed" and light and data.get("outcome") in FAILED:
            trigger = data["outcome"]
    return State(verdict, escalated, trigger)


def floor(ticket: Any) -> str | None:
    """Why the route weight is kept whatever the table says: the high-risk floor of 6.4 rule 7 on the ticket as it
    is now, or on the facts it was routed with (a template whose weights were floored)."""
    facts = (getattr(ticket, "route", None) or {}).get("facts") or {}
    for where, risk, surfaces in (
        ("ticket", getattr(ticket, "risk", None), getattr(ticket, "surfaces", None) or []),
        ("route", facts.get("risk"), facts.get("surfaces") or []),
    ):
        if risk == "high":
            return f"{where} risk high"
        if "security" in surfaces:
            return f"{where} security surface"
    return None


def inputs_for(ticket: Any, mode: str, route_weight: str) -> dict[str, Any]:
    route = getattr(ticket, "route", None) or {}
    return {
        "role": "signer",
        "risk": ticket.risk or "medium",
        "surfaces": list(ticket.surfaces or []),
        "template": route.get("template"),
        "signoff": mode,
        "route_weight": route_weight,
    }


def choose(cfg: Any, store: Any, ticket: Any, mode: str, route_weight: str) -> str:
    """The signer's weight for this sign-off, recorded (decision row, `decisions.md`, event `signoff.weight`) before
    the signer runs. `mode` is how the ticket signs off (`council-needed`: signer, council or signer+council)."""
    current = store.get(ticket.id)
    inputs = inputs_for(current, mode, route_weight)
    why = floor(current)
    if why is not None:
        engine.record_only(store, current, DECISION, ROUTE, "signoff.floor", {**inputs, "floor": why})
        value = ROUTE
    elif DECISION not in engine.tables_for(cfg, current)[0]:
        # routed before W9: the rules frozen in its route have no signoff-weight table, so nothing changes
        engine.record_only(store, current, DECISION, ROUTE, "signoff.not-in-route", inputs)
        value = ROUTE
    else:
        value = engine.decide(cfg, store, current, DECISION, inputs).value
    weight = LIGHT if value == LIGHT else route_weight
    store.event(
        current.id,
        "signoff.weight",
        {
            "weight": weight,
            "route_weight": route_weight,
            "lightened": weight != route_weight,
            "risk": inputs["risk"],
            "mode": mode,
        },
    )
    return weight


def trigger(outcome: str, verdict: str) -> str | None:
    """Why a light signer's result must be checked by the route-weight signer, or None when it stands. A step that
    ended invalid or timed out (after its validity retry) is a light model failing the task, like an ESCALATE."""
    if outcome in FAILED:
        return outcome
    if outcome == "ok" and verdict == ESCALATE:
        return ESCALATE
    return None


def escalate(store: Any, ticket: Any, why: str, route_weight: str, detail: str = "") -> None:
    """Record why the signer runs again at the route weight, before it runs (once per entry into signoff)."""
    folder = Path(store.artifact_dir(ticket.id))
    if why == ESCALATE and (folder / "signoff.md").is_file():
        shutil.copyfile(folder / "signoff.md", folder / LIGHT_ARTIFACT)
    member = _last_member(store, ticket.id)
    data = {"reason": why, "member": member, "from": LIGHT, "to": route_weight, "detail": (detail or "")[:300]}
    rule = "signoff.escalate.verdict" if why == ESCALATE else f"signoff.escalate.{why}"
    engine.record_only(store, store.get(ticket.id), DECISION, ROUTE, rule, data)
    store.event(ticket.id, "signoff.escalated", data)


def _last_member(store: Any, ticket_id: str) -> str | None:
    signers = [a for a in store.attempts(ticket_id) if a["role"] == "signer"]
    return signers[-1].get("member") if signers else None


# ---------------------------------------------------------------------------------------------------------------
# Telemetry: signer cost by risk and weight (`forge budget`)


def cost_by_risk(store: Any, tickets: Iterable[Any]) -> list[dict[str, Any]]:
    """Signer attempts and USD per (ticket risk, weight the member was chosen for). Attempts recorded before the
    weight was kept on `attempt-start`, or run without a group, show weight `-`."""
    totals: dict[tuple[str, str], dict[str, Any]] = {}
    for ticket in tickets:
        weights: Mapping[int, str] = {
            e["data"].get("attempt"): e["data"].get("weight") or "-"
            for e in store.events(ticket.id, "attempt-start")
            if e["data"].get("role") == "signer"
        }
        for row in store.attempts(ticket.id):
            if row["role"] != "signer":
                continue
            key = (ticket.risk or "medium", weights.get(row["id"], "-"))
            entry = totals.setdefault(key, {"risk": key[0], "weight": key[1], "attempts": 0, "usd": 0.0})
            entry["attempts"] += 1
            entry["usd"] = round(entry["usd"] + (row.get("cost_usd") or 0.0), 6)
    order = {name: index for index, name in enumerate((*vocab.TIERS, "-"))}
    return sorted(
        totals.values(),
        key=lambda e: (vocab.RISKS.index(e["risk"]) if e["risk"] in vocab.RISKS else 9, order.get(e["weight"], 9)),
    )

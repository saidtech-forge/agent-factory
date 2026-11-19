# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The optional Mahmoud OS connector (design section 9, tasks M1-M6).

Imported only when `[connectors.mahmoud-os] enabled = true`. Every method answers `None` (or a fallback status)
when Mahmoud OS cannot answer, after writing `connector.fallback {use, reason}`: the caller then uses the built-in
behaviour, so a ticket never waits on the connector and never goes to `needs-owner` because of it. The only remote
answer that can stop a ticket is an allowance ledger refusing a reservation (422), which is a budget decision.

Uses (`use = [...]`):

- `jev`: the bridge classifies the ticket; a mapped workflow names a local template, which `ext/jev.py` accepts only
  when it is at least as strict as the built-in route, and then joins with it (9.3).
- `skills`: the project's skills are written to a local cache that skill search indexes as source `mahmoud-os` with
  `reference` trust (9.4). A failed sync empties the cache, so the run sees what a disabled connector sees.
- `council-mirror`: a finished council is mirrored as a `perspectives` council, write-only (9.5).
- `escalations`: every `needs-owner` entry becomes a governance decision; with `accept_decisions = true` an
  approved decision resumes the ticket and a denied one declines it (9.5).
- `allowance`: a reservation is held from routing until the ticket is landed or declined (9.6).

Writes go through the outbox of `connectors/base.py`, so an outage delays them instead of losing them.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
import urllib.parse
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_factory import __version__
from agent_factory.connectors.base import (
    ABANDONED,
    AMBIGUOUS,
    DELIVERED,
    FAILED,
    MAX_DELIVERY_FAILURES,
    PROGRESS,
    RETRYABLE,
    Circuit,
    ConnectorError,
    Http,
    Job,
    delivered,
    enqueue,
    expect,
    expect_list,
    pending,
    queued_ids,
    read_token,
    redact,
)
from agent_factory.ext import vocab

NAME = "mahmoud-os"
NONE = type(None)

# Every Mahmoud OS operation the connector calls. tests/fixtures/mahmoud_os/openapi.json vendors exactly these
# operations from the Mahmoud OS OpenAPI document (scripts/refresh_mos_openapi.py); the contract tests check them.
OPERATIONS: dict[str, tuple[str, str]] = {
    "health": ("GET", "/health"),
    "project.get": ("GET", "/api/v1/projects/{project_id}"),
    "workflows.list": ("GET", "/api/v1/workflows"),
    "bridge.create": ("POST", "/api/v1/bridge/requests"),
    "bridge.classify": ("POST", "/api/v1/bridge/{request_id}/classify"),
    "skills.list": ("GET", "/api/v1/skills"),
    "council.create": ("POST", "/api/v1/councils"),
    "council.update": ("PATCH", "/api/v1/councils/{council_id}"),
    "decision.create": ("POST", "/api/v1/governance/decisions"),
    "decision.get": ("GET", "/api/v1/governance/decisions/{decision_id}"),
    "allowance.ledger": ("GET", "/api/v1/allowance/ledgers/{ledger_id}"),
    "allowance.reserve": ("POST", "/api/v1/allowance/ledgers/{ledger_id}/reserve"),
    "allowance.release": ("POST", "/api/v1/allowance/reservations/{reservation_id}/release"),
}

WORKFLOW_IN_EXPLANATION = re.compile(r"workflow '(.+)-v(\d+)'")
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
MAX_SEATS = 12  # CouncilCreate.seats maxItems
MIRROR_BUDGET = 0.01  # CouncilCreate.budget must be positive; a mirrored council is never executed
ESCALATION_ACTION = "forge:needs-owner"


@dataclass(frozen=True)
class RemoteDecision:
    ticket_id: str
    decision_id: str
    status: str  # approved | denied
    entry: int  # id of the move event that entered needs-owner
    resume_phase: str | None
    reason: str
    decided_by: str | None


def skills_cache(project_root: Path) -> Path:
    return Path(project_root).joinpath(*vocab.MOS_SKILLS_CACHE)


def _clip(text: Any, limit: int) -> str:
    value = str(text or "")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _one_line(text: Any, limit: int) -> str:
    return _clip(" ".join(CONTROL.sub(" ", str(text or "")).split()), limit)


def needs_owner_entry(store: Any, ticket_id: str) -> int | None:
    """The id of the move event that put the ticket in needs-owner this time (a timestamp is too coarse)."""
    entries = [e["id"] for e in store.events(ticket_id, "move") if e["data"].get("to") == "needs-owner"]
    return entries[-1] if entries else None


class MahmoudOS:
    name = NAME

    def __init__(self, cfg: Any, settings: Any, http: Http | None = None):
        self.cfg = cfg
        self.settings = settings
        self.http = http or Http(
            str(settings.base_url),
            float(settings.timeout_seconds),
            self.token,
            f"agent-factory/{__version__}",
        )
        self.circuit = Circuit()

    # -- plumbing ------------------------------------------------------------------------------------------------

    def token(self) -> str | None:
        return read_token(self.settings.token_env, getattr(self.settings, "token_keyring", None))

    def uses(self, use: str) -> bool:
        return use in self.settings.use

    def _reason(self, error: Exception) -> str:
        return _clip(redact(str(error), self.token()), 500)

    def call(
        self,
        store: Any,
        op: str,
        *,
        params: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
        body: Any = None,
        answers: Iterable[int] = (),
        answer_if: Callable[[ConnectorError], bool] | None = None,
        check: Callable[[Any], Any] | None = None,
    ) -> Any:
        """One call through the circuit. A status listed in `answers` (for which `answer_if` holds, when given) is a
        valid answer, not a failure. `check` validates the response inside the call, so an answer of the wrong
        shape counts as a failure too."""
        if self.circuit.open:
            raise ConnectorError("circuit", f"the connector is off for this run ({self.circuit.reason})")
        method, template = OPERATIONS[op]
        path = template.format(**{k: urllib.parse.quote(str(v), safe="") for k, v in (params or {}).items()})
        try:
            result = self.http.call(method, path, query=query, body=body)
            if check is not None:
                result = check(result)
        except ConnectorError as exc:
            if exc.status is not None and exc.status in set(answers) and (answer_if is None or answer_if(exc)):
                self.circuit.success()
                raise
            if self.circuit.failure(exc) and store is not None:
                store.event(None, "connector.circuit", {"state": "open", "reason": self._reason(exc)})
            raise
        self.circuit.success()
        return result

    def fallback(self, store: Any, ticket_id: str | None, use: str, error: Exception) -> None:
        store.event(ticket_id, "connector.fallback", {"use": use, "reason": self._reason(error)})

    # -- jev (9.3) -----------------------------------------------------------------------------------------------

    def bridge_request(self, ticket: Any, facts: Any, body: str | None) -> dict[str, Any]:
        line = (
            f"risk={facts.risk or 'unknown'} surfaces={','.join(facts.surfaces) or 'none'} type={facts.type}"
            f" size={facts.size} labels={','.join(facts.labels) or 'none'}"
        )
        raw = f"{ticket.title}\n{line}"
        if self.settings.send_body and body:
            raw += "\n\n" + body
        return {
            "source": "agent-factory",
            "correlation_id": str(ticket.id),
            "raw_input": raw,
            "request_metadata": {
                "risk": facts.risk,
                "surfaces": list(facts.surfaces),
                "type": facts.type,
                "size": facts.size,
                "labels": list(facts.labels),
            },
        }

    def map_workflow(self, classified: dict[str, Any]) -> tuple[str | None, str | None]:
        """(template, workflow) for an `automated` classification whose workflow is mapped; else (None, ...)."""
        if classified.get("tier") != "automated":
            return None, None
        mapping = self.settings.workflow_template
        planned = classified.get("planned_workflow_id")
        if planned and planned in mapping:
            return mapping[planned], planned
        found = WORKFLOW_IN_EXPLANATION.search(classified.get("explanation") or "")
        if found and found.group(1) in mapping:
            return mapping[found.group(1)], found.group(1)
        return None, found.group(1) if found else planned

    def route(self, store: Any, ticket: Any, facts: Any) -> str | None:
        """The local template Mahmoud OS maps this ticket to, or None (unmapped, not automated, or a failure)."""
        if not self.uses("jev") or not self.settings.workflow_template:
            return None
        body = store.get_body(ticket.id) if self.settings.send_body else None
        try:
            created = self.call(
                store,
                "bridge.create",
                body=self.bridge_request(ticket, facts, body),
                check=lambda d: expect(d, {"id": str}, "bridge request"),
            )
            shape = {"id": str, "tier": (str, NONE), "explanation": (str, NONE), "planned_workflow_id": (str, NONE)}
            classified = self.call(
                store,
                "bridge.classify",
                params={"request_id": created["id"]},
                check=lambda d: expect(d, shape, "bridge classification"),
            )
        except ConnectorError as exc:
            self.fallback(store, ticket.id, "jev", exc)
            return None
        template, workflow = self.map_workflow(classified)
        store.event(
            ticket.id,
            "connector.route",
            {"request_id": created["id"], "tier": classified.get("tier"), "workflow": workflow, "template": template},
        )
        return template

    # -- skills (9.4) --------------------------------------------------------------------------------------------

    def sync_skills(self, store: Any) -> int | None:
        """Refresh the local cache from `GET /skills`. On failure the cache is emptied (built-in behaviour)."""
        cache = skills_cache(self.cfg.project_root)
        if not self.uses("skills"):
            return None
        try:
            items = self.call(
                store,
                "skills.list",
                query={"project_id": str(self.settings.project_id)},
                check=lambda d: expect_list(d, "skills"),
            )
        except ConnectorError as exc:
            shutil.rmtree(cache, ignore_errors=True)
            self.fallback(store, None, "skills", exc)
            return None
        from agent_factory.ext.skills import NAME as SKILL_NAME

        files: dict[str, str] = {}
        skipped: list[str] = []
        for item in items:
            try:
                item = expect(item, {"name": str, "description": (str, NONE), "config": (dict, NONE)}, "skill")
            except ConnectorError:
                skipped.append("(malformed)")
                continue
            name = item["name"]
            if not SKILL_NAME.match(name) or name in files:
                skipped.append(_one_line(name, 60))
                continue
            body = (item.get("config") or {}).get("body")
            description = _one_line(item.get("description"), 1000)
            text = f"---\nname: {name}\ndescription: {description}\n---\n"
            # a description-only skill delivers its description: delivery sends the body, never the frontmatter
            files[name] = text + (body if isinstance(body, str) else description)
        cache.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="skills-", dir=cache.parent))
        for name, text in files.items():
            (staging / name).mkdir()
            (staging / name / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        shutil.rmtree(cache, ignore_errors=True)
        os.replace(staging, cache)
        store.event(None, "connector.skills", {"count": len(files), "skipped": skipped})
        return len(files)

    # -- council mirror (9.5) ------------------------------------------------------------------------------------

    def mirror_council(self, store: Any, ticket: Any, outcome: Any, ballots: Sequence[Any], key: str) -> bool:
        """Queue a finished council for mirroring; `key` makes it unique per ticket (e.g. `c2-1`)."""
        if not self.uses("council-mirror"):
            return False
        seats = []
        for n, ballot in enumerate(list(ballots)[:MAX_SEATS], start=1):
            label = ballot.persona + (" (advisory)" if ballot.advisory else "")
            seats.append({"id": f"s{n}", "label": _one_line(label, 120), "model": _one_line(ballot.member, 200)})
        if not seats:
            return False
        opinions = [
            {**seat, "status": "opinion", "opinion": _clip(f"VERDICT: {b.verdict}\n\n{getattr(b, 'text', '')}", 4000)}
            for seat, b in zip(seats, ballots, strict=False)
        ]
        tally = ", ".join(f"{key}={value}" for key, value in sorted((outcome.tally or {}).items()))
        synthesis = (
            f"Outcome: {outcome.outcome}\nTally: {tally or 'none'}\nDissent: {', '.join(outcome.dissent) or 'none'}"
        )
        payload = {
            "create": {
                "question": _clip(f"{ticket.id}: {ticket.title}", 4000),
                "scope": f"Agent Factory council for ticket {ticket.id}",
                "mode": "perspectives",
                "seats": seats,
                "budget": MIRROR_BUDGET,
            },
            "opinions": {"action": "forge:opinions", "seats": opinions},
            "synthesis": {"action": "forge:synthesis", "stage": "synthesis", "synthesis": _clip(synthesis, 8000)},
            "complete": {"action": "forge:complete", "stage": "complete", "status": "completed"},
        }
        return enqueue(store, ticket.id, f"council:{ticket.id}:{key}", "council-mirror", "council.mirror", payload)

    # -- escalations (9.5) ---------------------------------------------------------------------------------------

    def queue_escalations(self, store: Any) -> int:
        if not self.uses("escalations"):
            return 0
        added = 0
        for ticket in store.list(["needs-owner"]):
            entry = needs_owner_entry(store, ticket.id)
            if entry is None:
                continue
            move = next(e for e in store.events(ticket.id, "move") if e["id"] == entry)
            body = {
                "name": _one_line(f"{ticket.id}: {ticket.title}", 255),
                "description": "Agent Factory needs an owner decision. Approve to resume the ticket where it"
                " stopped (forge retry); deny to decline it (forge decline).",
                "action": ESCALATION_ACTION,
                "scope": _clip(ticket.note or "needs an owner decision", 4000),
                "details": {
                    "ticket": str(ticket.id),
                    "phase": str(move["data"].get("from") or ""),
                    "resume_phase": str(ticket.resume_phase or ""),
                    "pr": str(ticket.pr or ""),
                },
            }
            if self.settings.project_id:
                body["project_id"] = str(self.settings.project_id)
            payload = {"body": body, "entry": entry, "resume_phase": ticket.resume_phase}
            added += enqueue(
                store, ticket.id, f"escalation:{ticket.id}:{entry}", "escalations", "decision.create", payload
            )
        return added

    def remote_decisions(self, store: Any) -> list[RemoteDecision]:
        """Approved or denied decisions of tickets still in the needs-owner entry they were escalated from. Read
        only with `accept_decisions = true` (P5); anything malformed or failed is no decision (fail closed)."""
        if not (self.uses("escalations") and self.settings.accept_decisions) or self.circuit.open:
            return []  # an open circuit means no answer this run: nothing to poll, nothing to log per ticket
        found = []
        for ticket in store.list(["needs-owner"]):
            if self.circuit.open:
                break
            entry = needs_owner_entry(store, ticket.id)
            result = delivered(store, ticket.id, f"escalation:{ticket.id}:{entry}") if entry else None
            if not result or not result.get("decision_id"):
                continue
            decision_id = str(result["decision_id"])
            try:
                shape = {"id": str, "status": str, "decision_reason": (str, NONE), "decided_by": (str, NONE)}
                data = self.call(
                    store,
                    "decision.get",
                    params={"decision_id": decision_id},
                    check=lambda d, shape=shape: expect(d, shape, "decision"),
                )
            except ConnectorError as exc:
                self.fallback(store, ticket.id, "escalations", exc)
                continue
            if data["id"] != decision_id or data["status"] not in ("approved", "denied"):
                continue
            found.append(
                RemoteDecision(
                    ticket_id=ticket.id,
                    decision_id=decision_id,
                    status=data["status"],
                    entry=entry,
                    resume_phase=result.get("resume_phase"),
                    reason=_one_line(data.get("decision_reason"), 500),
                    decided_by=data.get("decided_by"),
                )
            )
        return found

    def apply(self, store: Any, decision: RemoteDecision, cleanup: Callable[[Any], None] | None = None) -> str | None:
        """Act on a remote decision: approved = `forge retry`, denied = `forge decline`. Checked again here: the
        connector must still accept decisions and the ticket must still be in the same needs-owner entry."""
        from agent_factory import cli

        if not (self.uses("escalations") and self.settings.accept_decisions):
            return None
        ticket = store.get(decision.ticket_id)
        if ticket.phase != "needs-owner" or needs_owner_entry(store, ticket.id) != decision.entry:
            return None
        if ticket.resume_phase != decision.resume_phase:
            return None
        who = f" by {decision.decided_by}" if decision.decided_by else ""
        if decision.status == "approved":
            moved = cli.retry_ticket(store, ticket, f"approved in Mahmoud OS{who}")
        else:
            reason = f"declined in Mahmoud OS{who}" + (f": {decision.reason}" if decision.reason else "")
            moved = store.move(ticket.id, "declined", reason)
            if cleanup is not None:
                cleanup(moved)
        store.event(
            ticket.id,
            "owner.remote-decision",
            {"decision_id": decision.decision_id, "status": decision.status, "to": moved.phase},
        )
        return moved.phase

    # -- allowance (9.6) -----------------------------------------------------------------------------------------

    def active_reservation(self, store: Any, ticket_id: str) -> str | None:
        reserved = [e["data"]["reservation_id"] for e in store.events(ticket_id, "connector.reserved")]
        released = queued_ids(store, ticket_id)
        held = [r for r in reserved if f"release:{r}" not in released]
        return held[-1] if held else None

    def reserve(self, store: Any, ticket: Any, usd: float) -> tuple[str, str | None]:
        """("reserved", id) | ("held", id) | ("exhausted", reason) | ("skipped" | "fallback", None)."""
        ledger = self.settings.ledger_id
        if not self.uses("allowance") or not ledger:
            return "skipped", None
        held = self.active_reservation(store, ticket.id)
        if held:
            return "held", held
        units = max(1, math.ceil(usd * int(self.settings.units_per_usd or 100)))
        # Tags the reservation in Mahmoud OS: it has no route to look a reservation up, so an answer lost to a
        # timeout cannot be reconciled automatically; the tag lets the owner find and release it there.
        invocation = str(uuid.uuid4())
        try:
            data = self.call(
                store,
                "allowance.reserve",
                params={"ledger_id": ledger},
                body={"ledger_id": str(ledger), "units": units, "invocation_id": invocation},
                answers=(422,),
                answer_if=lambda exc: insufficient(exc.answer),
                check=lambda d: expect(d, {"id": str, "units": int, "status": str}, "reservation"),
            )
        except ConnectorError as exc:
            if exc.status == 422 and insufficient(exc.answer):
                store.event(ticket.id, "connector.allowance-refused", {"ledger_id": ledger, "units": units})
                return "exhausted", (
                    f"budget exhausted: the Mahmoud OS allowance ledger refused {units} units for ${usd:.2f}"
                )
            if exc.kind in AMBIGUOUS or exc.kind == "schema":  # it may exist in Mahmoud OS without an id here
                unknown = {
                    "ledger_id": ledger,
                    "units": units,
                    "invocation_id": invocation,
                    "reason": self._reason(exc),
                }
                store.event(ticket.id, "connector.allowance-unknown", unknown)
            self.fallback(store, ticket.id, "allowance", exc)
            return "fallback", None
        store.event(
            ticket.id,
            "connector.reserved",
            {"reservation_id": data["id"], "units": units, "ledger_id": ledger, "invocation_id": invocation},
        )
        return "reserved", data["id"]

    def queue_releases(self, store: Any) -> int:
        if not self.uses("allowance"):
            return 0
        added = 0
        finished = {t.id for t in store.list(["landed", "declined"])}
        for event in store.events(None, "connector.reserved"):
            if event["ticket_id"] in finished:
                rid = event["data"]["reservation_id"]
                added += enqueue(
                    store, event["ticket_id"], f"release:{rid}", "allowance", "allowance.release", {"id": rid}
                )
        return added

    # -- outbox --------------------------------------------------------------------------------------------------

    def flush(self, store: Any) -> dict[str, int]:
        """Deliver queued writes in order. Retryable failures stay queued (up to MAX_DELIVERY_FAILURES counted
        failures); a create whose outcome is unknown is abandoned rather than repeated."""
        counts = {"delivered": 0, "failed": 0, "abandoned": 0}
        for job in pending(store):
            if self.circuit.open:
                break
            if not self.uses(job.use):
                store.event(job.ticket_id, ABANDONED, {"id": job.id, "reason": f"{job.use} is no longer in use"})
                counts["abandoned"] += 1
                continue
            try:
                result = self._deliver(store, job)
            except ConnectorError as exc:
                counts[self._failed(store, job, exc)] += 1
                continue
            store.event(job.ticket_id, DELIVERED, {"id": job.id, "result": result})
            counts["delivered"] += 1
        return counts

    def _failed(self, store: Any, job: Job, exc: ConnectorError) -> str:
        idempotent = job.op == "allowance.release" or "council_id" in job.progress
        reason = self._reason(exc)
        if exc.kind in AMBIGUOUS and not idempotent:
            reason = f"outcome unknown ({reason}); not repeated, to avoid a duplicate"
        elif exc.kind in RETRYABLE or exc.kind in AMBIGUOUS:
            counted = exc.kind not in ("auth", "circuit")
            if not counted or job.failures + 1 < MAX_DELIVERY_FAILURES:
                store.event(
                    job.ticket_id, FAILED if counted else "connector.deferred", {"id": job.id, "reason": reason}
                )
                return "failed"
            reason = f"gave up after {MAX_DELIVERY_FAILURES} failures: {reason}"
        store.event(job.ticket_id, ABANDONED, {"id": job.id, "reason": reason})
        return "abandoned"

    def _deliver(self, store: Any, job: Job) -> dict[str, Any]:
        if job.op == "decision.create":
            ticket = store.get(job.ticket_id)
            if ticket.phase != "needs-owner" or needs_owner_entry(store, ticket.id) != job.payload.get("entry"):
                raise ConnectorError("rejected", "the ticket left this needs-owner entry before it was escalated")
            data = self.call(
                store,
                "decision.create",
                body=job.payload["body"],
                check=lambda d: expect(d, {"id": str, "status": str}, "decision"),
            )
            return {"decision_id": data["id"], "resume_phase": job.payload.get("resume_phase")}
        if job.op == "allowance.release":
            try:
                self.call(store, "allowance.release", params={"reservation_id": job.payload["id"]}, answers=(404, 409))
            except ConnectorError as exc:
                if exc.status not in (404, 409):
                    raise
                return {"already": exc.status}
            return {}
        if job.op == "council.mirror":
            return self._mirror(store, job)
        raise ConnectorError("rejected", f"unknown queued operation {job.op!r}")

    def _mirror(self, store: Any, job: Job) -> dict[str, Any]:
        """POST, then forward-only PATCHes: opinions, synthesis, complete. Progress is recorded per step, so a
        retry resumes after the last step that Mahmoud OS accepted."""
        if "council_id" not in job.progress:
            data = self.call(
                store, "council.create", body=job.payload["create"], check=lambda d: expect(d, {"id": str}, "council")
            )
            job.progress["council_id"] = data["id"]
            store.event(job.ticket_id, PROGRESS, {"id": job.id, "state": {"council_id": data["id"], "step": "create"}})
        council = job.progress["council_id"]
        steps = ("opinions", "synthesis", "complete")
        done = job.progress.get("step", "create")
        for step in steps[steps.index(done) + 1 if done in steps else 0 :]:
            try:
                self.call(
                    store, "council.update", params={"council_id": council}, body=job.payload[step], answers=(409,)
                )
            except ConnectorError as exc:
                if exc.status != 409:
                    raise
            job.progress["step"] = step
            store.event(job.ticket_id, PROGRESS, {"id": job.id, "state": {"step": step}})
        return {"council_id": council}

    # -- one pass between run iterations ------------------------------------------------------------------------

    def sync(self, store: Any) -> list[RemoteDecision]:
        self.queue_escalations(store)
        self.queue_releases(store)
        self.flush(store)
        return self.remote_decisions(store)

    def settle(
        self, store: Any, decisions: Iterable[RemoteDecision], cleanup: Callable[[Any], None] | None = None
    ) -> list[tuple[RemoteDecision, str]]:
        """Apply remote decisions, then release what a denial finished at once: the caller may exit right after
        (a run whose last ticket was just declined), and a held reservation would block other tickets."""
        done = [(d, phase) for d in decisions if (phase := self.apply(store, d, cleanup))]
        if any(phase == "declined" for _, phase in done) and self.queue_releases(store):
            self.flush(store)
        return done

    # -- forge connector test (M6) -------------------------------------------------------------------------------

    def check(self) -> list[tuple[str, bool, str]]:
        """Read-only probe of every configured use; never writes and never touches the circuit."""
        results: list[tuple[str, bool, str]] = []

        def probe(name: str, op: str, show: Callable[[Any], str], **kwargs: Any) -> Any:
            method, template = OPERATIONS[op]
            path = template.format(
                **{k: urllib.parse.quote(str(v), safe="") for k, v in kwargs.pop("params", {}).items()}
            )
            try:
                data = self.http.call(method, path, **kwargs)
                results.append((name, True, show(data)))
                return data
            except ConnectorError as exc:
                results.append((name, False, self._reason(exc)))
            except (KeyError, TypeError, AttributeError) as exc:
                results.append((name, False, f"unexpected response shape ({type(exc).__name__})"))
            return None

        probe("health", "health", lambda d: f"status {d.get('status')}")
        probe(
            "project",
            "project.get",
            lambda d: f"{d['name']} ({d['id']})",
            params={"project_id": self.settings.project_id},
        )
        workflows = probe("workflows", "workflows.list", lambda d: f"{len(d)} workflow(s) readable")
        if workflows is not None and self.settings.workflow_template:
            names = {str(w.get("name")) for w in workflows if isinstance(w, dict)}
            unknown = sorted(key for key in self.settings.workflow_template if key not in names and not _uuid(key))
            detail = f"unknown workflow name(s): {', '.join(unknown)}" if unknown else "every mapped workflow exists"
            results.append(("jev mapping", not unknown, detail))
        if self.uses("skills"):
            probe(
                "skills",
                "skills.list",
                lambda d: f"{len(d)} skill(s)",
                query={"project_id": str(self.settings.project_id)},
            )
        if self.uses("allowance") and self.settings.ledger_id:
            probe(
                "allowance",
                "allowance.ledger",
                lambda d: f"ledger {d['id']}",
                params={"ledger_id": self.settings.ledger_id},
            )
        return results


def insufficient(answer: Any) -> bool:
    """Mahmoud OS answers an exhausted ledger with 422 and a plain `detail` string ("Insufficient allowance");
    a request it could not validate is also 422, with FastAPI's list of errors: that one is a connector failure."""
    return (
        isinstance(answer, dict) and isinstance(answer.get("detail"), str) and "allowance" in answer["detail"].lower()
    )


def _uuid(text: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", text))

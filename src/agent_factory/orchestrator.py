# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The `forge run` loop (SPEC section 8).

One iteration: pull new work, then advance every actionable ticket by exactly one step, up to K tickets at a time;
reviewers of one ticket run in parallel. Waiting tickets (needs-input, needs-owner, land with a future next_check_at)
are skipped, never polled in a busy loop: when only landing re-checks are pending, the loop sleeps until the earliest
`next_check_at` (unless --once). Exit codes: 0 nothing left, 3 only waiting work left, 1 errors, 2 environment/config
problems (lock held elsewhere, doctor failed).

Phase changes go through `state.Store.move`, which owns cycle counting: entering `implement` starts the next cycle
and diverts to `needs-owner` past `max_cycles`. `land.try_land` applies its own outcome to the store.
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_factory import agent, connectors, gitguard, gitops, roles
from agent_factory.ext import budget, council_run, engine, groups, jev, signoff
from agent_factory.ext import skills as skill_search
from agent_factory.ext.protocols import Ballot, CouncilOutcome
from agent_factory.gitops import HOOKS_OFF, git_env
from agent_factory.runtimes.base import stop_orphan

EXIT_DONE, EXIT_ERROR, EXIT_ENV, EXIT_WAITING = 0, 1, 2, 3
HOLDS = ("budget-hold", agent.GIT_HOLD)  # the ticket stays where it is; the run starts no new attempts
DOCTOR_FAIL = 2  # doctor exits 1 for WARN-only, 2 when any check FAILs
ACTIVE_PHASES = ("triage", "plan", "implement", "verify", "review", "signoff", "land")
TERMINAL_PHASES = ("landed", "declined")
HEARTBEAT_SECONDS = 20.0
WORKING_LABEL = "forge:in-progress"
PHASE_LABELS = {
    **{phase: WORKING_LABEL for phase in ("plan", "implement", "verify", "review", "signoff", "land")},
    "needs-input": "forge:needs-input",
    "needs-owner": "forge:needs-owner",
    "declined": "forge:declined",
}


def _deps() -> SimpleNamespace:
    """Collaborators owned by other modules (Appendix A). Imported lazily so this module loads on its own."""
    from agent_factory import doctor, gitops, land, sources, state, verify
    from agent_factory.github import GitHub

    return SimpleNamespace(
        Store=state.Store, GitHub=GitHub, gitops=gitops, verify=verify, land=land, doctor=doctor, sources=sources
    )


def now_utc() -> datetime:
    return datetime.now(UTC)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def normalize_ticket_id(value: str) -> str:
    text = str(value).strip()
    if text.isdigit():
        return f"T{int(text)}"
    if text[:1] in "tT" and text[1:].isdigit():
        return f"T{int(text[1:])}"
    return text


def issue_number(ticket: Any) -> int | None:
    if ticket.source != "github":
        return None
    number = re.search(r"\d+", str(ticket.source_ref))
    return int(number.group()) if number else None


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *HOOKS_OFF, "-C", str(cwd), *args], capture_output=True, timeout=120, check=False, env=git_env(args)
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", errors="replace").strip()


class Orchestrator:
    def __init__(
        self,
        cfg: Any,
        deps: SimpleNamespace,
        concurrency: int,
        only_ticket: str | None,
        wait_land: bool = False,
    ):
        self.cfg = cfg
        self.deps = deps
        self.concurrency = max(1, concurrency)
        self.only_ticket = only_ticket
        self.wait_land = wait_land
        self.stop = threading.Event()
        self.errors = 0
        self.failed: set[str] = set()
        self._local = threading.local()
        self._lock = threading.Lock()
        # Worktree creation, pushes and landing touch the shared .git (config, remote refs); git does not
        # serialise those across processes, so tickets take turns for them.
        self._repo_lock = threading.Lock()
        self.main_store: Any = None
        self.held: str | None = None  # a run or daily budget limit: no new attempts this run (design 6.7)
        self.connector: Any = None  # the optional Mahmoud OS connector (design 9), loaded only when enabled
        self.guard: Any = None  # E-1: shared git state recorded at run start (gitguard)

    # -- per-thread collaborators: each worker thread owns its own Store/GitHub instance --------------------------

    def store(self) -> Any:
        if threading.current_thread() is threading.main_thread():
            return self.main_store
        if getattr(self._local, "store", None) is None:
            self._local.store = self.deps.Store(self.cfg.project_root)
        return self._local.store

    def gh(self) -> Any:
        if getattr(self._local, "gh", None) is None:
            self._local.gh = self.deps.GitHub(self.cfg)
        return self._local.gh

    def say(self, message: str) -> None:
        with self._lock:
            print(message, flush=True)

    # -- main loop -----------------------------------------------------------------------------------------------

    def run(self, once: bool) -> int:
        self.main_store = self.deps.Store(self.cfg.project_root)
        owner = f"{socket.gethostname()}:{os.getpid()}"
        if not self.main_store.acquire_run_lock(owner):
            self.say("forge run: another run holds the project lock; exiting")
            return EXIT_ENV
        budget.reset_latch(self.main_store)  # a new run starts unheld, even within the second of the last one
        restore = self._install_signal_handlers()
        try:
            self.recover_interrupted()
            preflight = self.deps.doctor.doctor(self.cfg, run_checks=False)
            if preflight >= DOCTOR_FAIL:
                self.say("forge run: doctor preflight failed; fix the environment and retry")
                return EXIT_ENV
            if preflight:
                self.say("forge run: doctor preflight reported warnings (listed above); continuing")
                self.main_store.event(None, "preflight.warn", {"doctor_exit": preflight})
            try:  # E-1: agents' env lists are read from the base as fetched here, once per run
                self.deps.gitops.fetch_base(self.cfg)
            except self.deps.gitops.GitError as exc:
                self.say(f"forge run: could not fetch the base branch; using the last fetched one ({exc})")
                self.main_store.event(None, "base.fetch-failed", {"error": str(exc)[-500:]})
            # E-1: the shared git state every later check compares with, recorded before any agent of this run
            self.guard = gitguard.record(self.cfg)
            for name in groups.clear_unavailable(self.cfg, self.main_store):
                self.say(f"forge run: agent-group member {name} is available again")
            self.connector = connectors.load(self.cfg)
            if self.connector is not None and skill_search.settings_of(self.cfg).enabled:
                self.connector_pass("skills", lambda: self.connector.sync_skills(self.main_store))
            if skill_search.settings_of(self.cfg).enabled:
                skill_search.ensure_index(self.cfg, self.main_store, rescan=True)
            while not self.stop.is_set():
                self.pull_sources()
                self.sync_connector()
                actionable = self.actionable()
                if not actionable:
                    # a budget hold ends the run: sleeping would only wake to tickets that may not start attempts
                    if self.held or once or not self.wait_land or not self.sleep_until_land_check():
                        break
                    continue
                self.advance_all(actionable)
                self.main_store.heartbeat()
                if once:
                    # no further iteration: deliver what this pass finished (releases, escalations) before exiting
                    self.sync_connector()
                    break
            return self.exit_code()
        finally:
            restore()
            self.main_store.release_run_lock()

    def _install_signal_handlers(self):
        if threading.current_thread() is not threading.main_thread():
            return lambda: None
        names = [s for s in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, s)]
        previous = {name: signal.getsignal(getattr(signal, name)) for name in names}

        def handler(signum, _frame):
            if self.stop.is_set():
                raise KeyboardInterrupt
            self.stop.set()
            self.say("forge run: stop requested; finishing the current step (press again to abort)")

        for name in names:
            signal.signal(getattr(signal, name), handler)

        def restore() -> None:
            for name, old in previous.items():
                signal.signal(getattr(signal, name), old)

        return restore

    def recover_interrupted(self) -> None:
        """Close attempts left open by a run that died.

        Agents run in their own process group/session, so they can outlive a killed runner. Before an interrupted step
        is redone, the agent recorded for it is stopped, so two agents never work in the same worktree.
        """
        # Every live process (agent attempt or verify command) has a marker; we hold the lock, so any marker left
        # on disk belongs to a runner that died.
        tickets_dir = Path(self.cfg.project_root) / ".forge" / "state" / "tickets"
        for marker in sorted([*tickets_dir.glob("*/logs/*.pid"), *tickets_dir.glob("*/*.pid")]):
            ticket_id = marker.parent.parent.name if marker.parent.name == "logs" else marker.parent.name
            attempt_id = re.search(r"-(\d+)\.log\.pid$", marker.name)
            pid = stop_orphan(marker)
            if pid is None:
                continue
            if attempt_id:
                kind, data = "attempt.orphan-stopped", {"attempt": int(attempt_id.group(1)), "pid": pid}
            else:
                kind, data = "verify.orphan-stopped", {"marker": marker.name, "pid": pid}
            self.main_store.event(ticket_id, kind, data)
            self.say(f"[{ticket_id}] stopped pid {pid} ({marker.name}) left running by an earlier run")
        for attempt in self.main_store.attempts():
            if attempt.get("ended_at") is None:
                # Its usage died with the runner: price it like any attempt without usage (6.7), so the
                # configured `unknown_attempt_usd` still counts and an unpriced one is reported as such.
                cost_usd, cost_source = budget.attempt_cost(self.cfg, None)
                self.main_store.finish_attempt(
                    attempt["id"], None, "interrupted", None, cost_usd=cost_usd, cost_source=cost_source
                )
                self.say(
                    f"[{attempt['ticket_id']}] attempt {attempt['id']} ({attempt['role']}) was interrupted by an "
                    "earlier run; its step is redone"
                )
        # E-2: review checkouts a dead runner left behind (its agents were stopped above)
        state_dir = Path(self.cfg.project_root) / ".forge" / "state"
        for path, leftover in gitops.sweep_review_checkouts(Path(self.cfg.project_root), state_dir).items():
            self.main_store.event(None, "review-checkout.swept", {"path": path})
            if leftover:
                self.main_store.event(None, "worktree.leftover", gitops.leftover_event(Path(path), leftover))
            self.say(f"forge run: removed review checkout {path} left by an earlier run")

    def next_wake(self) -> Any:
        """Earliest `next_check_at` of an active ticket (landing re-check or agent-group cooldown), or None."""
        due = [
            parse_time(t.next_check_at)
            for t in self.tickets(ACTIVE_PHASES)
            if t.id not in self.failed and t.next_check_at
        ]
        due = [moment for moment in due if moment is not None]
        return min(due) if due else None

    def sleep_until_land_check(self) -> bool:
        """Sleep until the earliest scheduled re-check is due. False when no ticket is waiting on one.

        The deadlines are re-read after every heartbeat, so a ticket woken meanwhile (for example by
        `forge groups reset`, which clears its `next_check_at`) runs without waiting for the old deadline."""
        wake = self.next_wake()
        if wake is None:
            return False
        self.say(f"forge run: waiting until {iso(wake)} (landing re-check or agent-group cooldown)")
        while not self.stop.is_set():
            remaining = (wake - now_utc()).total_seconds()
            if remaining <= 0:
                break
            self.stop.wait(min(remaining, HEARTBEAT_SECONDS))
            self.main_store.heartbeat()
            if self.actionable():
                break
            wake = self.next_wake() or now_utc()
        return not self.stop.is_set()

    def pull_sources(self) -> None:
        if "github" not in (self.cfg.sources or {}):
            return
        try:
            self.deps.sources.sync_github(self.cfg, self.main_store, self.gh())
        except Exception as exc:  # noqa: BLE001 - a source outage must not stop work already queued
            self.errors += 1
            self.say(f"forge run: syncing GitHub issues failed: {exc}")

    def connector_pass(self, use: str, step: Any) -> Any:
        """A connector problem is never a run problem (design 9.2): anything unexpected is logged as a fallback."""
        try:
            return step()
        except Exception as exc:  # noqa: BLE001 - the connector must never stop a run
            self.main_store.event(None, "connector.fallback", {"use": use, "reason": f"{type(exc).__name__}: {exc}"})
            return None

    def sync_connector(self) -> None:
        """Between iterations (9.5): queue escalations and allowance releases, deliver queued writes, and act on
        owner decisions taken in Mahmoud OS (only with `escalations` in `use` and `accept_decisions = true`)."""
        if self.connector is None:
            return
        from agent_factory.cli import _cleanup_worktree

        def cleanup(ticket: Any) -> None:
            _cleanup_worktree(self.cfg.project_root, ticket)

        decisions = self.connector_pass("sync", lambda: self.connector.sync(self.main_store)) or []
        wanted = [d for d in decisions if self.only_ticket is None or self.wanted(self.main_store.get(d.ticket_id))]
        settled = self.connector_pass("escalations", lambda: self.connector.settle(self.main_store, wanted, cleanup))
        for decision, phase in settled or []:
            self.say(f"[{decision.ticket_id}] needs-owner -> {phase}: {decision.status} in Mahmoud OS")

    def wanted(self, ticket: Any) -> bool:
        """`--ticket` takes a ticket id (T3 or 3) or a GitHub issue reference (#12)."""
        if self.only_ticket is None:
            return True
        want = str(self.only_ticket).strip()
        if want.startswith("#"):
            return ticket.source == "github" and str(ticket.source_ref) == want[1:]
        return str(ticket.id) == normalize_ticket_id(want)

    def tickets(self, phases) -> list[Any]:
        return [t for t in self.main_store.list(phases) if self.wanted(t)]

    def actionable(self) -> list[str]:
        if self.guard is not None and self.guard.tampered and not self.held:
            self.main_store.event(None, "git.tampered", {"changed": self.guard.tampered})
            self.held = f"shared git state changed during this run: {', '.join(self.guard.tampered)}"
            self.say(f"forge run: {self.held}; no new attempts; see `forge doctor`")
        if self.held:
            return []
        due = []
        moment = now_utc()
        for ticket in self.tickets(ACTIVE_PHASES):
            if ticket.id in self.failed:
                continue
            # WAIT in any phase: landing re-checks and agent-group cooldowns both set next_check_at
            if (parse_time(ticket.next_check_at) or moment) > moment:
                continue
            due.append(ticket.id)
        return due

    def exit_code(self) -> int:
        if self.errors:
            return EXIT_ERROR
        remaining = [t for t in self.tickets(None) if t.phase not in TERMINAL_PHASES]
        return EXIT_WAITING if remaining else EXIT_DONE

    def advance_all(self, ticket_ids: list[str]) -> None:
        with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="forge-ticket") as pool:
            pending = {pool.submit(self.advance, tid) for tid in ticket_ids}
            while pending:
                _, pending = wait(pending, timeout=HEARTBEAT_SECONDS, return_when=FIRST_COMPLETED)
                self.main_store.heartbeat()

    def advance(self, ticket_id: str) -> None:
        if self.stop.is_set():
            return
        store = self.store()
        ticket = store.get(ticket_id)
        if ticket.phase not in ACTIVE_PHASES:
            return
        try:
            getattr(self, f"step_{ticket.phase}")(store, ticket)
        except engine.NeedsOwner as exc:  # a JEV decision in needs-owner mode found no rule (6.9.4)
            current = store.get(ticket_id)
            if current.phase in ACTIVE_PHASES:
                self.needs_owner(store, current, str(exc))
        except jev.RoleFailed as failed:  # an optional JEV agent call broke read-only: never swallowed
            current = store.get(ticket_id)
            if current.phase in ACTIVE_PHASES:
                self.failed_role(store, current, failed.role, failed.outcome, failed.detail)
        except Exception as exc:  # noqa: BLE001 - one broken ticket must not take the others down
            with self._lock:
                self.errors += 1
                self.failed.add(ticket_id)
            store.event(ticket_id, "step.error", {"phase": ticket.phase, "error": f"{type(exc).__name__}: {exc}"})
            self.say(f"[{ticket_id}] {ticket.phase}: error: {exc}")
        self.sync_labels(store, ticket_id)

    def sync_labels(self, store: Any, ticket_id: str) -> None:
        """Mirror the phase on the GitHub issue with one forge:* status label (created by `forge init`)."""
        ticket = store.get(ticket_id)
        number = issue_number(ticket)
        if number is None:
            return
        wanted = PHASE_LABELS.get(ticket.phase)
        last = store.last_event(ticket.id, "labels")
        current = last["data"].get("label") if last else None
        if wanted == current:
            return
        try:
            if current:
                self.gh().remove_label(number, current)
            if wanted:
                self.gh().add_label(number, wanted)
            store.event(ticket.id, "labels", {"label": wanted, "removed": current})
        except Exception as exc:  # noqa: BLE001 - a label is cosmetic; never lose the state change for it
            store.event(ticket.id, "notify.failed", {"error": f"labels: {exc}"})

    # -- transitions shared by several steps ---------------------------------------------------------------------

    def needs_owner(self, store: Any, ticket: Any, reason: str) -> None:
        store.move(ticket.id, "needs-owner", note=reason)
        self.notify(ticket, f"Agent Factory needs an owner decision on {ticket.id}: {reason}")
        self.say(f"[{ticket.id}] {ticket.phase} -> needs-owner: {reason}")

    def back_to_implement(self, store: Any, ticket: Any, reason: str) -> None:
        moved = store.move(ticket.id, "implement", note=reason)  # the store diverts to needs-owner past max_cycles
        if moved.phase == "needs-owner":
            self.notify(ticket, f"Agent Factory needs an owner decision on {ticket.id}: {moved.note}")
            self.say(f"[{ticket.id}] {ticket.phase} -> needs-owner: {moved.note}")
            return
        self.say(f"[{ticket.id}] {ticket.phase} -> implement (cycle {moved.cycle}): {reason}")

    def advance_to(self, store: Any, ticket: Any, phase: str, note: str = "", **fields: Any) -> None:
        store.move(ticket.id, phase, note=note, **fields)
        self.say(f"[{ticket.id}] {ticket.phase} -> {phase}")

    def notify(self, ticket: Any, body: str) -> None:
        number = issue_number(ticket)
        if number is None:
            return
        try:
            self.gh().comment(number, body)
        except Exception as exc:  # noqa: BLE001 - a failed comment must not lose the state change
            self.store().event(ticket.id, "notify.failed", {"error": str(exc)})

    def artifact(self, store: Any, ticket: Any, name: str) -> str:
        path = Path(store.artifact_dir(ticket.id)) / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def failed_role(self, store: Any, ticket: Any, role: str, outcome: str, detail: str) -> None:
        if outcome == "wait":
            return self.wait_for_group(store, ticket, role, detail)
        if outcome == "no-member":
            return self.needs_owner(store, ticket, f"{role}: no agent-group member can run: {detail}")
        if outcome == "budget":
            return self.needs_owner(store, ticket, f"{role}: {detail}")
        if outcome in HOLDS:
            return self.hold(ticket, detail)
        self.needs_owner(store, ticket, f"{role} attempt failed ({outcome}): {detail}")

    def hold(self, ticket: Any, reason: str) -> None:
        """A run or daily budget limit: the ticket stays where it is and this run starts no new attempts."""
        with self._lock:
            self.held = reason
        self.say(f"[{ticket.id}] {ticket.phase}: {reason}; no new attempts this run")

    def wait_for_group(self, store: Any, ticket: Any, role: str, until: str) -> None:
        """Every member of the role's group is cooling down: stay in the phase until the earliest one is back."""
        store.update(ticket.id, next_check_at=until, note=f"{role}: every agent-group member is cooling down")
        self.say(f"[{ticket.id}] {ticket.phase}: {role} waits for an agent-group member until {until}")

    # -- one step per phase --------------------------------------------------------------------------------------

    def step_triage(self, store: Any, ticket: Any) -> None:
        if jev.enabled(self.cfg) and self.ask_first(store, ticket):
            return
        outcome, verdict = agent.run_role(self.cfg, store, ticket, "triager", int(ticket.cycle or 0))
        if outcome != "ok":
            return self.failed_role(store, ticket, "triager", outcome, verdict)
        text = self.artifact(store, ticket, "triage.md")
        if verdict == "ACCEPT":
            risk, surfaces = roles.triage_fields(text)
            ticket = store.update(ticket.id, risk=risk, surfaces=surfaces)
            if jev.enabled(self.cfg):
                remote = None
                if self.connector is not None:
                    remote = lambda facts: self.connector.route(store, ticket, facts)  # noqa: E731
                try:
                    route = jev.decide_route(self.cfg, store, ticket, text, remote=remote)
                except jev.RoleFailed as failed:
                    return self.failed_role(store, ticket, failed.role, failed.outcome, failed.detail)
                self.say(f"[{ticket.id}] JEV route {route['template']} ({route['source']})")
            if self.connector is not None:
                ticket = store.get(ticket.id)
                usd = float((ticket.budget or {}).get("usd", self.cfg.budget.ticket_usd))
                status, detail = self.connector.reserve(store, ticket, usd)
                if status == "exhausted":
                    return self.needs_owner(store, ticket, str(detail))
            return self.advance_to(store, ticket, "plan", note=f"accepted, risk {risk}")
        self.notify(ticket, text)
        target = "needs-input" if verdict == "ASK" else "declined"
        self.advance_to(store, ticket, target, note=f"triage {verdict.lower()}")

    def ask_first(self, store: Any, ticket: Any) -> bool:
        """6.9.1 ask-or-proceed: an obviously incomplete request goes to needs-input with a tool-written question,
        without any model call. `proceed` never skips the triager."""
        asked = store.decisions(ticket.id, "ask-or-proceed")
        if asked and asked[-1]["value"] == "proceed" and asked[-1]["created_at"] >= ticket.phase_entered_at:
            return False  # already decided `proceed` since the ticket entered triage (e.g. a group WAIT re-entry)
        inputs = engine.ask_inputs(self.cfg, store, ticket)
        decided = engine.decide(self.cfg, store, ticket, "ask-or-proceed", inputs)
        if decided.value != "ask":
            return False
        items = ["Please describe the change: what should happen, and how to check it."]
        items = items if inputs["body_chars"] < 40 else []
        items += [f"Please add a section '{heading}'." for heading in inputs["template_missing"]]
        missing = [f"{n}. {item}" for n, item in enumerate(items or ["Please give more detail."], start=1)]
        question = "\n".join(
            [
                "VERDICT: ASK",
                "",
                f"The request needs more detail before triage (JEV rule {decided.rule_id or decided.decided_by};"
                " no model was asked):",
                *missing,
            ]
        )
        agent.write_artifact(store, ticket.id, "triage.md", question)
        self.notify(ticket, question)
        self.advance_to(store, ticket, "needs-input", note="JEV: request incomplete")
        return True

    def bump_risk(self, store: Any, ticket: Any, paths: list[str], where: str) -> None:
        """6.9.1 risk-bump: touched paths can only add surfaces and raise the risk."""
        decided = engine.decide(self.cfg, store, ticket, "risk-bump", {"paths": paths, "phase": where})
        before = store.get(ticket.id)
        after = engine.apply_risk_bump(store, before, decided.value)
        if (after.risk, after.surfaces) != (before.risk, before.surfaces):
            self.say(f"[{ticket.id}] JEV risk bump ({decided.rule_id}): risk {after.risk}, surfaces {after.surfaces}")

    def changed_paths(self, ticket: Any) -> list[str]:
        return list(jev.diffstat(self.cfg, ticket).paths)

    def step_plan(self, store: Any, ticket: Any) -> None:
        outcome, verdict = agent.run_role(self.cfg, store, ticket, "planner", int(ticket.cycle or 0))
        if outcome != "ok":
            return self.failed_role(store, ticket, "planner", outcome, verdict)
        if verdict == "ASK":
            self.notify(ticket, self.artifact(store, ticket, "plan.md"))
            return self.advance_to(store, ticket, "needs-input", note="planner asked questions")
        if jev.enabled(self.cfg):
            self.bump_risk(store, ticket, engine.plan_paths(self.artifact(store, ticket, "plan.md")), "plan")
        self.advance_to(store, ticket, "implement", note="planned")

    def step_implement(self, store: Any, ticket: Any) -> None:
        cycle = max(1, int(ticket.cycle or 0))
        with self._repo_lock:
            worktree = Path(self.deps.gitops.ensure_worktree(self.cfg, ticket))
        ticket = store.get(ticket.id)
        outcome, verdict = agent.run_role(self.cfg, store, ticket, "implementer", cycle)
        if outcome != "ok":
            return self.failed_role(store, ticket, "implementer", outcome, verdict)
        build = self.artifact(store, ticket, f"build-{cycle}.md")
        if verdict == "BLOCKED":
            reasons = [ln.split(":", 1)[1].strip() for ln in build.splitlines() if ln.strip().startswith("Reason:")]
            reason = reasons[0] if reasons else "implementer reported BLOCKED"
            return self.needs_owner(store, ticket, f"implementer blocked: {reason}")
        if self.tool_commits(store, ticket) and _git(worktree, "status", "--porcelain"):
            _git(worktree, "add", "-A")
            _git(worktree, "commit", "-q", "-m", roles.tool_commit_message(ticket))
            store.event(ticket.id, "tool-commit", {"cycle": cycle, "head": _git(worktree, "rev-parse", "HEAD")})
        if _git(worktree, "status", "--porcelain"):
            return self.needs_owner(store, ticket, "implementer reported READY but left uncommitted changes")
        if _git(worktree, "rev-list", "--count", f"refs/remotes/origin/{self.cfg.base_branch}..HEAD") == "0":
            return self.needs_owner(store, ticket, "implementer reported READY without any commit")
        with self._repo_lock:
            self.deps.gitops.push_branch(self.cfg, ticket)
        head = _git(worktree, "rev-parse", "HEAD")
        if jev.enabled(self.cfg):
            self.bump_risk(store, ticket, self.changed_paths(ticket), "implement")
        number = issue_number(ticket)
        closes = f"\n\nCloses #{number}" if number else ""
        body = f"Agent Factory ticket {ticket.id} (cycle {cycle}).\n\n{build}{closes}"
        pr = self.gh().ensure_draft_pr(ticket, f"{ticket.title} ({ticket.id})", body)
        store.update(ticket.id, pr=pr, head_sha=head)
        self.advance_to(store, ticket, "verify", note=f"build {cycle} ready at {head[:12]}")

    def tool_commits(self, store: Any, ticket: Any) -> bool:
        """Whether the runtime that just implemented (a group member may differ from [roles.implementer]) cannot
        commit by itself."""
        from agent_factory.runtimes import get_runtime

        done = [a for a in store.attempts(ticket.id) if a["role"] == "implementer" and a["outcome"] == "ok"]
        runtime = done[-1]["runtime"] if done else roles.role_settings(self.cfg, "implementer").runtime
        return bool(getattr(get_runtime(self.cfg, runtime), "tool_commits", False))

    def step_verify(self, store: Any, ticket: Any) -> None:
        cycle = max(1, int(ticket.cycle or 0))
        ok, _report = self.deps.verify.run_verify(self.cfg, ticket, cycle)
        tampered = gitguard.for_project(self.cfg).tampered
        if not ok and tampered:  # the branch is not to blame for what another agent may have changed
            store.event(ticket.id, "git.tampered", {"found_by": f"verify {cycle}", "changed": tampered})
            return self.hold(ticket, f"verify {cycle}: shared git state changed during this run")
        if ok:
            for hop in jev.upgrade(self.cfg, store, store.get(ticket.id)):  # routed tickets only (6.4)
                self.say(f"[{ticket.id}] JEV route upgraded {hop['from']} -> {hop['to']} ({hop['threshold']})")
            return self.advance_to(store, ticket, "review", note=f"verify {cycle} passed")
        self.back_to_implement(store, ticket, f"verify {cycle} failed (see verify-{cycle}.md)")

    def _review_one(self, ticket_id: str, role: str, cycle: int) -> tuple[str, str, str]:
        store = self.store()
        outcome, verdict = agent.run_role(self.cfg, store, store.get(ticket_id), role, cycle)
        return role, outcome, verdict

    @staticmethod
    def passed_reviews(store: Any, ticket: Any, cycle: int) -> set[str]:
        """Reviewers that already passed since the ticket last entered review in this cycle, under the same route: a
        budget hold or a group wait leaves the ticket in review, and the next build runs only the unfinished
        reviewers. A reroute changes the route hash, so every approval given under the old route is asked again."""
        entries = [e["id"] for e in store.events(ticket.id, "move") if e["data"].get("to") == "review"]
        since = entries[-1] if entries else 0
        route = (ticket.route or {}).get("sha256")
        return {
            role
            for event in store.events(ticket.id, "review.panel")
            if event["id"] > since and event["data"].get("cycle") == cycle and event["data"].get("route") == route
            for role, outcome, verdict in event["data"]["results"]
            if outcome == "ok" and verdict == "PASS"
        }

    def step_review(self, store: Any, ticket: Any) -> None:
        cycle = max(1, int(ticket.cycle or 0))
        if jev.enabled(self.cfg):
            panel = engine.review_panel(self.cfg, store, ticket, self.changed_paths(ticket))
        else:
            panel = jev.panel_for(self.cfg, ticket)
        if not panel:
            return self.needs_owner(store, ticket, f"no reviewers configured for risk {ticket.risk or 'medium'}")
        passed = self.passed_reviews(store, ticket, cycle)
        todo = [role for role in panel if role not in passed]
        if not todo:
            return self.advance_to(store, ticket, "signoff", note=f"review {cycle} passed: {', '.join(panel)}")
        with ThreadPoolExecutor(max_workers=len(todo), thread_name_prefix=f"forge-review-{ticket.id}") as pool:
            results = list(pool.map(lambda role: self._review_one(ticket.id, role, cycle), todo))
        route = (ticket.route or {}).get("sha256")
        store.event(ticket.id, "review.panel", {"cycle": cycle, "route": route, "results": [list(r) for r in results]})
        held = [verdict for _, outcome, verdict in results if outcome in HOLDS]
        failures = [
            f"{role} ({outcome}: {verdict})"
            for role, outcome, verdict in results
            if outcome not in ("ok", "wait", "budget", *HOLDS)
        ]
        if held:
            self.hold(ticket, held[0])  # the run starts no new attempts, whatever this ticket does next
        if failures:
            # a failed reviewer (a read-only violation above all) outranks a budget refusal of another reviewer
            return self.needs_owner(store, ticket, "review attempt failed: " + "; ".join(failures))
        # a requested change is honoured even while another reviewer is held by the budget or waits for its group:
        # those reviewers run again on the next cycle's review anyway
        changes = [role for role, outcome, verdict in results if outcome == "ok" and verdict == "CHANGES"]
        passes = passed | {role for role, outcome, verdict in results if outcome == "ok" and verdict == "PASS"}
        if changes and passes and self.decides_council() and cycle >= store.get(ticket.id).max_cycles:
            # a split panel at the cycle limit is a council trigger (7.4) when the rules say so
            split = engine.council_needed(self.cfg, store, ticket, self.changed_paths(ticket), review="split-at-limit")
            if split.value != "signer":
                if self.cfg.council is None:
                    reason = f"review split at the cycle limit; {self._no_council(ticket, split.value, split)}"
                    return self.needs_owner(store, ticket, reason)
                council_run.request(store, ticket, "split-at-limit", changes=changes)
                return self.advance_to(store, ticket, "signoff", note="council:review-split")
        if changes:
            return self.back_to_implement(store, ticket, f"review {cycle} requested changes: {', '.join(changes)}")
        if held:
            return None
        over = [f"{role}: {verdict}" for role, outcome, verdict in results if outcome == "budget"]
        if over:
            return self.needs_owner(store, ticket, over[0])
        waits = sorted(verdict for _, outcome, verdict in results if outcome == "wait")
        if waits:
            return self.wait_for_group(store, ticket, "review panel", waits[-1])
        self.advance_to(store, ticket, "signoff", note=f"review {cycle} passed: {', '.join(panel)}")

    def decides_council(self) -> bool:
        """`council-needed` is decided by JEV whenever JEV or a council is configured (6.9.3)."""
        return jev.enabled(self.cfg) or self.cfg.council is not None

    def step_signoff(self, store: Any, ticket: Any) -> None:
        """7.4: the signer, the council or both, by the `council-needed` decision, the council `mode`, the appeal
        flag and any pending council request (split panel at the cycle limit, or the owner's `forge council`). A
        sitting already started in this cycle resumes (or its recorded result applies again) with the request it
        was convened for."""
        cycle = max(1, int(ticket.cycle or 0))
        decided = None
        if self.decides_council():
            decided = engine.council_needed(self.cfg, store, ticket, self.changed_paths(ticket))
            mode = decided.value
        else:
            mode = jev.signoff_mode(ticket)
        if self.cfg.council is None:
            if mode != "signer":
                return self.needs_owner(store, ticket, self._no_council(ticket, mode, decided))
            return self.signoff_by_signer(store, ticket, cycle, mode)
        high = (ticket.risk or "") == "high"
        council_mode = self.cfg.council.mode
        why = (decided.rule_id if decided is not None and decided.rule_id else None) or f"route signoff {mode}"
        pending = council_run.pending_request(store, ticket.id)
        if mode == "signer+council":
            # both approvals are required whatever the mode or trigger: signer first, never appealed (7.2)
            signed = self.run_signer(store, ticket, cycle, mode)
            if signed is None:
                return None
            if signed != "APPROVE":
                return self.signer_escalated(store, ticket)
            trigger = pending["data"]["trigger"] if pending else why
            return self.sit(store, ticket, council_run.Request(trigger, "in-addition", spec_floor=False))
        if pending is not None:
            trigger = pending["data"]["trigger"]
            return self.sit(store, ticket, council_run.Request(trigger, council_mode, spec_floor=high))
        started = council_run.sitting_request(store, ticket.id, cycle)
        if started is not None:
            return self.sit(store, ticket, started)
        if mode == "council" and council_mode == "replace-signer":
            request = council_run.Request(why, council_mode, spec_floor=high, signer_fallback=True)
            return self.sit(store, ticket, request)
        signed = self.run_signer(store, ticket, cycle, mode)
        if signed is None:
            return None
        if mode == "council" and council_mode == "in-addition":
            if signed != "APPROVE":
                return self.signer_escalated(store, ticket)
            return self.sit(store, ticket, council_run.Request(why, council_mode, spec_floor=False))
        if signed == "APPROVE":
            return self.advance_to(store, ticket, "land", note="signed off", next_check_at=None)
        if mode == "council":  # after-signer: the council after an escalating signer is the mode itself
            return self.sit(store, ticket, council_run.Request(why, council_mode, spec_floor=high, appeal=True))
        appeal = engine.council_needed(self.cfg, store, ticket, self.changed_paths(ticket), signer_verdict="ESCALATE")
        if appeal.value == "signer":
            return self.signer_escalated(store, ticket)
        return self.sit(store, ticket, council_run.Request("appeal", council_mode, spec_floor=high, appeal=True))

    def run_signer(self, store: Any, ticket: Any, cycle: int, mode: str = "signer") -> str | None:
        """The signer's verdict: the one recorded since the ticket entered signoff, else a new signer step. None when
        the step already moved or parked the ticket (no independent signer, failure, wait). `mode` is how the ticket
        signs off (`council-needed`); with JEV on, a grouped signer's weight is the `signoff-weight` decision (W9)."""
        recorded = signoff.state(store, ticket.id)
        if recorded.verdict is not None and recorded.trigger is None:
            return recorded.verdict
        implementer = groups.actual_implementer(self.cfg, store, ticket) or groups.configured_implementer(self.cfg)
        try:
            signer_group = jev.route_group(self.cfg, ticket, "signer")
        except jev.MissingGroup as missing:
            self.needs_owner(store, ticket, f"signer: group {missing} named by the ticket's route is gone")
            return None
        if signer_group is not None:
            # the signer group picks a member that differs from the implementer that actually ran (design 5.5)
            diverse_from = implementer if (ticket.risk or "") == "high" else None
            outcome, verdict = self.run_grouped_signer(store, ticket, cycle, mode, diverse_from, recorded)
        else:
            settings = roles.signer_settings(self.cfg, ticket, implementer=implementer)
            if settings is None:
                reason = (
                    "high-risk ticket needs a signer on a different runtime or model than the implementer; "
                    "set [roles.signer] or [roles.signer.alternate]"
                )
                self.needs_owner(store, ticket, reason)
                return None
            outcome, verdict = agent.run_role(self.cfg, store, ticket, "signer", cycle, settings=settings)
        if outcome != "ok":
            self.failed_role(store, ticket, "signer", outcome, verdict)
            return None
        return verdict

    def run_grouped_signer(
        self, store: Any, ticket: Any, cycle: int, mode: str, diverse_from: Any, recorded: signoff.State
    ) -> tuple[str, str]:
        """W9: a low-risk ticket's signer runs at the `light` weight first; an invalid answer or an ESCALATE from it
        is checked once by the signer at the route weight, with the reason recorded before that signer runs."""
        route_weight = jev.task_weight(self.cfg, "signer", store.get(ticket.id))
        if recorded.trigger is not None:  # a light signer already answered: the escalation it owes runs now
            signoff.escalate(store, ticket, recorded.trigger, route_weight)
        elif not recorded.escalated and jev.enabled(self.cfg):
            weight = signoff.choose(self.cfg, store, ticket, mode, route_weight)
            if weight != route_weight:
                outcome, verdict = agent.run_role(
                    self.cfg, store, store.get(ticket.id), "signer", cycle, implementer=diverse_from, weight=weight
                )
                why = signoff.trigger(outcome, verdict)
                if why is None:
                    return outcome, verdict
                self.say(f"[{ticket.id}] light signer {why}; signing again at the {route_weight} weight")
                signoff.escalate(store, ticket, why, route_weight, verdict)
        return agent.run_role(
            self.cfg, store, store.get(ticket.id), "signer", cycle, implementer=diverse_from, weight=route_weight
        )

    def signer_reason(self, store: Any, ticket: Any) -> str:
        text = self.artifact(store, ticket, "signoff.md")
        reason = next((ln.strip() for ln in text.splitlines() if ln.strip().startswith("Reason:")), "")
        return reason or text.split("\n", 2)[-1].strip()[:500]

    def signer_escalated(self, store: Any, ticket: Any) -> None:
        return self.needs_owner(store, ticket, f"signer escalated: {self.signer_reason(store, ticket)}")

    def signoff_by_signer(self, store: Any, ticket: Any, cycle: int, mode: str = "signer") -> None:
        signed = self.run_signer(store, ticket, cycle, mode)
        if signed is None:
            return None
        if signed == "APPROVE":
            return self.advance_to(store, ticket, "land", note="signed off", next_check_at=None)
        return self.signer_escalated(store, ticket)

    def mirror_council(self, store: Any, ticket: Any) -> None:
        """9.5: queue a decided council for the Mahmoud OS mirror (write-only, delivered by the next connector
        pass); every seat's last-round ballot, with the member's runtime:model[:profile] and the ballot text."""
        if self.connector is None:
            return
        event = store.last_event(ticket.id, "council.result")
        data = (event or {}).get("data") or {}
        if data.get("status") != council_run.DECIDED:
            return
        sitting = council_run.Sitting(int(data["cycle"]), int(data.get("sitting", 1)))
        latest: dict[str, dict[str, Any]] = {}
        for row in store.council_seats(ticket.id):
            number, seat = council_run.split_seat(row["seat"])
            if row["cycle"] == sitting.cycle and number == sitting.number:
                if seat not in latest or row["round"] >= latest[seat]["round"]:
                    latest[seat] = row
        folder = Path(store.artifact_dir(ticket.id))
        ballots = []
        for seat, row in latest.items():
            name = f"{sitting.prefix}{'r2-' if row['round'] == 2 else ''}{seat}"
            path = folder / roles.artifact_name("council", sitting.cycle, seat=name)
            ballots.append(
                Ballot(
                    seat=seat,
                    persona=row["persona"],
                    verdict=row["verdict"] or "ABSENT",
                    scope=tuple(filter(None, (row.get("scope") or "").split(","))),
                    advisory=bool(row["advisory"]),
                    member=":".join(filter(None, (row.get("runtime"), row.get("model"), row.get("profile")))),
                    text=path.read_text(encoding="utf-8") if path.is_file() else "",
                )
            )
        outcome = CouncilOutcome(
            str(data.get("outcome")), dict(data.get("tally") or {}), tuple(data.get("dissent") or ())
        )
        key = f"{sitting.tag}-e{event['id']}"
        self.connector_pass(
            "council-mirror", lambda: self.connector.mirror_council(store, ticket, outcome, ballots, key)
        )

    def sit(self, store: Any, ticket: Any, request: Any) -> None:
        """Convene (or resume) the council and apply its outcome through the existing transitions (7.4, 7.5)."""
        result = council_run.convene(self.cfg, self.store, ticket, request, self.changed_paths(ticket))
        appeal = request.appeal
        before = f"signer ESCALATE ({self.signer_reason(store, ticket)}); " if appeal else ""
        if result.status == "wait":
            return self.wait_for_group(store, ticket, "council", result.until or "")
        if result.status == "hold":
            return self.hold(ticket, result.reason)
        if result.status == "unaffordable" and request.signer_fallback and self.cfg.council.on_unaffordable == "signer":
            self.say(f"[{ticket.id}] council unaffordable ({result.reason}); the signer runs instead")
            return self.signoff_by_signer(store, ticket, max(1, int(ticket.cycle or 0)), "council")
        if result.status in (council_run.NOT_CONVENED, "unaffordable"):
            what = "appeal not convened" if appeal else "council not convened"
            return self.needs_owner(store, ticket, f"{before}{what}: {result.reason}")
        if result.status == "violation":
            return self.needs_owner(store, ticket, f"{before}council seat attempt failed (violation): {result.reason}")
        if result.fresh:
            self.mirror_council(store, ticket)
        if result.fresh and result.dissent and self.cfg.council.post_dissent and ticket.pr:
            try:
                self.gh().comment(int(ticket.pr), result.dissent)
            except Exception as exc:  # noqa: BLE001 - a comment is informational; the outcome stands
                store.event(ticket.id, "notify.failed", {"error": f"council dissent: {exc}"})
        summary = f"council {result.outcome}: {result.reason} ({result.tally_line})"
        if result.outcome == "APPROVE":
            return self.advance_to(
                store, ticket, "land", note=f"council approved ({request.trigger})", next_check_at=None
            )
        if result.outcome == "CHANGES" or (result.outcome == "TIE" and self.cfg.council.tie == "changes"):
            return self.back_to_implement(store, ticket, f"{before}{summary}")
        return self.needs_owner(store, ticket, f"{before}{summary}")

    @staticmethod
    def _no_council(ticket: Any, mode: str, council: Any = None) -> str:
        if council is not None and council.rule_id:
            why = f"JEV rule {council.rule_id}"
        else:
            why = f"route {(getattr(ticket, 'route', None) or {}).get('template', '?')}"
        return (
            f"{why} requires {mode} signoff and no [council] table is configured;"
            " add one, or review the change and land it yourself, or send feedback"
        )

    def step_land(self, store: Any, ticket: Any) -> None:
        """try_land checks every landing condition on the PR's current head and applies the outcome itself:
        landed, wait (stays in land with next_check_at), back to implement, or needs-owner."""
        with self._repo_lock:
            result = self.deps.land.try_land(self.cfg, store, self.gh(), ticket)
        current = store.get(ticket.id)
        if current.phase == "needs-owner":
            self.notify(current, f"Agent Factory needs an owner decision on {ticket.id}: {current.note}")
        if current.phase == "land":
            self.say(f"[{ticket.id}] land: {result} ({current.note}); next check {current.next_check_at}")
        else:
            self.say(f"[{ticket.id}] land -> {current.phase}: {current.note}")


def run(
    cfg: Any,
    once: bool = False,
    ticket: str | None = None,
    concurrency: int | None = None,
    wait: bool = False,
) -> int:
    """Entry point for `forge run`. Returns the process exit code."""
    try:
        deps = _deps()
    except ImportError as exc:
        print(f"forge run: installation incomplete: {exc}")
        return EXIT_ENV
    return Orchestrator(cfg, deps, concurrency or cfg.concurrency or 1, ticket, wait_land=wait).run(once)


def register(subparsers: Any) -> None:
    """Register `forge run` with the CLI skeleton owned by cli.py."""
    parser = subparsers.add_parser("run", help="advance tickets through the pipeline")
    parser.add_argument("--ticket", help="only advance this ticket: an id (T3 or 3) or a GitHub issue (#12)")
    parser.add_argument("--once", action="store_true", help="advance each ticket by at most one step, then exit")
    parser.add_argument("--concurrency", type=int, help="tickets advanced in parallel (default from config)")
    parser.add_argument(
        "--wait",
        action="store_true",
        help="keep running while landing re-checks are scheduled (sleeps until next_check_at; no busy loop)",
    )
    parser.set_defaults(func=_cli_handler)


def _cli_handler(args: Any) -> int:
    from agent_factory.config import ConfigError, load_config

    root = getattr(args, "project_root", None) or getattr(args, "project", None) or Path.cwd()
    try:
        cfg = load_config(Path(root))
    except ConfigError as exc:
        print(f"forge run: {exc}")
        return EXIT_ENV
    return run(cfg, once=args.once, ticket=args.ticket, concurrency=args.concurrency, wait=args.wait)

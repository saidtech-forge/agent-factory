# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The `forge run` loop (SPEC section 8).

One iteration: pull new work, then advance every actionable ticket by exactly one step, up to K tickets at a time;
reviewers of one ticket run in parallel. Waiting tickets (needs-input, needs-owner, land with a future next_check_at)
are skipped, never polled in a busy loop. Exit codes: 0 nothing left, 3 only waiting work left, 1 errors,
2 environment/config problems (lock held elsewhere, doctor failed).
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_factory import agent, roles

EXIT_DONE, EXIT_ERROR, EXIT_ENV, EXIT_WAITING = 0, 1, 2, 3
ACTIVE_PHASES = ("triage", "plan", "implement", "verify", "review", "signoff", "land")
TERMINAL_PHASES = ("landed", "declined")
HEARTBEAT_SECONDS = 20.0
LAND_RECHECK_SECONDS = 300


def _deps() -> SimpleNamespace:
    """Collaborators owned by other modules (Appendix A). Imported lazily so this module loads on its own."""
    from agent_factory import doctor, gitops, land, sources, state, verify
    from agent_factory.github import GitHub

    return SimpleNamespace(Store=state.Store, GitHub=GitHub, gitops=gitops, verify=verify, land=land,
                           doctor=doctor, sources=sources)


def now_utc() -> datetime:
    return datetime.now(UTC)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, timeout=120, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", errors="replace").strip()


class Orchestrator:
    def __init__(self, cfg: Any, deps: SimpleNamespace, concurrency: int, only_ticket: str | None):
        self.cfg = cfg
        self.deps = deps
        self.concurrency = max(1, concurrency)
        self.only_ticket = only_ticket
        self.stop = threading.Event()
        self.errors = 0
        self.failed: set[str] = set()
        self._local = threading.local()
        self._lock = threading.Lock()
        # Worktree creation, pushes and landing touch the shared .git (config, remote refs); git does not
        # serialise those across processes, so tickets take turns for them.
        self._repo_lock = threading.Lock()
        self.main_store: Any = None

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
        restore = self._install_signal_handlers()
        try:
            if self.deps.doctor.doctor(self.cfg, run_checks=False) != 0:
                self.say("forge run: doctor preflight failed; fix the environment and retry")
                return EXIT_ENV
            while not self.stop.is_set():
                self.pull_sources()
                actionable = self.actionable()
                if not actionable:
                    break
                self.advance_all(actionable)
                self.main_store.heartbeat()
                if once:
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

    def pull_sources(self) -> None:
        if "github" not in (self.cfg.sources or {}):
            return
        try:
            self.deps.sources.sync_github(self.cfg, self.main_store, self.gh())
        except Exception as exc:  # noqa: BLE001 - a source outage must not stop work already queued
            self.errors += 1
            self.say(f"forge run: syncing GitHub issues failed: {exc}")

    def tickets(self, phases) -> list[Any]:
        found = self.main_store.list(phases)
        return [t for t in found if self.only_ticket is None or str(t.id) == str(self.only_ticket)]

    def actionable(self) -> list[str]:
        due = []
        moment = now_utc()
        for ticket in self.tickets(ACTIVE_PHASES):
            if ticket.id in self.failed:
                continue
            if ticket.phase == "land" and (parse_time(ticket.next_check_at) or moment) > moment:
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
        except Exception as exc:  # noqa: BLE001 - one broken ticket must not take the others down
            with self._lock:
                self.errors += 1
                self.failed.add(ticket_id)
            store.event(ticket_id, "step.error", {"phase": ticket.phase, "error": f"{type(exc).__name__}: {exc}"})
            self.say(f"[{ticket_id}] {ticket.phase}: error: {exc}")

    # -- transitions shared by several steps ---------------------------------------------------------------------

    def needs_owner(self, store: Any, ticket: Any, reason: str) -> None:
        store.move(ticket.id, "needs-owner", note=reason)
        self.notify(ticket, f"Agent Factory needs an owner decision on {ticket.id}: {reason}")
        self.say(f"[{ticket.id}] {ticket.phase} -> needs-owner: {reason}")

    def back_to_implement(self, store: Any, ticket: Any, reason: str) -> None:
        next_cycle = int(ticket.cycle or 0) + 1
        if next_cycle > int(ticket.max_cycles):
            self.needs_owner(store, ticket, f"cycle limit {ticket.max_cycles} reached; last failure: {reason}")
            return
        store.move(ticket.id, "implement", note=reason, cycle=next_cycle)
        self.say(f"[{ticket.id}] {ticket.phase} -> implement (cycle {next_cycle}): {reason}")

    def advance_to(self, store: Any, ticket: Any, phase: str, note: str = "", **fields: Any) -> None:
        store.move(ticket.id, phase, note=note, **fields)
        self.say(f"[{ticket.id}] {ticket.phase} -> {phase}")

    def notify(self, ticket: Any, body: str) -> None:
        if ticket.source != "github":
            return
        number = re.search(r"\d+", str(ticket.source_ref))
        if not number:
            return
        try:
            self.gh().comment(int(number.group()), body)
        except Exception as exc:  # noqa: BLE001 - a failed comment must not lose the state change
            self.store().event(ticket.id, "notify.failed", {"error": str(exc)})

    def artifact(self, store: Any, ticket: Any, name: str) -> str:
        path = Path(store.artifact_dir(ticket.id)) / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def failed_role(self, store: Any, ticket: Any, role: str, outcome: str, detail: str) -> None:
        self.needs_owner(store, ticket, f"{role} attempt failed ({outcome}): {detail}")

    # -- one step per phase --------------------------------------------------------------------------------------

    def step_triage(self, store: Any, ticket: Any) -> None:
        outcome, verdict = agent.run_role(self.cfg, store, ticket, "triager", int(ticket.cycle or 0))
        if outcome != "ok":
            return self.failed_role(store, ticket, "triager", outcome, verdict)
        text = self.artifact(store, ticket, "triage.md")
        if verdict == "ACCEPT":
            risk, surfaces = roles.triage_fields(text)
            store.update(ticket.id, risk=risk, surfaces=surfaces)
            return self.advance_to(store, ticket, "plan", note=f"accepted, risk {risk}")
        self.notify(ticket, text)
        target = "needs-input" if verdict == "ASK" else "declined"
        self.advance_to(store, ticket, target, note=f"triage {verdict.lower()}")

    def step_plan(self, store: Any, ticket: Any) -> None:
        outcome, verdict = agent.run_role(self.cfg, store, ticket, "planner", int(ticket.cycle or 0))
        if outcome != "ok":
            return self.failed_role(store, ticket, "planner", outcome, verdict)
        if verdict == "ASK":
            self.notify(ticket, self.artifact(store, ticket, "plan.md"))
            return self.advance_to(store, ticket, "needs-input", note="planner asked questions")
        self.advance_to(store, ticket, "implement", note="planned", cycle=max(1, int(ticket.cycle or 0)))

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
        if _git(worktree, "status", "--porcelain"):
            return self.needs_owner(store, ticket, "implementer reported READY but left uncommitted changes")
        if _git(worktree, "rev-list", "--count", f"origin/{self.cfg.base_branch}..HEAD") == "0":
            return self.needs_owner(store, ticket, "implementer reported READY without any commit")
        with self._repo_lock:
            self.deps.gitops.push_branch(self.cfg, ticket)
        head = _git(worktree, "rev-parse", "HEAD")
        number = re.search(r"\d+", str(ticket.source_ref)) if ticket.source == "github" else None
        closes = f"\n\nCloses #{number.group()}" if number else ""
        body = f"Agent Factory ticket {ticket.id} (cycle {cycle}).\n\n{build}{closes}"
        pr = self.gh().ensure_draft_pr(ticket, f"{ticket.title} ({ticket.id})", body)
        store.update(ticket.id, pr=pr, head_sha=head)
        self.advance_to(store, ticket, "verify", note=f"build {cycle} ready at {head[:12]}")

    def step_verify(self, store: Any, ticket: Any) -> None:
        cycle = max(1, int(ticket.cycle or 0))
        ok, _report = self.deps.verify.run_verify(self.cfg, ticket, cycle)
        if ok:
            return self.advance_to(store, ticket, "review", note=f"verify {cycle} passed")
        self.back_to_implement(store, ticket, f"verify {cycle} failed (see verify-{cycle}.md)")

    def _review_one(self, ticket_id: str, role: str, cycle: int) -> tuple[str, str, str]:
        store = self.store()
        outcome, verdict = agent.run_role(self.cfg, store, store.get(ticket_id), role, cycle)
        return role, outcome, verdict

    def step_review(self, store: Any, ticket: Any) -> None:
        cycle = max(1, int(ticket.cycle or 0))
        panel = roles.panel_for(self.cfg, ticket)
        with ThreadPoolExecutor(max_workers=len(panel), thread_name_prefix=f"forge-review-{ticket.id}") as pool:
            results = list(pool.map(lambda role: self._review_one(ticket.id, role, cycle), panel))
        store.event(ticket.id, "review.panel", {"cycle": cycle, "results": [list(r) for r in results]})
        failures = [f"{role} ({outcome}: {verdict})" for role, outcome, verdict in results if outcome != "ok"]
        if failures:
            return self.needs_owner(store, ticket, "review attempt failed: " + "; ".join(failures))
        changes = [role for role, _, verdict in results if verdict == "CHANGES"]
        if changes:
            return self.back_to_implement(store, ticket, f"review {cycle} requested changes: {', '.join(changes)}")
        self.advance_to(store, ticket, "signoff", note=f"review {cycle} passed: {', '.join(panel)}")

    def step_signoff(self, store: Any, ticket: Any) -> None:
        cycle = max(1, int(ticket.cycle or 0))
        settings = roles.signer_settings(self.cfg, ticket)
        if settings is None:
            reason = ("high-risk ticket needs a signer on a different runtime or model than the implementer; "
                      "set [roles.signer] or [roles.signer.alternate]")
            return self.needs_owner(store, ticket, reason)
        outcome, verdict = agent.run_role(self.cfg, store, ticket, "signer", cycle, settings=settings)
        if outcome != "ok":
            return self.failed_role(store, ticket, "signer", outcome, verdict)
        if verdict == "ESCALATE":
            summary = self.artifact(store, ticket, "signoff.md").split("\n", 2)[-1].strip()[:500]
            return self.needs_owner(store, ticket, f"signer escalated: {summary}")
        self.advance_to(store, ticket, "land", note="signed off", next_check_at=None)

    def step_land(self, store: Any, ticket: Any) -> None:
        with self._repo_lock:
            result = self.deps.land.try_land(self.cfg, store, self.gh(), ticket)
        current = store.get(ticket.id)
        if current.phase != "land":
            self.say(f"[{ticket.id}] land -> {current.phase}")
            return
        if result == "landed":
            return self.advance_to(store, current, "landed", note="merged")
        if result == "back-to-implement":
            return self.back_to_implement(store, current, "landing checks failed (see land.md)")
        if result == "needs-owner":
            return self.needs_owner(store, current, "landing needs a human (see land.md)")
        if result != "wait":
            raise ValueError(f"try_land returned unexpected result {result!r}")
        moment = now_utc()
        entered = parse_time(current.phase_entered_at) or moment
        if moment - entered >= timedelta(minutes=int(self.cfg.land_wait_minutes)):
            return self.needs_owner(store, current, f"landing conditions still pending after "
                                                    f"{self.cfg.land_wait_minutes} minutes")
        scheduled = parse_time(current.next_check_at)
        if scheduled is None or scheduled <= moment:
            store.update(ticket.id, next_check_at=iso(moment + timedelta(seconds=LAND_RECHECK_SECONDS)))
        self.say(f"[{ticket.id}] land: waiting for checks")


def run(cfg: Any, once: bool = False, ticket: str | None = None, concurrency: int | None = None) -> int:
    """Entry point for `forge run`. Returns the process exit code."""
    try:
        deps = _deps()
    except ImportError as exc:
        print(f"forge run: installation incomplete: {exc}")
        return EXIT_ENV
    return Orchestrator(cfg, deps, concurrency or cfg.concurrency or 1, ticket).run(once)


def register(subparsers: Any) -> None:
    """Register `forge run` with the CLI skeleton owned by cli.py."""
    parser = subparsers.add_parser("run", help="advance tickets through the pipeline")
    parser.add_argument("--ticket", help="only advance this ticket")
    parser.add_argument("--once", action="store_true", help="advance each ticket by at most one step, then exit")
    parser.add_argument("--concurrency", type=int, help="tickets advanced in parallel (default from config)")
    parser.set_defaults(handler=_cli_handler, func=_cli_handler)


def _cli_handler(args: Any) -> int:
    from agent_factory.config import ConfigError, load_config

    try:
        cfg = load_config(Path(getattr(args, "project", None) or Path.cwd()))
    except ConfigError as exc:
        print(f"forge run: {exc}")
        return EXIT_ENV
    return run(cfg, once=args.once, ticket=args.ticket, concurrency=args.concurrency)

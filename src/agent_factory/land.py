# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Landing: merge a ticket's PR only when every landing condition holds on the PR's current head.

Outcomes: "landed", "wait" (stay in `land` with `next_check_at`), "back-to-implement" or "needs-owner".
`try_land` applies the outcome to the store itself and writes `land.md`.

Re-checks back off (context economy P1.6): the n-th WAIT on the same head schedules the next check after
`[land] poll_seconds * 2**n`, capped at `poll_max_seconds` (30 s -> 5 min by default). A new head starts at
`poll_seconds` again. With `watch_seconds > 0` pending checks are first watched with `gh pr checks --watch` for at
most that long (never past the wait deadline); the landing decision is still taken from a fresh `checks()` query.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from agent_factory.github import GitHub, GitHubError, gh_binary
from agent_factory.gitops import (
    GitError,
    ensure_worktree,
    git,
    head_sha,
    leftover_event,
    push_branch,
    remove_worktree,
    sync_with_base,
)
from agent_factory.state import Store, Ticket, artifact_path, from_iso, to_iso, utcnow
from agent_factory.verify import run_verify

if TYPE_CHECKING:
    from agent_factory.config import Config


def poll_delay(cfg: Config, waits: int) -> timedelta:
    """Delay before the next landing check after `waits` earlier WAITs on the same head."""
    first, cap = cfg.land_poll_seconds, cfg.land_poll_max_seconds
    return timedelta(seconds=min(cap, first * 2 ** min(waits, 16)))


class _Lander:
    def __init__(self, cfg: Config, store: Store, gh: GitHub, ticket: Ticket, now: datetime | None) -> None:
        self.cfg, self.store, self.gh, self.ticket = cfg, store, gh, ticket
        self.fixed_now = now  # an injected clock (tests) stays fixed; otherwise every decision reads the time anew
        self.now = now or utcnow()

    def clock(self) -> datetime:
        """The current time: syncing, verifying and watching take minutes, so deadlines and the next check are
        computed from the time they are decided, not from the start of the landing check."""
        return self.fixed_now or utcnow()

    def report(self, verdict: str, reasons: list[str], **extra: object) -> None:
        out_dir = artifact_path(self.cfg.project_root, self.ticket.id)
        out_dir.mkdir(parents=True, exist_ok=True)
        head = self.ticket.head_sha or "unknown"
        body = [
            f"VERDICT: {verdict}",
            "",
            f"Landing check for {self.ticket.id} (PR #{self.ticket.pr}, head {head}) at {to_iso(self.now)}.",
            *(f"- {reason}" for reason in reasons),
        ]
        (out_dir / "land.md").write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
        self.store.event(self.ticket.id, "land", {"verdict": verdict, "reasons": reasons, "head": head, **extra})

    def landed(self, reasons: list[str]) -> str:
        self.report("LANDED", reasons)
        self.store.move(self.ticket.id, "landed", "; ".join(reasons))
        leftover = remove_worktree(self.cfg, self.ticket)
        if leftover:
            self.store.event(self.ticket.id, "worktree.leftover", leftover_event(self.ticket.worktree, leftover))
        return "landed"

    def escalate(self, reasons: list[str], verdict: str = "NEEDS-OWNER") -> str:
        self.report(verdict, reasons)
        self.store.move(self.ticket.id, "needs-owner", "; ".join(reasons))
        return "needs-owner"

    def back_to_implement(self, reasons: list[str]) -> str:
        self.report("BACK-TO-IMPLEMENT", reasons)
        moved = self.store.move(self.ticket.id, "implement", "Landing blocked: " + "; ".join(reasons))
        return "back-to-implement" if moved.phase == "implement" else "needs-owner"

    def wait(self, reasons: list[str]) -> str:
        deadline, now = self.deadline(), self.clock()
        if now >= deadline:
            return self.escalate(
                [f"still waiting after {self.cfg.land_wait_minutes} minutes", *reasons], verdict="ESCALATE"
            )
        next_check = min(now + poll_delay(self.cfg, self.waits_on_head()), deadline)
        delay = round((next_check - now).total_seconds())
        self.report("WAIT", [*reasons, f"next check at {to_iso(next_check)}"], next_check_s=delay)
        self.store.update(self.ticket.id, next_check_at=to_iso(next_check), note="Waiting: " + "; ".join(reasons))
        return "wait"

    def deadline(self) -> datetime:
        return from_iso(self.ticket.phase_entered_at) + timedelta(minutes=self.cfg.land_wait_minutes)

    def waits_on_head(self) -> int:
        """WAITs reported on the ticket's current head since it last entered `land` (the backoff exponent)."""
        events = self.store.events(self.ticket.id)
        entered = max((i for i, e in enumerate(events) if e["kind"] == "move"), default=-1)
        head = self.ticket.head_sha or "unknown"
        return sum(
            e["kind"] == "land" and e["data"].get("verdict") == "WAIT" and e["data"].get("head") == head
            for e in events[entered + 1 :]
        )

    def watched(self, head: str) -> bool:
        """Block on `gh pr checks --watch` (P1.6, opt-in) for at most `watch_seconds`, never past the deadline.
        True when a watch ran: the caller then queries the checks again, whether or not gh returned in time."""
        limit = min(self.cfg.land_watch_seconds, (self.deadline() - self.clock()).total_seconds())
        if limit < 1 or not shutil.which(gh_binary()):
            return False
        finished = self.gh.watch_checks(self.ticket.pr, limit)
        self.store.event(self.ticket.id, "land.watch", {"head": head, "seconds": round(limit), "finished": finished})
        return True

    def verified(self, head: str) -> bool:
        return any(
            e["data"].get("head") == head and e["data"].get("ok")
            for e in self.store.events(self.ticket.id, "land-verify")
        )

    def run(self) -> str:
        ticket, gh, cfg = self.ticket, self.gh, self.cfg
        if ticket.pr is None:
            return self.escalate(["no pull request is recorded for this ticket"])
        try:
            info = gh.pr_info(ticket.pr)
        except GitHubError as exc:
            return self.wait([f"could not read the pull request: {exc}"])
        if info["state"] == "MERGED":
            return self.landed([f"PR #{ticket.pr} is already merged"])
        if info["state"] != "OPEN":
            return self.escalate([f"PR #{ticket.pr} is {info['state'].lower()}"])

        # 1. sync with base by a normal merge, then verify again (cached per verified head)
        worktree = ensure_worktree(cfg, ticket)
        ok, output = sync_with_base(cfg, ticket)
        if not ok:
            return self.back_to_implement(
                [f"merging origin/{cfg.base_branch} conflicts; resolve with a normal merge", output.strip()[-1500:]]
            )
        head = head_sha(worktree)
        # A cached verify result only covers committed work: edits made since (e.g. while waiting) re-run it.
        dirty = git(worktree, "status", "--porcelain", "--untracked-files=all").stdout.strip()
        if dirty or not self.verified(head):
            passed, report = run_verify(cfg, ticket, ticket.cycle, after_sync=True)
            self.store.event(ticket.id, "land-verify", {"head": head, "ok": passed, "report": report.name})
            if not passed:
                return self.back_to_implement([f"verify failed after syncing with the base; see {report.name}"])
        if ticket.head_sha != head:
            self.ticket = ticket = self.store.update(ticket.id, head_sha=head)
        if info["headRefOid"] != head:
            try:
                push_branch(cfg, ticket)
            except GitError as exc:
                return self.escalate([f"pushing {ticket.branch} was rejected: {exc}"])
            return self.wait([f"pushed {head[:12]}; waiting for checks on the new head"])

        # 2-4. checks, review threads, external review bot, all on the current head
        back, waiting = [], []
        try:
            if cfg.review_bot:
                gh.request_review_bot(ticket.pr, head)
            checks = gh.checks(ticket.pr)
            if checks["state"] == "pending" and self.watched(head):
                checks = gh.checks(ticket.pr)
            if checks["state"] == "failure":
                back.append(f"failing checks: {', '.join(checks['failing'])}")
            elif checks["state"] == "pending":
                waiting.append("checks are pending")
            if cfg.review_bot:
                verdict = gh.review_bot_verdict(ticket.pr, head)
                if verdict == "findings":
                    back.append(f"{cfg.review_bot['login']} reported findings on {head[:12]}")
                elif verdict == "pending":
                    waiting.append(f"waiting for {cfg.review_bot['login']} to review {head[:12]}")
            threads = gh.unresolved_threads(ticket.pr)
            if threads:
                waiting.append(f"{threads} unresolved review thread(s)")
        except GitHubError as exc:
            waiting.append(f"GitHub query failed: {exc}")
        if back:
            return self.back_to_implement(back)
        if waiting:
            return self.wait(waiting)

        # 5. merge, or hand over to a human
        try:
            if info.get("isDraft"):
                gh.mark_ready(ticket.pr)
            if not cfg.land_auto:
                return self.escalate(
                    [
                        f"all landing conditions hold on {head[:12]}; PR #{ticket.pr} is ready for a"
                        " human merge (land.auto = false)"
                    ],
                    verdict="READY",
                )
            gh.merge(ticket.pr, head)
        except GitHubError as exc:
            try:
                moved = gh.pr_head(ticket.pr) != head
            except GitHubError:
                moved = False
            if moved:
                return self.wait([f"the PR head moved away from {head[:12]} before merging"])
            return self.escalate([f"merge failed: {exc}"])
        # A protected base may route the merge through a merge queue: only a MERGED PR counts as landed.
        try:
            state = gh.pr_info(ticket.pr)["state"]
        except GitHubError as exc:
            return self.wait([f"merge requested at {head[:12]}; could not confirm it: {exc}"])
        if state != "MERGED":
            return self.wait([f"merge of {head[:12]} accepted but PR #{ticket.pr} is {state.lower()} (merge queue?)"])
        return self.landed([f"merged PR #{ticket.pr} at {head[:12]} with a merge commit"])


def try_land(cfg: Config, store: Store, gh: GitHub, ticket: Ticket, *, now: datetime | None = None) -> str:
    current = store.get(ticket.id)
    if current.phase != "land":
        raise ValueError(f"{current.id} is in {current.phase}, not land")
    return _Lander(cfg, store, gh, current, now).run()

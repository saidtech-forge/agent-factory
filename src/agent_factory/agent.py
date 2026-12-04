# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Run one role for one ticket: build the prompt, invoke the runtime, enforce read-only, validate, write artifact.

Outcomes: ok | invalid | violation | timeout | refused, and for agent groups also wait | no-member. A malformed
artifact (or a failed process) and a timeout are each retried once; a read-only violation is never retried because the
checkout is no longer trustworthy. An infrastructure failure of a group member (attempt outcome `infra`) moves to the
next member. Every attempt is preflighted first (`agent_factory.preflight`, context economy P1.1): a refusal starts
no attempt; a runtime refusal counts as that member's infra failure, any other one ends the step as `refused`.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

from agent_factory import envlist, gitguard, gitops, preflight, roles
from agent_factory.ext import budget, engine, groups, jev
from agent_factory.ext import skills as skill_search
from agent_factory.ext.protocols import Member, SkillRecord
from agent_factory.runtimes import READ_ONLY, WRITE, get_runtime
from agent_factory.state import from_iso, to_iso, utcnow

MAX_ATTEMPTS = 2
# E-1: shared git state changed while agents ran (gitguard): the ticket stays where it is, the run starts nothing new
GIT_HOLD = "git-hold"
SINGLE_CALL = ("router",)  # a JEV fallback or classifier call: one invocation, no next group member (6.9.4)


def _cwd_for(cfg: Any, ticket: Any) -> Path:
    worktree = Path(ticket.worktree) if getattr(ticket, "worktree", None) else None
    if worktree is not None and worktree.is_dir():
        return worktree
    return Path(cfg.project_root)


def snapshots(paths: list[Path]) -> dict[str, str]:
    from agent_factory import gitops

    # Parallel reviewers snapshot the same worktree; without this, `git status` takes index.lock opportunistically
    # and a concurrent snapshot can fail or differ spuriously.
    os.environ.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return {str(p): gitops.snapshot(p) for p in paths}


def changed_since(before: dict[str, str], paths: list[Path]) -> list[str]:
    """The watched checkouts whose snapshot differs from `before`: the read-only guard of a call (`_attempt_slot`
    here, and the A/B harness in `ext/prompt_ab.py`)."""
    return [p for p, snap in snapshots(paths).items() if before[p] != snap]


def write_artifact(store: Any, ticket_id: str, name: str, text: str) -> Path:
    path = Path(store.artifact_dir(ticket_id)) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").strip() + "\n", encoding="utf-8", newline="\n")
    return path


def run_role(
    cfg: Any,
    store: Any,
    ticket: Any,
    role: str,
    cycle: int,
    settings: roles.RoleSettings | None = None,
    *,
    member: Member | None = None,
    skills: Sequence[SkillRecord] | None = None,
    implementer: groups.Identity | None = None,
    weight: str | None = None,
    seat: str | None = None,
    verdict_context: Mapping[str, Any] | None = None,
    data_sections: Sequence[tuple[str, str]] = (),
    extra_prompt: str | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    group: groups.GroupSettings | None = None,
    persona: str | None = None,
    skill_query: str | None = None,
) -> tuple[str, str]:
    """Return (outcome, verdict). On failure the second element carries the reason instead of a verdict.

    A role assigned to an agent group (`[roles.<role>] group`) picks a member per attempt (design 5.3). A member that
    fails for an infrastructure reason (rate limit, credit, auth, missing binary) is cooled down and the next healthy
    member runs the same step without using up a validity retry. When no member can run, the outcome is `wait` (the
    detail is the ISO time of the earliest cooldown end) or `no-member` (the detail says why). `implementer` asks for
    a member that differs from it by the group's `diversity` (high-risk signer, 5.5); `weight` overrides the role's
    task weight.

    `member` runs the role on one given member, and an explicit `settings` on that runtime, both without fallback.
    `skills=None` lets skill search (design 8) select the step's skills; a sequence delivers exactly those records
    (empty: none). A `council` role needs its `seat` id (`<persona>` or `advisory<k>-<persona>`): it names the ballot
    artifact, and the ballot must carry that seat's persona; a `skill-ranker` may name the role it ranks for as
    `seat`. `verdict_context` narrows what an extension role may answer; `data_sections` adds fenced data to the
    prompt.

    A routed ticket (JEV, design 6.4) takes the role's group and task weight from its route snapshot. When budgets
    are enforced (6.7) every attempt is preflighted first: a ticket limit returns `budget` (the ticket goes to
    needs-owner), a run or daily limit `budget-hold` (no new attempts this run). Shared git state that changed while
    agents ran gives `git-hold` (no new attempts this run either), or `violation` when this attempt alone could have
    changed it. `extra_prompt` adds a tool-written
    section to the prompt; `max_attempts` = 1 means no validity retry.

    A council seat passes its own `group` (the seat's tier-eligible members, in order: an infra failure falls back
    to the next one), its `persona` section (instructions placed after the role template, before the skills and
    the data blocks) and `skill_query` (the persona's name and mandate, added to the skill query).
    """
    if role == "council" and not seat:
        raise ValueError("a council seat needs its seat id (seat=<persona> or seat=advisory<k>-<persona>)")
    if skills is None:
        rerank = _reranker(cfg, store, ticket, role, cycle, seat)
        selection = skill_search.select(
            cfg,
            store,
            ticket,
            role,
            cycle,
            seat=seat,
            limit=jev.skills_limit(ticket),
            rerank=rerank,
            query_extra=skill_query or "",
        )
        if selection is not None and jev.enabled(cfg):
            _record_skills(store, ticket, role, cycle, seat, selection)
    else:
        selection = skill_search.selection_from_records(cfg, role, cycle, skills)
    extra = {
        "verdict_context": verdict_context,
        "data_sections": tuple(data_sections),
        "selection": selection,
        "extra_prompt": extra_prompt,
        "max_attempts": max(1, min(max_attempts, MAX_ATTEMPTS)),
        "persona": persona,
    }
    try:
        if group is None:
            group = jev.route_group(cfg, ticket, role) if member is None and settings is None else None
    except jev.MissingGroup as missing:
        store.event(ticket.id, "group.unavailable", {"role": role, "group": str(missing), "reason": "not configured"})
        return "no-member", f"group {missing} named by the ticket's route no longer exists"
    with _review_checkout(cfg, store, ticket, role) as review:
        extra["review"] = review
        if group is None:
            settings = settings or roles.role_settings(cfg, role)
            if member is not None:
                settings = roles.RoleSettings(role, member.runtime, member.model, member.profile, settings.timeout_s)
            step_weight = weight or jev.task_weight(cfg, role, ticket)
            timeout_s = roles.weight_timeout(cfg, role, step_weight, settings.timeout_s)
            settings = replace(settings, timeout_s=timeout_s)
            outcome, detail, _failure, _ = _attempt_slot(
                cfg, store, ticket, role, cycle, settings, member, [0], False, seat=seat, **extra
            )
            return outcome, detail
        return _run_group(cfg, store, ticket, role, cycle, group, implementer, weight, seat, extra)


class ReviewCheckout:
    """E-2: the throwaway detached checkout of the ticket's HEAD that a read-only step runs in, so files a cycle left
    uncommitted or ignored in the ticket worktree (settings, hooks, instructions) never reach it. Created on the
    first attempt that passed its budget and member checks, shared by the step's later attempts, removed after."""

    def __init__(self, cfg: Any, store: Any, ticket: Any, worktree: Path) -> None:
        self.cfg, self.store, self.ticket, self.worktree = cfg, store, ticket, worktree
        self.path: Path | None = None

    def get(self) -> Path:
        if self.path is None:
            state = getattr(self.store, "state_dir", None) or Path(self.cfg.project_root) / ".forge" / "state"
            dest = gitops.review_checkout_dir(Path(state)) / f"{self.ticket.id}-{secrets.token_hex(3)}"
            self.path = gitops.add_review_checkout(self.worktree, dest)
        return self.path

    def close(self) -> None:
        if self.path is None:
            return
        leftover = gitops.drop_review_checkout(Path(self.cfg.project_root), self.path)
        if leftover:
            self.store.event(self.ticket.id, "worktree.leftover", gitops.leftover_event(self.path, leftover))


@contextmanager
def _review_checkout(cfg: Any, store: Any, ticket: Any, role: str) -> Iterator[ReviewCheckout | None]:
    """None for the implementer and for tickets without a worktree (those run in the project checkout)."""
    worktree = _cwd_for(cfg, ticket)
    if role in roles.WRITE_ROLES or worktree == Path(cfg.project_root):
        yield None
        return
    review = ReviewCheckout(cfg, store, ticket, worktree)
    try:
        yield review
    finally:
        review.close()


def _record_skills(store: Any, ticket: Any, role: str, cycle: int, seat: str | None, selection: Any) -> None:
    """The `skills` decision record (6.9.1): the deterministic ranker is its rule; a skill-ranker re-rank is its
    model fallback (S5, off by default)."""
    ranking = selection.ranking
    if ranking.rule == "deterministic":
        outcome = engine.Outcome(None, "skills.deterministic", "rule")
    elif ranking.rule.startswith("deterministic"):  # the skill-ranker was asked and its answer was invalid
        outcome = engine.Outcome(None, None, "default", reason=ranking.rule)
    else:
        outcome = engine.Outcome(None, None, "fallback", reason=ranking.rule)
    inputs = {
        "role": role,
        "seat": seat,
        "cycle": cycle,
        "scores": {c.name: c.score for c in selection.chosen},
        "excluded": [list(pair) for pair in (*selection.dropped, *ranking.excluded)],
    }
    value = tuple(c.name for c in selection.chosen)
    engine.record(store, ticket, "skills", replace(outcome, value=value), inputs, rules_sha=None)


def _reranker(cfg: Any, store: Any, ticket: Any, role: str, cycle: int, seat: str | None) -> Any:
    """The optional skill-ranker (S5): it sees only `name: description` of the candidates, and an answer naming
    anything outside them is invalid, so the deterministic order stands."""
    target = f"{role}-{seat}" if seat else role

    def rerank(candidates: Sequence[Any]) -> list[str] | None:
        names = [c.skill.name for c in candidates]
        outcome, _ = run_role(
            cfg,
            store,
            ticket,
            "skill-ranker",
            cycle,
            skills=(),
            seat=target,
            verdict_context={"skills": names},
            data_sections=[(f"Skill candidates for {target}", skill_search.candidate_lines(candidates))],
        )
        if outcome != "ok":
            return None
        path = Path(store.artifact_dir(ticket.id)) / roles.artifact_name("skill-ranker", cycle, seat=target)
        return skill_search.picks_from(path.read_text(encoding="utf-8"))

    return rerank


def _run_group(
    cfg: Any,
    store: Any,
    ticket: Any,
    role: str,
    cycle: int,
    group: Any,
    implementer: groups.Identity | None,
    weight: str | None,
    seat: str | None,
    extra: dict[str, Any],
) -> tuple[str, str]:
    weight = weight or jev.task_weight(cfg, role, ticket)
    timeout_s = roles.weight_timeout(cfg, role, weight, roles.role_settings(cfg, role).timeout_s)
    sticky = None
    if role == "implementer":
        done = [a for a in store.attempts(ticket.id) if a["role"] == "implementer" and a["outcome"] == "ok"]
        sticky = done[-1].get("member") if done else None
    tried: list[str] = []
    used = [0]  # validity attempts used by this step, shared by every member (infra failures do not count)
    decides = _decides_failures(cfg, role)
    while True:
        now = utcnow()
        selection = groups.select_member(
            cfg,
            group,
            role,
            weight,
            store.member_health(),
            now,
            cursor=store.group_cursor(group.name, role),
            sticky=sticky,
            implementer=implementer,
            exclude=tried,
        )
        skipped = [list(pair) for pair in selection.skipped]
        if selection.member is not None and len(tried) > group.max_fallbacks:
            skipped.append([selection.member.name, f"max_fallbacks = {group.max_fallbacks} reached"])
            health = store.member_health()
            waits = [from_iso(health[name]["until"]) for name in tried if (health.get(name) or {}).get("until")]
            selection = groups.Selection(None, wait_until=min(waits) if waits else now)
        if selection.member is None:
            if selection.wait_until is not None:
                until = to_iso(selection.wait_until)
                store.event(
                    ticket.id, "group.wait", {"role": role, "group": group.name, "until": until, "skipped": skipped}
                )
                return "wait", until
            store.event(
                ticket.id,
                "group.unavailable",
                {"role": role, "group": group.name, "reason": selection.reason, "skipped": skipped},
            )
            return "no-member", selection.reason
        chosen = selection.member
        store.event(
            ticket.id,
            "group.selected",
            {
                "role": role,
                "group": group.name,
                "weight": weight,
                "member": chosen.name,
                "policy": selection.policy,
                "skipped": skipped,
            },
        )
        if decides:
            facts = {"group": group.name, "role": role, "weight": weight, "skipped": skipped}
            engine.record_only(store, ticket, "member", chosen.name, f"member.{selection.policy}", facts)
        settings = roles.RoleSettings(role, chosen.runtime, chosen.model, chosen.profile, timeout_s)
        outcome, detail, failure, attempt_id = _attempt_slot(
            cfg,
            store,
            ticket,
            role,
            cycle,
            settings,
            chosen,
            used,
            True,
            cursor_role=role,
            seat=seat,
            weight=weight,
            **extra,
        )
        if failure is None:
            return outcome, detail
        # the cooldown starts when the failed attempt ended, however long the invocation ran
        ended = utcnow()
        if decides and failure.failure_class != "auth":
            consecutive = engine.consecutive_failures(store, chosen.name, failure.failure_class)
            inputs = {"failure_class": failure.failure_class, "phase": ticket.phase, "attempt": consecutive}
            wait = engine.decide(cfg, store, ticket, "wait-backoff", inputs, cycle=cycle)
            value = wait.value or "fixed"
            state, until = groups.COOLING, engine.backoff_until(value, failure, ended, cfg.group_policy, consecutive)
        else:
            state, until = groups.cooldown(failure, ended, cfg.group_policy)
        store.set_member_health(chosen.name, group.name, state, failure.failure_class, until, attempt_id, ticket.id)
        store.event(
            ticket.id,
            "group.fallback",
            {"role": role, "group": group.name, "from": chosen.name, "failure_class": failure.failure_class},
        )
        tried.append(chosen.name)
        if role in SINGLE_CALL:  # one paid call at most: no next member (6.9.4); the caller takes the strict default
            return outcome, detail
        if decides:
            decided = _infra_action(cfg, store, ticket, role, cycle, group, weight, implementer, tried, used, failure)
            if decided is not None:
                return decided


def _decides_failures(cfg: Any, role: str) -> bool:
    """With JEV on, failures are settled by the `failure-action` table (6.9.1). The router and the skill ranker are
    excluded: their own failures already end in the strict default without a retry (6.9.4)."""
    return jev.enabled(cfg) and role not in ("router", "skill-ranker")


def _infra_action(
    cfg: Any,
    store: Any,
    ticket: Any,
    role: str,
    cycle: int,
    group: Any,
    weight: str,
    implementer: groups.Identity | None,
    tried: list[str],
    used: list[int],
    failure: groups.Failure,
) -> tuple[str, str] | None:
    """`failure-action` after an infra failure: None to try the next member, else the step's (outcome, detail)."""
    now = utcnow()
    probe = groups.select_member(
        cfg, group, role, weight, store.member_health(), now, implementer=implementer, exclude=tried
    )
    healthy = 1 if probe.member is not None and len(tried) <= group.max_fallbacks else 0
    inputs = engine.failure_inputs(cfg, store, ticket, role, "infra", used[0], failure.failure_class, healthy)
    action = engine.decide(cfg, store, ticket, "failure-action", inputs, cycle=cycle)
    if action.value == "next-member" and healthy:
        return None
    if action.value == "wait":
        health = store.member_health()
        waits = [from_iso(health[name]["until"]) for name in tried if (health.get(name) or {}).get("until")]
        moment = probe.wait_until or (min(waits) if waits else now + timedelta(minutes=engine.FIXED_WAIT_MINUTES))
        until = to_iso(moment)
        store.event(ticket.id, "group.wait", {"role": role, "group": group.name, "until": until, "skipped": []})
        return "wait", until
    reason = f"{group.name}: {failure.failure_class} failure; failure-action {action.value or 'needs-owner'}"
    reason += f" (rule {action.rule_id})" if action.rule_id else f" (by {action.decided_by})"
    store.event(ticket.id, "group.unavailable", {"role": role, "group": group.name, "reason": reason, "skipped": []})
    return "no-member", reason


def _log_text(path: Path) -> str:
    """The stdout and stderr sections of an attempt log, without the header (argv, cwd), which can carry the
    prompt and paths: only what the CLI printed may classify a failure."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    marker = "\n--- stdout ---\n"
    return text.split(marker, 1)[1] if marker in text else ""


def _refused(
    store: Any, ticket: Any, role: str, cycle: int, member: Member | None, refusal: Any, classify: bool
) -> tuple[str, str, groups.Failure | None, int | None]:
    """Preflight refused the attempt before anything was priced or spawned (P1.1)."""
    data = {"role": role, "cycle": cycle, "check": refusal.check, "reason": refusal.reason, **refusal.data}
    store.event(ticket.id, "preflight.failed", {**data, **({"member": member.name} if member is not None else {})})
    detail = f"preflight: {refusal.reason}"
    if classify and refusal.failure_class:  # this member's runtime: the group moves on, never back to it
        return "infra", detail, groups.Failure(refusal.failure_class), None
    store.event(ticket.id, "role.failed", {"role": role, "cycle": cycle, "outcome": "refused", "detail": detail})
    return "refused", detail, None, None


def _attempt_slot(
    cfg: Any,
    store: Any,
    ticket: Any,
    role: str,
    cycle: int,
    settings: roles.RoleSettings,
    member: Member | None,
    used: list[int],
    classify: bool,
    cursor_role: str | None = None,
    seat: str | None = None,
    verdict_context: Mapping[str, Any] | None = None,
    data_sections: Sequence[tuple[str, str]] = (),
    selection: skill_search.Selection | None = None,
    extra_prompt: str | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    persona: str | None = None,
    weight: str | None = None,
    review: ReviewCheckout | None = None,
) -> tuple[str, str, groups.Failure | None, int | None]:
    """Validity attempts of one step on one runtime. Returns (outcome, detail, infra failure or None, attempt id).
    `weight` is the task weight a group member was chosen for; it is recorded on the attempt's events.
    `review` is the step's throwaway checkout (`_review_checkout`); the ticket worktree stays watched too."""
    context = dict(verdict_context or {})
    if role == "council" and seat:
        context["persona"] = roles.seat_persona(seat)
    named = role in ("council", "skill-ranker")
    artifact = roles.artifact_name(role, cycle, seat=seat) if named else roles.artifact_name(role, cycle)
    recorded: dict[str, Any] = {"identity": groups.executed_identity(cfg, settings, member)}
    if member is not None:
        recorded.update(member=member.name, group_name=member.group or None)
    if cursor_role and member is not None:
        recorded["cursor_role"] = cursor_role
    if weight is not None:
        recorded["weight"] = weight
    runtime = get_runtime(cfg, settings.runtime)
    capability = WRITE if role in roles.WRITE_ROLES else READ_ONLY
    ticket_cwd = _cwd_for(cfg, ticket)
    tool_commits = capability == WRITE and bool(getattr(runtime, "tool_commits", False))
    # skill delivery depends on the runtime of this slot (a group member may differ from the configured runtime)
    delivery = skill_search.plan_delivery(cfg, selection, settings.runtime, settings.profile)
    if delivery.omitted:
        store.event(ticket.id, "skills.omitted", {"role": role, "cycle": cycle, "omitted": list(delivery.omitted)})
    skill_args: dict[str, Any] = {}
    if delivery.native:
        skill_args["native_skills"] = delivery.native
    if delivery.skills and getattr(runtime, "wants_skills_file", lambda _c: False)(capability):
        skill_args["skills_text"] = skill_search.skills_file_text(delivery)
    base_prompt = roles.build_prompt(
        cfg,
        store,
        ticket,
        role,
        cycle,
        tool_commits=tool_commits,
        skills=delivery.skills,
        data_sections=data_sections,
        extra=extra_prompt,
        persona=persona,
    )
    logs = Path(store.artifact_dir(ticket.id)) / "logs"
    prompt = base_prompt
    outcome, detail, attempt_id = "invalid", "", None
    signatures = (getattr(getattr(cfg, "group_policy", None), "signatures", None) or {}).get(settings.runtime)
    enforce = budget.enforced(cfg)
    guard = gitguard.for_project(cfg)  # E-1: the shared git state forge trusts, recorded before the first agent
    try:  # E-1: the role's variables and tools, from the base commit the guard recorded (invalid: nothing starts)
        listed = envlist.load(Path(cfg.project_root), cfg.base_branch, guard.base_commit())
        policy = listed.role(settings.runtime, role)
    except envlist.EnvListError as exc:
        return _refused(store, ticket, role, cycle, member, preflight.Refusal("env-list", str(exc)), False)
    recorded.update(env_list_blob=policy.blob, env_list_base=policy.base)
    while used[0] < max_attempts:
        if guard.tampered:
            return GIT_HOLD, f"shared git state changed during this run: {', '.join(guard.tampered)}", None, attempt_id
        refusal = preflight.check(cfg, store, ticket.id, runtime, settings.runtime, capability, ticket_cwd, policy)
        if refusal is not None:
            return _refused(store, ticket, role, cycle, member, refusal, classify)
        with budget.ADMISSION:  # preflight and start are one step: parallel attempts see each other's reservation
            block = budget.preflight(cfg, store, ticket) if enforce else None
            if block is None:
                attempt_id = store.start_attempt(ticket.id, role, runtime.name, settings.model, **recorded)
        if block is not None:
            store.event(ticket.id, "budget.blocked", {"role": role, "scope": block.scope, "reason": block.reason})
            return ("budget" if block.scope == "ticket" else "budget-hold"), block.reason, None, attempt_id
        if delivery.skills:
            store.record_attempt_skills(attempt_id, delivery.rows())
        log_path = logs / f"{role}-c{cycle}-{attempt_id}.log"
        who = f"attempt:{attempt_id}"
        guard.begin(who)
        try:
            # the review checkout is made only now that budget, group wait and member checks have passed (E-2)
            cwd = review.get() if review is not None else ticket_cwd
            watched = list(dict.fromkeys([cwd, ticket_cwd, Path(cfg.project_root)])) if capability == READ_ONLY else []
            before = snapshots(watched)
            result = runtime.run(
                prompt,
                cwd,
                capability,
                settings.model,
                settings.profile,
                settings.timeout_s,
                log_path,
                policy=policy,
                **skill_args,
            )
        except Exception as exc:
            cost_usd, cost_source = budget.attempt_cost(cfg, None, member)  # unknown usage: estimated or unpriced
            store.finish_attempt(attempt_id, None, "error", None, cost_usd=cost_usd, cost_source=cost_source)
            store.event(ticket.id, "attempt.error", {"attempt_id": attempt_id, "role": role, "error": repr(exc)})
            guard.end(who)
            raise
        changed = changed_since(before, watched)
        found = guard.end(who)
        failure = None
        if found.changed:
            # checked, never put back; blamed only when no other agent or verify run was running since the last
            # clean check, and the run starts no new attempt either way
            data = {"role": role, "attempt_id": attempt_id, "changed": found.changed, "suspects": found.suspects}
            store.event(ticket.id, "git.tampered", {**data, "blamed": found.blamed})
            if found.blamed:
                outcome, detail = "violation", f"agent changed shared git state: {', '.join(found.changed)}"
            else:
                outcome, detail = GIT_HOLD, f"shared git state changed during this run: {', '.join(found.changed)}"
        elif changed:
            outcome, detail = "violation", f"read-only role changed {', '.join(changed)}"
        else:
            if classify:
                failure = groups.classify_failure(
                    result.exit_code, result.timed_out, result.final_text, _log_text(log_path), signatures
                )
            if failure is not None:
                outcome, detail = "infra", f"{runtime.name} failed: {failure.failure_class}"
            elif result.timed_out:
                outcome, detail = "timeout", f"no result within {settings.timeout_s}s; process tree killed"
            elif result.exit_code != 0:
                outcome, detail = "invalid", f"{runtime.name} exited with {result.exit_code}"
            else:
                ok, verdict = roles.validate_artifact(role, result.final_text, context or None)
                outcome, detail = ("ok", verdict) if ok else ("invalid", verdict)
        cost_usd, cost_source = budget.attempt_cost(cfg, result.usage, member)
        store.finish_attempt(
            attempt_id,
            result.exit_code,
            outcome,
            result.usage,
            **({"failure_class": failure.failure_class} if failure else {}),
            cost_usd=cost_usd,
            cost_source=cost_source,
        )
        if failure is None:
            used[0] += 1
        store.event(
            ticket.id,
            f"attempt.{outcome}",
            {
                "role": role,
                "cycle": cycle,
                "attempt": used[0],
                "attempt_id": attempt_id,
                "runtime": runtime.name,
                "model": settings.model,
                "detail": detail,
                "log": str(log_path),
                "layout": roles.prompt_layout(cfg),
                **({"member": member.name} if member is not None else {}),
                **({"weight": weight} if weight is not None else {}),
                **({"seat": seat} if seat else {}),
            },
        )
        if failure is not None:
            return outcome, detail, failure, attempt_id
        if outcome == GIT_HOLD:
            return outcome, detail, None, attempt_id
        if outcome == "ok":
            write_artifact(store, ticket.id, artifact, result.final_text)
            return "ok", detail, None, attempt_id
        if _decides_failures(cfg, role):
            # retry, or end the step (needs-owner); a violation always ends it, whatever the table says (6.9.2)
            inputs = engine.failure_inputs(cfg, store, ticket, role, outcome, used[0], None, 0)
            action = engine.decide(cfg, store, ticket, "failure-action", inputs, cycle=cycle)
            if outcome == "violation" or action.value != "retry":
                break
        elif outcome == "violation":
            break
        if outcome == "invalid":
            prompt = base_prompt + roles.retry_note(detail, role)
        else:
            prompt = base_prompt
    store.event(ticket.id, "role.failed", {"role": role, "cycle": cycle, "outcome": outcome, "detail": detail})
    return outcome, detail, None, attempt_id

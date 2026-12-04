# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Orchestrator scenarios on the real core (state, gitops, verify, land, GitHub) with a real git project, a bare
origin, the stateful fake gh and the role-scripted fake agent."""

from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from rt_harness import Doctor, agent_calls, gh_calls, kinds, make_config, make_deps, moves
from rt_support import HERE, make_project, run_git

from agent_factory import orchestrator
from agent_factory.orchestrator import EXIT_DONE, EXIT_ENV, EXIT_ERROR, EXIT_WAITING, Orchestrator
from agent_factory.runtimes.base import kill_tree
from agent_factory.state import Store, pid_alive

SRC = Path(orchestrator.__file__).resolve().parents[1]
GOOD = {"commit": {"path": "feature.txt", "content": "good"}}
PASS = [{"name": "test", "bucket": "pass", "state": "SUCCESS"}]
PENDING = [{"name": "test", "bucket": "pending", "state": "IN_PROGRESS"}]
FAIL = [{"name": "test", "bucket": "fail", "state": "FAILURE"}]


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def script_checks(state_file: Path, *rounds: list) -> None:
    data = json.loads(state_file.read_text(encoding="utf-8"))
    data["checks"] = list(rounds)
    state_file.write_text(json.dumps(data), encoding="utf-8")


def start(
    project: Path,
    scenario: dict,
    *,
    title="Add feature",
    source="adhoc",
    ref="1",
    max_cycles=3,
    concurrency=1,
    once=False,
    wait=False,
    only=None,
    extra_tickets=(),
    **cfg,
):
    cfg_obj = make_config(project, scenario, **cfg)
    deps = make_deps(max_cycles)
    store = deps.Store(project)
    ticket = store.create_ticket(source, ref, title, "Please make feature.txt say good.")
    for i, extra in enumerate(extra_tickets, start=2):
        store.create_ticket(source, str(i), extra, "Another request.")
    code = Orchestrator(cfg_obj, deps, concurrency, only, wait_land=wait).run(once=once)
    return code, store, store.get(ticket.id), cfg_obj, deps


def test_happy_path_lands_with_all_artifacts(project, fake_gh_state):
    code, store, ticket, cfg, _ = start(project, {"implementer": [GOOD]})
    assert code == EXIT_DONE
    assert ticket.phase == "landed" and ticket.cycle == 1 and ticket.pr == 101
    adir = Path(store.artifact_dir(ticket.id))
    for name in (
        "source.md",
        "triage.md",
        "plan.md",
        "build-1.md",
        "verify-1.md",
        "review-1-correctness.md",
        "signoff.md",
        "verify-1-sync.md",
        "land.md",
    ):
        assert (adir / name).is_file(), name
    assert (adir / "land.md").read_text(encoding="utf-8").startswith("VERDICT: LANDED")
    assert ticket.risk == "low"
    remote = run_git(project, "ls-remote", "origin", "refs/heads/forge/T1")
    assert remote.split()[0] == ticket.head_sha
    log = run_git(project, "log", "-1", "--format=%s", "forge/T1")
    assert log == "feat: update feature.txt (T1, adhoc:1)"
    assert not Path(ticket.worktree).exists(), "core removes the worktree after landing"
    created = gh_calls(fake_gh_state, "pr", "create")
    assert len(created) == 1 and "--draft" in created[0]["argv"]
    merge = gh_calls(fake_gh_state, "pr", "merge")
    assert merge[0]["argv"] == ["pr", "merge", "101", "--merge", "--match-head-commit", ticket.head_sha]
    assert moves(store, ticket.id) == ["plan", "implement", "verify", "review", "signoff", "land", "landed"]
    assert all(a["outcome"] == "ok" for a in store.attempts(ticket.id))
    assert store.lock_info() is None


def test_verify_failure_rebuilds_with_the_log(project):
    scenario = {"implementer": [{"commit": {"path": "feature.txt", "content": "bad"}}, GOOD]}
    code, store, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.cycle == 2
    adir = Path(store.artifact_dir(ticket.id))
    assert (adir / "verify-1.md").read_text(encoding="utf-8").startswith("VERDICT: FAIL")
    assert (adir / "verify-2.md").read_text(encoding="utf-8").startswith("VERDICT: PASS")
    second_prompt = sorted((adir / "logs").glob("implementer-c2-*.prompt.md"))[0].read_text(encoding="utf-8")
    assert "verify-1.md" in second_prompt and "verify-1.log" in second_prompt
    assert not list(adir.glob("review-1-*.md")), "reviewers must never run on red"


def test_review_changes_rebuilds_then_lands(project):
    scenario = {
        "implementer": [GOOD, {"commit": {"path": "notes.txt", "content": "edge case handled"}}],
        "reviewer-correctness": ["VERDICT: CHANGES\n\n- feature.txt:1 handle the edge case", "VERDICT: PASS\n\nFixed."],
    }
    code, store, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.cycle == 2
    adir = Path(store.artifact_dir(ticket.id))
    assert (adir / "review-1-correctness.md").read_text(encoding="utf-8").startswith("VERDICT: CHANGES")
    prompt = sorted((adir / "logs").glob("implementer-c2-*.prompt.md"))[0].read_text(encoding="utf-8")
    assert "handle the edge case" in prompt


def test_max_cycles_goes_to_needs_owner(project):
    scenario = {"implementer": [{"commit": {"path": "feature.txt", "content": "bad {n}"}}]}
    code, store, ticket, _, _ = start(project, scenario, max_cycles=2)
    assert code == EXIT_WAITING
    assert ticket.phase == "needs-owner" and ticket.cycle == 2 and ticket.resume_phase == "implement"
    assert "cycle limit reached (2 cycles)" in ticket.note and "verify 2 failed" in ticket.note
    assert store.last_event(ticket.id, "move")["data"]["reason"] == "cycle-limit"


def test_pending_checks_wait_without_busy_looping_then_land(project, fake_gh_state):
    script_checks(fake_gh_state, PENDING, PASS)
    code, store, ticket, cfg, deps = start(project, {"implementer": [GOOD]}, land_poll_seconds=300)
    assert code == EXIT_WAITING and ticket.phase == "land" and "checks are pending" in ticket.note
    due = datetime.fromisoformat(ticket.next_check_at)
    assert due > datetime.now(UTC) + timedelta(minutes=4)
    calls_before = len(gh_calls(fake_gh_state))
    assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_WAITING, "nothing is due before next_check_at"
    assert len(gh_calls(fake_gh_state)) == calls_before
    store.update(ticket.id, next_check_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat(timespec="seconds"))
    assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_DONE
    assert store.get(ticket.id).phase == "landed"


def test_wait_flag_sleeps_until_the_next_land_check(project, fake_gh_state, monkeypatch):
    monkeypatch.setattr(orchestrator, "HEARTBEAT_SECONDS", 0.5)
    script_checks(fake_gh_state, PENDING, PENDING, PASS)
    poll = {"land_poll_seconds": 1, "land_poll_max_seconds": 2}
    code, store, ticket, _, _ = start(project, {"implementer": [GOOD]}, wait=True, **poll)
    assert code == EXIT_DONE and ticket.phase == "landed"
    verdicts = [e["data"]["verdict"] for e in store.events(ticket.id, "land")]
    assert verdicts == ["WAIT", "WAIT", "LANDED"]


def test_wait_escalates_after_land_wait_minutes(project, fake_gh_state):
    script_checks(fake_gh_state, PENDING)
    code, _, ticket, _, _ = start(project, {"implementer": [GOOD]}, land_wait_minutes=0)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "still waiting after 0 minutes" in ticket.note


def test_failing_checks_send_the_ticket_back_to_implement(project, fake_gh_state):
    script_checks(fake_gh_state, FAIL, PASS)
    scenario = {"implementer": [GOOD, {"commit": {"path": "fix.txt", "content": "ci fix"}}]}
    code, store, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.cycle == 2
    assert "failing checks: test" in store.events(ticket.id, "land")[0]["data"]["reasons"][0]
    assert len(gh_calls(fake_gh_state, "pr", "create")) == 1, "the second cycle updates the same PR"


def test_github_ticket_gets_status_labels_and_closes_its_issue(project, fake_gh_state):
    code, store, ticket, _, _ = start(project, {"implementer": [GOOD]}, source="github", ref="77")
    assert code == EXIT_DONE and ticket.phase == "landed"
    edits = [c["argv"][2:] for c in gh_calls(fake_gh_state, "issue", "edit")]
    assert edits == [["77", "--add-label", "forge:in-progress"], ["77", "--remove-label", "forge:in-progress"]]
    body = gh_calls(fake_gh_state, "pr", "create")[0]["stdin"]
    assert "Closes #77" in body


def test_triage_ask_notifies_github_and_waits(project, fake_gh_state):
    scenario = {"triager": ["VERDICT: ASK\n\n1. Which format should the export use?"]}
    code, _, ticket, _, _ = start(project, scenario, source="github", ref="77")
    assert code == EXIT_WAITING and ticket.phase == "needs-input" and ticket.resume_phase == "triage"
    (comment,) = gh_calls(fake_gh_state, "issue", "comment")
    assert comment["argv"][2] == "77" and "Which format" in comment["stdin"]
    labels = [c["argv"][2:] for c in gh_calls(fake_gh_state, "issue", "edit")]
    assert labels == [["77", "--add-label", "forge:needs-input"]]


def test_planner_ask_waits_and_resumes_in_plan_after_an_answer(project):
    scenario = {"planner": ["VERDICT: ASK\n\n1. CSV or JSON?", "VERDICT: PLANNED\n\nAC1: feature.txt says good."]}
    code, store, ticket, cfg, deps = start(project, {**scenario, "implementer": [GOOD]})
    assert code == EXIT_WAITING and ticket.phase == "needs-input" and ticket.resume_phase == "plan"
    from agent_factory.cli import main

    (project / ".forge").mkdir(exist_ok=True)
    assert main(["--project", str(project), "answer", ticket.id, "JSON please"]) == 0
    assert store.get(ticket.id).phase == "plan"
    assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_DONE
    prompt = sorted((Path(store.artifact_dir(ticket.id)) / "logs").glob("planner-*.prompt.md"))[-1]
    assert "JSON please" in prompt.read_text(encoding="utf-8")


def test_triage_decline_is_terminal(project):
    code, _, ticket, _, _ = start(project, {"triager": ["VERDICT: DECLINE\n\nOut of scope."]})
    assert code == EXIT_DONE and ticket.phase == "declined"


def test_implementer_blocked_escalates_with_reason(project):
    scenario = {"implementer": ["VERDICT: BLOCKED\n\nReason: the API key for the payment sandbox is missing."]}
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "payment sandbox" in ticket.note


def test_ready_with_dirty_tree_escalates(project):
    code, _, ticket, _, _ = start(project, {"implementer": [{"write": "scratch.txt"}]})
    assert ticket.phase == "needs-owner" and "uncommitted" in ticket.note


def test_ready_without_commit_escalates(project):
    code, _, ticket, _, _ = start(project, {})
    assert ticket.phase == "needs-owner" and "without any commit" in ticket.note


def test_protected_path_change_fails_verify(project):
    scenario = {"implementer": [{"commit": {"path": "README.md", "content": "good"}}]}
    code, store, ticket, _, _ = start(project, scenario, max_cycles=1, protected=["README.md"])
    assert ticket.phase == "needs-owner"
    report = (Path(store.artifact_dir(ticket.id)) / "verify-1.md").read_text(encoding="utf-8")
    assert report.startswith("VERDICT: FAIL") and "protected paths modified or deleted: README.md" in report


def test_reviewer_writing_files_is_a_violation(project):
    scenario = {"implementer": [GOOD], "reviewer-correctness": [{"write": "oops.txt", "text": "VERDICT: PASS\n\nok"}]}
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "violation" in ticket.note


def test_signer_escalation(project):
    scenario = {"implementer": [GOOD], "signer": ["VERDICT: ESCALATE\n\nNeeds a pricing decision from the owner."]}
    code, _, ticket, _, _ = start(project, scenario)
    assert ticket.phase == "needs-owner" and "pricing decision" in ticket.note


def test_high_risk_signer_on_same_runtime_needs_owner(project):
    scenario = {"triager": ["VERDICT: ACCEPT risk=high surfaces=security\n\nTouches auth."], "implementer": [GOOD]}
    code, store, ticket, _, _ = start(project, scenario)
    assert ticket.phase == "needs-owner" and "different runtime or model" in ticket.note
    reviewers = {c["role"] for c in agent_calls(project) if c["role"].startswith("reviewer-")}
    assert reviewers == {"reviewer-correctness", "reviewer-tests", "reviewer-security"}


def test_review_panel_runs_in_parallel(project):
    sleepy = {"sleep": 4, "text": "VERDICT: PASS\n\nok"}
    scenario = {
        "triager": ["VERDICT: ACCEPT risk=medium surfaces=ui\n\nok"],
        "implementer": [GOOD],
        "reviewer-correctness": [sleepy],
        "reviewer-tests": [sleepy],
        "reviewer-experience": [sleepy],
    }
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE
    reviews = [c for c in agent_calls(project) if c["role"].startswith("reviewer-")]
    assert len(reviews) == 3
    assert max(c["start"] for c in reviews) < min(c["end"] for c in reviews), "reviewers ran one after another"


def test_two_tickets_advance_concurrently(project):
    # each implementer waits (at most 60s) until the other has started: overlap is proven, not left to a sleep that
    # a slow runner's worktree setup could outlast
    folder = project.parent / "fake-agent"
    one, two = str(folder / "one-started"), str(folder / "two-started")
    scenario = {
        "implementer": [
            {"actions": [["touch", one], ["wait", two]], **GOOD},
            {"actions": [["touch", two], ["wait", one]], **GOOD},
        ]
    }
    code, store, ticket, _, _ = start(project, scenario, concurrency=2, extra_tickets=["Second feature"])
    assert code == EXIT_DONE
    assert [t.phase for t in store.list()] == ["landed", "landed"]
    builds = [c for c in agent_calls(project) if c["role"] == "implementer"]
    assert len(builds) == 2 and {Path(c["cwd"]).name for c in builds} == {"T1", "T2"}
    first, second = sorted(builds, key=lambda c: c["start"])
    assert second["start"] < first["end"], "implementers did not overlap with concurrency 2"


def test_once_advances_each_ticket_by_one_step(project):
    code, store, ticket, _, _ = start(project, {}, once=True, extra_tickets=["Second"])
    assert code == EXIT_WAITING
    assert [t.phase for t in store.list()] == ["plan", "plan"]


@pytest.mark.parametrize("selector", ["T2", "2", "t2"])
def test_ticket_filter_only_touches_that_ticket(project, selector):
    code, store, _, _, _ = start(project, {"implementer": [GOOD]}, only=selector, extra_tickets=["Two"])
    assert code == EXIT_DONE, "exit codes describe the selected ticket"
    assert [t.phase for t in store.list()] == ["triage", "landed"]


def test_ticket_filter_by_github_issue(project):
    code, store, _, _, _ = start(project, {"implementer": [GOOD]}, source="github", ref="42", only="#42")
    assert code == EXIT_DONE and [t.phase for t in store.list()] == ["landed"]


def test_lock_held_by_live_process_exits_2(project):
    cfg = make_config(project, {})
    deps = make_deps()
    store = deps.Store(project)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with sqlite3.connect(store.db_path) as db:
            db.execute(
                "INSERT INTO locks (name, owner, pid, host, acquired_at, heartbeat_at)"
                " VALUES ('run', 'other', ?, ?, ?, ?)",
                (other.pid, socket.gethostname(), now, now),
            )
        store.create_ticket("adhoc", "1", "One", "x")
        assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_ENV
        assert store.get("T1").phase == "triage"
    finally:
        other.kill()
        other.wait()


def test_recovery_stops_an_agent_that_outlived_its_runner(project):
    cfg = make_config(project, {})
    store = Store(project)
    ticket = store.create_ticket("adhoc", "1", "Orphaned", "x")
    attempt = store.start_attempt(ticket.id, "implementer", "fake", None)
    logs = store.artifact_dir(ticket.id) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    agent_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], **flags)
    marker = logs / f"implementer-c1-{attempt}.log.pid"
    marker.write_text(json.dumps({"pid": agent_proc.pid, "started": time.time()}), encoding="utf-8")
    try:
        orch = Orchestrator(cfg, make_deps(), 1, None)
        orch.main_store = store
        orch.recover_interrupted()
        assert agent_proc.wait(timeout=15) is not None, "the surviving agent is stopped before its step is redone"
    finally:
        if agent_proc.poll() is None:
            agent_proc.kill()
    assert not marker.exists()
    assert [a["outcome"] for a in store.attempts(ticket.id)] == ["interrupted"]
    (event,) = store.events(ticket.id, "attempt.orphan-stopped")
    assert event["data"] == {"attempt": attempt, "pid": agent_proc.pid}


def test_recovery_stops_a_verify_command_that_outlived_its_runner(project):
    cfg = make_config(project, {})
    store = Store(project)
    ticket = store.create_ticket("adhoc", "1", "Orphaned verify", "x")
    adir = store.artifact_dir(ticket.id)
    adir.mkdir(parents=True, exist_ok=True)
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    check = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], **flags)
    marker = adir / "verify-1.pid"
    marker.write_text(json.dumps({"pid": check.pid, "started": time.time()}), encoding="utf-8")
    try:
        orch = Orchestrator(cfg, make_deps(), 1, None)
        orch.main_store = store
        orch.recover_interrupted()
        assert check.wait(timeout=15) is not None, "the surviving verify command is stopped before verify reruns"
    finally:
        if check.poll() is None:
            check.kill()
    assert not marker.exists()
    (event,) = store.events(ticket.id, "verify.orphan-stopped")
    assert event["data"] == {"marker": "verify-1.pid", "pid": check.pid}


def test_empty_review_panel_needs_the_owner(project, monkeypatch):
    from agent_factory import roles

    monkeypatch.setattr(roles, "panel_for", lambda cfg, ticket: [])
    code, store, ticket, _, _ = start(project, {"implementer": [GOOD]})
    assert ticket.phase == "needs-owner" and "no reviewers configured" in ticket.note


def test_doctor_failure_exits_2(project):
    Doctor.result = 2
    code, _, ticket, _, _ = start(project, {})
    assert code == EXIT_ENV and ticket.phase == "triage"


def test_doctor_warnings_are_logged_and_the_run_continues(project, capsys):
    Doctor.result = 1
    code, store, ticket, _, _ = start(project, {"implementer": [GOOD]})
    assert code != EXIT_ENV
    assert ticket.phase != "triage", "a WARN-only preflight must not block the run"
    assert [e["data"] for e in store.events(kind="preflight.warn")] == [{"doctor_exit": 1}]
    assert "preflight reported warnings" in capsys.readouterr().out


def test_step_exception_is_isolated_and_exits_1(project, monkeypatch):
    from agent_factory import verify

    def broken_verify(cfg, ticket, cycle, after_sync=False):
        raise RuntimeError("verify runner exploded")

    monkeypatch.setattr(verify, "run_verify", broken_verify)
    code, store, ticket, _, _ = start(project, {"implementer": [GOOD]}, extra_tickets=["Second"])
    assert code == EXIT_ERROR
    assert ticket.phase == "verify"
    assert any(e["kind"] == "step.error" and "exploded" in e["data"]["error"] for e in store.events(ticket.id))


def test_public_run_entry_point(project, monkeypatch):
    cfg = make_config(project, {"implementer": [GOOD]}, concurrency=2)
    monkeypatch.setattr(orchestrator, "_deps", make_deps)
    Store(project).create_ticket("adhoc", "1", "One", "x")
    assert orchestrator.run(cfg) == EXIT_DONE


def test_cli_registers_run(project, monkeypatch):
    from agent_factory import cli

    seen = {}

    def fake_run(cfg, **kwargs):
        seen.update(root=cfg.project_root, **kwargs)
        return 0

    monkeypatch.setattr(orchestrator, "run", fake_run)
    (project / ".forge").mkdir()
    (project / ".forge" / "config.toml").write_text("version = 1\n", encoding="utf-8")
    assert cli.main(["--project", str(project), "run", "--ticket", "#5", "--once", "--wait"]) == 0
    assert seen == {"root": project.resolve(), "once": True, "ticket": "#5", "concurrency": None, "wait": True}


def test_sigint_finishes_current_step_then_stops(project, monkeypatch):
    def doctor_then_interrupt(cfg, run_checks=False):
        signal.raise_signal(signal.SIGINT)
        return 0

    monkeypatch.setattr(Doctor, "doctor", staticmethod(doctor_then_interrupt))
    before = signal.getsignal(signal.SIGINT)
    code, store, ticket, _, _ = start(project, {})
    assert code == EXIT_WAITING and ticket.phase == "triage"
    assert signal.getsignal(signal.SIGINT) is before
    assert store.lock_info() is None


def test_crash_mid_step_then_resume_takes_over_stale_lock(project, tmp_path, fake_gh_state):
    scenario = {"implementer": [{"sleep": 60, **GOOD}, GOOD]}
    scenario_file = tmp_path / "scenario-input.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    Store(project).create_ticket("adhoc", "1", "Crashy", "x")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), str(HERE)])}
    child = subprocess.Popen(
        [sys.executable, str(HERE / "rt_harness.py"), str(project), str(scenario_file)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}),
    )
    counter = project.parent / "fake-agent" / "count-implementer.txt"
    deadline = time.monotonic() + 120
    while not counter.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert counter.exists(), "child never reached the implement step"
    kill_tree(child)
    store = Store(project)
    assert store.get("T1").phase == "implement"
    lock = store.lock_info()
    assert lock is not None and not pid_alive(lock["pid"]), "a crashed run leaves a dead owner's lock behind"
    open_attempts = [a for a in store.attempts("T1") if a["role"] == "implementer" and a["ended_at"] is None]
    assert len(open_attempts) == 1
    cfg = make_config(project, scenario)
    assert Orchestrator(cfg, make_deps(), 1, None).run(once=False) == EXIT_DONE
    ticket = store.get("T1")
    assert ticket.phase == "landed" and ticket.cycle == 1, "the interrupted step is redone, not a new cycle"
    outcomes = [a["outcome"] for a in store.attempts("T1") if a["role"] == "implementer"]
    assert outcomes == ["interrupted", "ok"]
    assert "lock-takeover" in [e["kind"] for e in store.events()]
    assert len(gh_calls(fake_gh_state, "pr", "create")) == 1
    assert run_git(project, "rev-list", "--count", "origin/main..origin/forge/T1") == "1", "no duplicated commits"
    assert kinds(store, "T1").count("attempt-finish") == len(store.attempts("T1"))


def test_tool_commits_for_a_runtime_whose_sandbox_cannot_write_git(project):
    scenario = {"implementer": [{"edit": {"path": "feature.txt", "content": "good"}}]}
    cfg = make_config(project, scenario)
    cfg.runtimes["fake"]["commit"] = "tool"
    deps = make_deps()
    store = deps.Store(project)
    ticket = store.create_ticket("github", "9", "Add feature", "Please make feature.txt say good.")
    assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_DONE
    assert store.get(ticket.id).phase == "landed"
    assert run_git(project, "log", "-1", "--format=%s", "forge/T1") == "feat: add feature (T1, github:9)"
    prompt = next((Path(store.artifact_dir(ticket.id)) / "logs").glob("implementer-*.prompt.md")).read_text(
        encoding="utf-8"
    )
    assert "do NOT run git add or git commit" in prompt
    assert [e["data"]["cycle"] for e in store.events(ticket.id, "tool-commit")] == [1]


def test_agents_that_commit_themselves_are_not_committed_for(project):
    code, _, ticket, _, _ = start(project, {"implementer": [{"edit": {"path": "feature.txt", "content": "good"}}]})
    assert ticket.phase == "needs-owner" and "uncommitted" in ticket.note

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Orchestrator scenarios on a real git project with a bare origin and the role-scripted fake agent."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import rt_doubles
from rt_harness import agent_calls, make_config, make_deps
from rt_support import HERE, make_project, run_git

from agent_factory import orchestrator
from agent_factory.orchestrator import EXIT_DONE, EXIT_ENV, EXIT_ERROR, EXIT_WAITING, Orchestrator
from agent_factory.runtimes.base import kill_tree

SRC = Path(orchestrator.__file__).resolve().parents[1]
GOOD = {"commit": {"path": "feature.txt", "content": "good"}}


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def start(project: Path, scenario: dict, *, title="Add feature", source="adhoc", ref="1", max_cycles=3,
          concurrency=1, once=False, extra_tickets=(), **cfg):
    cfg_obj = make_config(project, scenario, **cfg)
    deps = make_deps(max_cycles)
    store = deps.Store(project)
    ticket = store.create_ticket(source, ref, title, "Please make feature.txt say good.")
    for i, extra in enumerate(extra_tickets, start=2):
        store.create_ticket(source, str(i), extra, "Another request.")
    code = Orchestrator(cfg_obj, deps, concurrency, None).run(once=once)
    return code, store, store.get(ticket.id), cfg_obj, deps


def test_happy_path_lands_with_all_artifacts(project):
    code, store, ticket, cfg, _ = start(project, {"implementer": [GOOD]})
    assert code == EXIT_DONE
    assert ticket.phase == "landed" and ticket.cycle == 1 and ticket.pr == 101
    adir = Path(store.artifact_dir(ticket.id))
    for name in ("source.md", "triage.md", "plan.md", "build-1.md", "verify-1.md", "review-1-correctness.md",
                 "signoff.md", "land.md"):
        assert (adir / name).is_file(), name
    assert ticket.risk == "low"
    remote = run_git(project, "ls-remote", "origin", "refs/heads/forge/F1")
    assert remote.split()[0] == ticket.head_sha
    log = run_git(Path(ticket.worktree), "log", "-1", "--format=%s")
    assert log == "feat: update feature.txt (F1, adhoc:1)"
    assert [c[0] for c in rt_doubles.GitHub.calls] == ["ensure_draft_pr"]
    moves = [d["to"] for k, d in store.events(ticket.id) if k == "moved"]
    assert moves == ["plan", "implement", "verify", "review", "signoff", "land", "landed"]
    assert all(a["outcome"] == "ok" for a in store.attempts(ticket.id))
    assert store.lock_row() is None


def test_verify_failure_rebuilds_with_the_log(project):
    scenario = {"implementer": [{"commit": {"path": "feature.txt", "content": "bad"}}, GOOD]}
    code, store, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.cycle == 2
    adir = Path(store.artifact_dir(ticket.id))
    assert (adir / "verify-1.md").read_text(encoding="utf-8").startswith("VERDICT: FAIL")
    assert (adir / "verify-2.md").read_text(encoding="utf-8").startswith("VERDICT: PASS")
    second_prompt = sorted((adir / "logs").glob("implementer-c2-*.prompt.md"))[0].read_text(encoding="utf-8")
    assert "verify-1.md" in second_prompt and "verify-1.log" in second_prompt
    assert not list((adir).glob("review-1-*.md")), "reviewers must never run on red"


def test_review_changes_rebuilds_then_lands(project):
    scenario = {
        "implementer": [GOOD, {"commit": {"path": "notes.txt", "content": "edge case handled"}}],
        "reviewer-correctness": ["VERDICT: CHANGES\n\n- feature.txt:1 handle the edge case",
                                 "VERDICT: PASS\n\nFixed."],
    }
    code, store, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.cycle == 2
    adir = Path(store.artifact_dir(ticket.id))
    assert (adir / "review-1-correctness.md").read_text(encoding="utf-8").startswith("VERDICT: CHANGES")
    prompt = sorted((adir / "logs").glob("implementer-c2-*.prompt.md"))[0].read_text(encoding="utf-8")
    assert "handle the edge case" in prompt


def test_max_cycles_goes_to_needs_owner(project):
    scenario = {"implementer": [{"commit": {"path": "feature.txt", "content": "bad {n}"}}]}
    code, _, ticket, _, _ = start(project, scenario, max_cycles=2)
    assert code == EXIT_WAITING
    assert ticket.phase == "needs-owner" and ticket.cycle == 2
    assert "cycle limit 2" in ticket.note and "verify 2 failed" in ticket.note


def test_wait_is_honoured_without_busy_looping_then_lands(project):
    rt_doubles.land.results = ["wait"]
    code, store, ticket, cfg, deps = start(project, {"implementer": [GOOD]})
    assert code == EXIT_WAITING and ticket.phase == "land"
    due = datetime.fromisoformat(ticket.next_check_at)
    assert due > datetime.now(UTC) + timedelta(minutes=4)
    land_calls = sum(1 for k, d in store.events(ticket.id) if k == "attempt.ok")
    # A second run before next_check_at does nothing at all.
    assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_WAITING
    assert sum(1 for k, d in store.events(ticket.id) if k == "attempt.ok") == land_calls
    assert rt_doubles.land.results == ["wait"]
    store.update(ticket.id, next_check_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat())
    rt_doubles.land.results = ["landed"]
    assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_DONE
    assert store.get(ticket.id).phase == "landed"


def test_wait_escalates_after_land_wait_minutes(project):
    rt_doubles.land.results = ["wait"]
    code, _, ticket, _, _ = start(project, {"implementer": [GOOD]}, land_wait_minutes=0)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "pending after 0 minutes" in ticket.note


def test_land_back_to_implement_starts_new_cycle(project):
    rt_doubles.land.results = ["back-to-implement", "landed"]
    scenario = {"implementer": [GOOD, {"commit": {"path": "fix.txt", "content": "ci fix"}}]}
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.cycle == 2


def test_triage_ask_notifies_github_and_waits(project):
    scenario = {"triager": ["VERDICT: ASK\n\n1. Which format should the export use?"]}
    code, _, ticket, _, _ = start(project, scenario, source="github", ref="77")
    assert code == EXIT_WAITING and ticket.phase == "needs-input"
    assert rt_doubles.GitHub.calls[0][:2] == ("comment", 77)
    assert "Which format" in rt_doubles.GitHub.calls[0][2]


def test_triage_decline_is_terminal(project):
    code, _, ticket, _, _ = start(project, {"triager": ["VERDICT: DECLINE\n\nOut of scope."]})
    assert code == EXIT_DONE and ticket.phase == "declined"


def test_implementer_blocked_escalates_with_reason(project):
    scenario = {"implementer": ["VERDICT: BLOCKED\n\nReason: the API key for the payment sandbox is missing."]}
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "payment sandbox" in ticket.note


def test_ready_without_commit_or_with_dirty_tree_escalates(project, tmp_path):
    code, _, ticket, _, _ = start(project, {"implementer": [{"write": "scratch.txt"}]})
    assert ticket.phase == "needs-owner" and "uncommitted" in ticket.note


def test_ready_without_commit_escalates(project):
    code, _, ticket, _, _ = start(project, {})
    assert ticket.phase == "needs-owner" and "without any commit" in ticket.note


def test_reviewer_writing_files_is_a_violation(project):
    scenario = {"implementer": [GOOD], "reviewer-correctness": [{"write": "oops.txt", "text": "VERDICT: PASS\n\nok"}]}
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "violation" in ticket.note


def test_signer_escalation_and_high_risk_independence(project):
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
    scenario = {"triager": ["VERDICT: ACCEPT risk=medium surfaces=ui\n\nok"], "implementer": [GOOD],
                "reviewer-correctness": [sleepy], "reviewer-tests": [sleepy], "reviewer-experience": [sleepy]}
    code, _, ticket, _, _ = start(project, scenario)
    assert code == EXIT_DONE
    reviews = [c for c in agent_calls(project) if c["role"].startswith("reviewer-")]
    assert len(reviews) == 3
    assert max(c["start"] for c in reviews) < min(c["end"] for c in reviews), "reviewers ran one after another"


def test_two_tickets_advance_concurrently(project):
    scenario = {"implementer": [{"sleep": 2, **GOOD}]}
    code, store, ticket, _, _ = start(project, scenario, concurrency=2, extra_tickets=["Second feature"])
    assert code == EXIT_DONE
    assert [t.phase for t in store.list()] == ["landed", "landed"]
    builds = [c for c in agent_calls(project) if c["role"] == "implementer"]
    assert len(builds) == 2 and {Path(c["cwd"]).name for c in builds} == {"F1", "F2"}
    first, second = sorted(builds, key=lambda c: c["start"])
    assert second["start"] < first["end"], "implementers did not overlap with concurrency 2"


def test_once_advances_each_ticket_by_one_step(project):
    code, store, ticket, _, _ = start(project, {}, once=True, extra_tickets=["Second"])
    assert code == EXIT_WAITING
    assert [t.phase for t in store.list()] == ["plan", "plan"]


def test_ticket_filter_only_touches_that_ticket(project):
    cfg = make_config(project, {"implementer": [GOOD]})
    deps = make_deps()
    store = deps.Store(project)
    store.create_ticket("adhoc", "1", "One", "x")
    store.create_ticket("adhoc", "2", "Two", "y")
    assert Orchestrator(cfg, deps, 1, "F2").run(once=False) == EXIT_DONE
    assert [t.phase for t in store.list()] == ["triage", "landed"]


def test_lock_held_by_live_process_exits_2(project):
    cfg = make_config(project, {})
    deps = make_deps()
    store = deps.Store(project)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        store._tx("INSERT INTO locks (name, owner, pid, heartbeat_at) VALUES ('run', 'other', ?, ?)",
                  (other.pid, datetime.now(UTC).isoformat()))
        store.create_ticket("adhoc", "1", "One", "x")
        assert Orchestrator(cfg, deps, 1, None).run(once=False) == EXIT_ENV
        assert store.get("F1").phase == "triage"
    finally:
        other.kill()
        other.wait()


def test_doctor_failure_exits_2(project):
    rt_doubles.doctor.result = 1
    code, _, ticket, _, _ = start(project, {})
    assert code == EXIT_ENV and ticket.phase == "triage"


def test_step_exception_is_isolated_and_exits_1(project, monkeypatch):
    def broken_verify(cfg, ticket, cycle, after_sync=False):
        raise RuntimeError("verify runner exploded")

    monkeypatch.setattr(rt_doubles.verify, "run_verify", staticmethod(broken_verify))
    code, store, ticket, _, _ = start(project, {"implementer": [GOOD]}, extra_tickets=["Second"])
    assert code == EXIT_ERROR
    assert ticket.phase == "verify"
    assert any(k == "step.error" and "exploded" in d["error"] for k, d in store.events(ticket.id))


def test_public_run_entry_point(project, monkeypatch):
    cfg = make_config(project, {"implementer": [GOOD]}, concurrency=2)
    monkeypatch.setattr(orchestrator, "_deps", make_deps)
    rt_doubles.Store(project).create_ticket("adhoc", "1", "One", "x")
    assert orchestrator.run(cfg) == EXIT_DONE


def test_sigint_finishes_current_step_then_stops(project, monkeypatch):
    def doctor_then_interrupt(cfg, run_checks=False):
        signal.raise_signal(signal.SIGINT)
        return 0

    monkeypatch.setattr(rt_doubles.doctor, "doctor", staticmethod(doctor_then_interrupt))
    before = signal.getsignal(signal.SIGINT)
    code, store, ticket, _, _ = start(project, {})
    assert code == EXIT_WAITING and ticket.phase == "triage"
    assert signal.getsignal(signal.SIGINT) is before
    assert store.lock_row() is None


def test_crash_mid_step_then_resume_takes_over_stale_lock(project, tmp_path):
    scenario = {"implementer": [{"sleep": 60, **GOOD}, GOOD]}
    scenario_file = tmp_path / "scenario-input.json"
    import json

    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    rt_doubles.Store(project).create_ticket("adhoc", "1", "Crashy", "x")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), str(HERE)])}
    child = subprocess.Popen([sys.executable, str(HERE / "rt_harness.py"), str(project), str(scenario_file)],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                else {"start_new_session": True}))
    counter = project.parent / "fake-agent" / "count-implementer.txt"
    deadline = time.monotonic() + 120
    while not counter.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert counter.exists(), "child never reached the implement step"
    kill_tree(child)
    store = rt_doubles.Store(project)
    assert store.get("F1").phase == "implement"
    row = store.lock_row()
    assert row is not None and not rt_doubles.pid_alive(row[1]), "a crashed run leaves a dead owner's lock behind"
    open_attempts = [a for a in store.attempts("F1") if a["role"] == "implementer" and a["ended_at"] is None]
    assert len(open_attempts) == 1
    cfg = make_config(project, scenario)
    assert Orchestrator(cfg, make_deps(), 1, None).run(once=False) == EXIT_DONE
    assert store.get("F1").phase == "landed"

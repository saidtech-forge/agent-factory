# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""agent.run_role: artifact writing, invalid-artifact retry, read-only violation, timeout retry, usage capture."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from rt_harness import core_config, kinds
from rt_support import FAKE_CLI, make_project

from agent_factory import agent, gitops
from agent_factory.state import Store


@pytest.fixture
def setup(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")

    def build(mode="reply", reply="VERDICT: PASS\n\nLooks right.", timeout_minutes=1.0, worktree=True):
        monkeypatch.setenv("FAKE_AGENT_MODE", mode)
        monkeypatch.setenv("FAKE_AGENT_REPLY", reply)
        cfg = core_config(
            project,
            runtime="fake",
            model="fake-model",
            timeout_minutes=timeout_minutes,
            runtimes={"fake": {"argv": [sys.executable, str(FAKE_CLI), "{prompt_file}"]}},
        )
        store = Store(project)
        ticket = store.create_ticket("adhoc", "1", "Demo", "Do the thing")
        if worktree:
            gitops.ensure_worktree(cfg, ticket)
        return cfg, store, ticket

    def calls():
        path = tmp_path / "rec" / "calls.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    return build, calls


def test_ok_writes_artifact_and_records_attempt(setup):
    build, calls = setup
    cfg, store, ticket = build()
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    artifact = Path(store.artifact_dir(ticket.id)) / "review-1-correctness.md"
    assert artifact.read_text(encoding="utf-8") == "VERDICT: PASS\n\nLooks right.\n"
    attempts = store.attempts(ticket.id)
    assert [(a["role"], a["runtime"], a["outcome"]) for a in attempts] == [("reviewer-correctness", "fake", "ok")]
    review = Path(calls()[0]["cwd"])
    assert review.parent == Path(store.state_dir) / "review", "a read-only role runs in a throwaway checkout (E-2)"
    assert not review.exists()
    assert "attempt.ok" in kinds(store, ticket.id)


def test_runner_crash_closes_the_attempt(setup, monkeypatch):
    from agent_factory.runtimes.command import CommandRuntime

    build, _ = setup
    cfg, store, ticket = build()

    def crash(self, *args, **kwargs):
        raise OSError(32, "capture file still locked")

    monkeypatch.setattr(CommandRuntime, "run", crash)
    with pytest.raises(OSError):
        agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    (attempt,) = store.attempts(ticket.id)
    assert attempt["outcome"] == "error" and attempt["ended_at"] is not None
    assert "attempt.error" in kinds(store, ticket.id)


def test_triage_runs_in_project_root_before_worktree_exists(setup):
    build, calls = setup
    cfg, store, ticket = build(reply="VERDICT: ACCEPT risk=low surfaces=none\n\nok", worktree=False)
    assert agent.run_role(cfg, store, ticket, "triager", 0) == ("ok", "ACCEPT")
    assert Path(calls()[0]["cwd"]) == Path(cfg.project_root)


def test_invalid_artifact_is_retried_once_with_feedback(setup):
    build, calls = setup
    cfg, store, ticket = build(mode="bad-then-good")
    assert agent.run_role(cfg, store, ticket, "reviewer-tests", 1) == ("ok", "PASS")
    assert [a["outcome"] for a in store.attempts(ticket.id)] == ["invalid", "ok"]
    prompts = [Path(c["argv"][0]).read_text(encoding="utf-8") for c in calls()]
    assert "Previous attempt rejected" not in prompts[0]
    assert "Previous attempt rejected" in prompts[1] and "first line must be" in prompts[1]


def test_invalid_twice_fails_without_artifact(setup):
    build, _ = setup
    cfg, store, ticket = build(reply="I think it is fine.")
    outcome, reason = agent.run_role(cfg, store, ticket, "signer", 1)
    assert outcome == "invalid" and "first line" in reason
    assert [a["outcome"] for a in store.attempts(ticket.id)] == ["invalid", "invalid"]
    assert not (Path(store.artifact_dir(ticket.id)) / "signoff.md").exists()
    assert "role.failed" in kinds(store, ticket.id)


def test_nonzero_exit_counts_as_failed_attempt(setup):
    build, _ = setup
    cfg, store, ticket = build(mode="fail")
    outcome, reason = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "invalid" and "exited with 3" in reason
    assert len(store.attempts(ticket.id)) == 2


def test_read_only_violation_is_detected_and_not_retried(setup):
    build, _ = setup
    cfg, store, ticket = build(mode="write")
    outcome, reason = agent.run_role(cfg, store, ticket, "reviewer-security", 1)
    # the fake writes into its cwd: the role's throwaway review checkout (E-2)
    assert outcome == "violation" and str(Path(store.state_dir) / "review" / "T1-reviewer-security-") in reason
    assert [a["outcome"] for a in store.attempts(ticket.id)] == ["violation"]
    assert not (Path(store.artifact_dir(ticket.id)) / "review-1-security.md").exists()


def test_read_only_violation_in_project_checkout_is_detected(setup):
    build, _ = setup
    cfg, store, ticket = build(mode="write", worktree=False)
    outcome, reason = agent.run_role(cfg, store, ticket, "planner", 0)
    assert outcome == "violation" and str(cfg.project_root) in reason


def test_implementer_may_write(setup):
    build, _ = setup
    cfg, store, ticket = build(mode="write", reply="VERDICT: READY\n\ndone")
    assert agent.run_role(cfg, store, ticket, "implementer", 1) == ("ok", "READY")
    assert (Path(ticket.worktree) / "pwned.txt").exists()
    assert (Path(store.artifact_dir(ticket.id)) / "build-1.md").exists()


def test_timeout_is_retried_once_then_reported(setup):
    build, _ = setup
    cfg, store, ticket = build(mode="sleep", timeout_minutes=0.05)
    outcome, reason = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "timeout" and "killed" in reason
    assert [a["outcome"] for a in store.attempts(ticket.id)] == ["timeout", "timeout"]


def test_usage_is_stored_with_the_attempt(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "claude")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nfine")
    from rt_support import make_shim

    shim = make_shim(tmp_path / "bin", "claude")
    cfg = core_config(project, runtime="claude", timeout_minutes=1, runtimes={"claude": {"binary": str(shim)}})
    store = Store(project)
    ticket = store.create_ticket("adhoc", "9", "Usage", "body")
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    usage = store.attempts(ticket.id)[0]["usage"]
    assert usage["cost_usd"] == 0.0123 and usage["input_tokens"] == 11

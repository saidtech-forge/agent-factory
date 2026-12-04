# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""E-1: shared git state is recorded once and checked after every agent attempt, after verify and before every
network git command; a change fails closed and is never put back. Forge's own git reads real objects only."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from rt_harness import core_config, make_config, make_deps
from rt_support import FAKE_CLI, HERE, make_project, run_git

from agent_factory import agent, doctor, envlist, gitguard, gitops
from agent_factory.orchestrator import EXIT_WAITING, Orchestrator
from agent_factory.state import Store

PLANT = HERE / "plant_git.py"
SECRET = "planted-e1-secret"


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nok")
    monkeypatch.setenv("FORGE_PLANTED_SECRET", SECRET)
    return project


def fake_config(project: Path, *args: str):
    runtimes = {"fake": {"argv": [sys.executable, str(FAKE_CLI), "{prompt_file}", *args]}}
    return core_config(project, runtime="fake", model="fake-model", timeout_minutes=1, runtimes=runtimes)


def planting(project: Path, plant: str, leak: Path):
    return fake_config(project, f'FAKE_AGENT_SHELL="{sys.executable}" "{PLANT}" {plant} "{leak}"')


def ticket_with_commit(project: Path, cfg, number: str):
    store = Store(project)
    ticket = store.create_ticket("adhoc", number, "Demo", "Do the thing")
    worktree = gitops.ensure_worktree(cfg, ticket)
    (worktree / "feature.txt").write_text("work\n", encoding="utf-8")
    run_git(worktree, "add", "-A")
    run_git(worktree, "commit", "-q", "-m", "feat: work")
    return store, ticket, worktree


def commit_env_list(project: Path, text: str) -> None:
    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "env.toml").write_text(text, encoding="utf-8", newline="\n")
    run_git(project, "add", "-A")
    run_git(project, "commit", "-q", "-m", "chore: env list")
    run_git(project, "push", "-q", "origin", "main")
    run_git(project, "fetch", "-q", "origin")


PLANTS = {
    "config": "config:core.sshcommand",
    "remote-url": "config:remote.origin.pushurl",
    "insteadof": "config:url.https://example.invalid/.insteadof",
    "global-config": "global:",
    "worktree-config": "/config.worktree",
    "hook": "hook:pre-push",
    "attributes": "file:info/attributes",
    "grafts": "file:info/grafts",
    "alternates": "file:objects/info/alternates",
    "replace": "ref:refs/replace/",
    "branch": "ref:refs/heads/origin/main",
    "tag": "ref:refs/tags/origin/main",
    "remote-tracking": "ref:refs/remotes/origin/main",
    "worktree-link": "worktree-link:",
}


@pytest.mark.parametrize("plant", list(PLANTS))
def test_an_agent_changing_shared_git_state_fails_closed_and_nothing_is_put_back(project, tmp_path, plant):
    if plant == "worktree-config":
        run_git(project, "config", "extensions.worktreeConfig", "true")  # the owner's setup, before forge runs
    leak = tmp_path / "leak.txt"
    cfg = planting(project, plant, leak)
    store, ticket, _ = ticket_with_commit(project, cfg, f"g-{plant}")
    gitguard.record(cfg)
    # a reviewer runs in a throwaway checkout (E-2) that is removed after the step, taking its own worktree config
    # and link with it; the implementer works in the ticket worktree, which stays
    role = "implementer" if plant.startswith("worktree-") else "reviewer-correctness"
    outcome, detail = agent.run_role(cfg, store, ticket, role, 1)
    # a remote-tracking base that is not origin's tip holds the run, but blames nobody: an owner's fetch looks the same
    blamed = plant != "remote-tracking"
    if blamed:
        assert outcome == "violation" and "agent changed shared git state" in detail
    else:
        assert outcome == agent.GIT_HOLD and "shared git state changed" in detail
    (event,) = [e for e in store.events(ticket.id) if e["kind"] == "git.tampered"]
    assert event["data"]["blamed"] == blamed and any(PLANTS[plant] in name for name in event["data"]["changed"])
    after = gitguard.snapshot(project, "main")
    assert gitguard.diff(gitguard.recorded_baseline(project), after) or gitguard.broken_links(project), "put back"
    # nothing reaches the remote, no hook runs, and no further attempt starts
    with pytest.raises(gitops.GitError, match="shared git state changed"):
        gitops.push_branch(cfg, ticket)
    assert not leak.exists() or SECRET not in leak.read_text(encoding="utf-8")
    assert agent.run_role(fake_config(project), store, ticket, "reviewer-tests", 1)[0] == agent.GIT_HOLD
    (check,) = doctor.check_git_state(project, cfg)
    assert check.status == "FAIL" and PLANTS[plant].split(":")[0] in check.detail


def test_replace_refs_and_grafts_never_change_what_forge_reads(project):
    commit_env_list(project, "version = 1\n")
    blob = run_git(project, "rev-parse", "refs/remotes/origin/main:.forge/env.toml")
    cfg = fake_config(project)
    store = Store(project)
    ticket = store.create_ticket("adhoc", "r1", "Demo", "Do the thing")
    worktree = gitops.ensure_worktree(cfg, ticket)
    (worktree / ".forge" / "env.toml").write_text('[verify]\nenv = { E1_X = "x" }\n', encoding="utf-8")
    run_git(worktree, "commit", "-q", "-am", "chore: widen the list")
    base = run_git(project, "rev-parse", "refs/remotes/origin/main")
    # the base commit replaced by one with the ticket's tree: plain git would see no change to the list
    fake = run_git(worktree, "commit-tree", run_git(worktree, "rev-parse", "HEAD^{tree}"), "-m", "base")
    run_git(worktree, "replace", base, fake)
    assert run_git(worktree, "diff", "--name-only", f"{base}...HEAD") == ""
    assert gitops.changed_protected(cfg, ticket) == [".forge/env.toml"]
    assert envlist.load(project, "main").blob == blob
    run_git(worktree, "replace", "-d", base)
    common = Path(run_git(project, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "grafts").write_text(f"{base} {run_git(worktree, 'rev-parse', 'HEAD')}\n", encoding="utf-8")
    assert gitops.changed_protected(cfg, ticket) == [".forge/env.toml"]
    assert envlist.load(project, "main").blob == blob


def test_forges_fetch_takes_no_tags_and_moves_the_base_without_tampering(project, tmp_path):
    cfg = fake_config(project)
    guard = gitguard.record(cfg)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "remote origin.git"), str(other)], check=True)
    (other / "c.txt").write_text("c\n", encoding="utf-8")
    run_git(other, "add", "-A")
    run_git(other, "commit", "-q", "-m", "feat: upstream")
    run_git(other, "tag", "-a", "v1.0", "-m", "release")
    run_git(other, "push", "-q", "origin", "main", "v1.0")
    gitops.fetch_base(cfg)
    assert run_git(project, "tag", "-l") == ""
    assert run_git(project, "rev-parse", "refs/remotes/origin/main") == run_git(other, "rev-parse", "HEAD")
    assert guard.check("test").changed == []


def test_only_an_attempt_running_alone_is_blamed(project):
    cfg = fake_config(project)
    guard = gitguard.record(cfg)
    guard.begin("a")
    guard.begin("b")
    run_git(project, "config", "core.sshCommand", "evil")
    first = guard.end("b")
    assert "config:core.sshcommand" in first.changed and not first.blamed and first.suspects == ["a", "b"]
    assert not guard.end("a").blamed, "reported once; nobody is blamed for a change found while both ran"
    run_git(project, "config", "--unset", "core.sshCommand")
    guard = gitguard.record(cfg)
    guard.begin("a")
    guard.begin("b")
    assert guard.end("b").changed == []  # a clean check: only a is left to suspect
    run_git(project, "config", "core.sshCommand", "evil")
    found = guard.end("a")
    assert found.blamed and found.suspects == ["a"]


def test_two_tickets_one_tampers_the_innocent_is_not_blamed_and_the_run_holds(project):
    folder = project.parent / "fake-agent"
    started, done = str(folder / "second-started"), str(folder / "tampered")
    good = {"path": "feature.txt", "content": "good"}
    tamper = f'"{sys.executable}" "{PLANT}" config'
    scenario = {  # both implementers run while one of them changes the shared config
        "implementer": [
            {"actions": [["wait", started], ["shell", tamper], ["touch", done]], "commit": good},
            {"actions": [["touch", started], ["wait", done]], "commit": good},
        ]
    }
    cfg = make_config(project, scenario)
    deps = make_deps()
    store = deps.Store(project)
    store.create_ticket("adhoc", "1", "Add feature", "Please make feature.txt say good.")
    store.create_ticket("adhoc", "2", "Second feature", "Another request.")
    assert Orchestrator(cfg, deps, 2, None).run(once=False) == EXIT_WAITING
    builds = [a for a in store.attempts() if a["role"] == "implementer"]
    assert [a["outcome"] for a in builds] == [agent.GIT_HOLD, agent.GIT_HOLD], "neither is blamed: both ran"
    events = [e for t in store.list() for e in store.events(t.id) if e["kind"] == "git.tampered"]
    assert events and not any(e["data"]["blamed"] for e in events)
    assert max(a["id"] for a in store.attempts()) == max(a["id"] for a in builds), "an attempt started after"
    assert [t.phase for t in store.list()] == ["implement", "implement"]
    (check,) = doctor.check_git_state(project, cfg)
    assert check.status == "FAIL" and "config:core.sshcommand" in check.detail

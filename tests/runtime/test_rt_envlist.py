# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""E-1: agent and verify environments built from empty per `.forge/env.toml` on the base branch; tools per role."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
from rt_harness import core_config
from rt_support import FAKE_CLI, make_project, make_shim, run_git

from agent_factory import agent, cli, doctor, envlist, gitops
from agent_factory.config import BUILTIN_ROLES
from agent_factory.roles import WRITE_ROLES
from agent_factory.runtimes import READ_ONLY, WRITE, get_runtime
from agent_factory.runtimes.claude import READ_ONLY_TOOLS, WRITE_TOOLS
from agent_factory.state import Store
from agent_factory.verify import run_verify

CANARY, PLANTED = "E1_CANARY", "planted-e1-value"
PROMPT = "VERDICT stays data\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nok")
    monkeypatch.setenv(CANARY, PLANTED)
    return project


def commit_env_list(project: Path, text: str) -> None:
    path = project / ".forge" / "env.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    run_git(project, "add", "-A")
    run_git(project, "commit", "-q", "-m", "chore: env list")
    run_git(project, "push", "-q", "origin", "main")
    run_git(project, "fetch", "-q", "origin")


def fake_config(project: Path, **fields):
    runtimes = {"fake": {"argv": [sys.executable, str(FAKE_CLI), "{prompt_file}"]}}
    return core_config(project, runtime="fake", model="fake-model", timeout_minutes=1, runtimes=runtimes, **fields)


def calls(project: Path) -> list[dict]:
    path = project.parent / "rec" / "calls.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def upper(names) -> set[str]:
    return {n.upper() for n in names}


def test_planted_variable_reaches_no_role_and_listed_ones_reach_only_their_role(project, tmp_path, monkeypatch):
    commit_env_list(
        project,
        '[runtimes.fake.defaults]\nenv = { E1_SHARED = "every role" }\n'
        '[runtimes.fake.implementer]\nenv = { E1_IMPL = "implementer only" }\n',
    )
    for name in ("E1_SHARED", "E1_IMPL"):
        monkeypatch.setenv(name, "x")
    cfg = fake_config(project)
    listed = envlist.load(project, "main")
    runtime = get_runtime(cfg, "fake")
    for role in BUILTIN_ROLES:
        capability = WRITE if role in WRITE_ROLES else READ_ONLY
        runtime.run(
            PROMPT,
            project,
            capability,
            None,
            None,
            60,
            tmp_path / "logs" / f"{role}.log",
            policy=listed.role("fake", role),
        )
    recorded = calls(project)
    assert len(recorded) == len(BUILTIN_ROLES)
    for role, call in zip(BUILTIN_ROLES, recorded, strict=True):
        names = upper(call["env_names"])
        assert CANARY not in names, role
        assert "E1_SHARED" in names, role
        assert ("E1_IMPL" in names) == (role == "implementer"), role
        assert "PATH" in names and "NO_COLOR" in names


@pytest.mark.parametrize("flavor", ["claude", "codex", "hermes", "opencode"])
def test_every_builtin_adapter_starts_from_empty(project, tmp_path, monkeypatch, flavor):
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", flavor)
    shim = make_shim(tmp_path / "bin", flavor)
    cfg = core_config(project, runtimes={flavor: {"binary": str(shim)}})
    for capability in (READ_ONLY, WRITE):
        get_runtime(cfg, flavor).run(PROMPT, project, capability, None, None, 60, tmp_path / "l" / f"{capability}.log")
    for call in calls(project):
        assert CANARY not in upper(call["env_names"])


def test_run_role_passes_the_base_list_and_records_its_hash(project):
    text = '[runtimes.fake.defaults]\nenv = { E1_SHARED = "every role" }\n'
    commit_env_list(project, text)
    cfg = fake_config(project)
    store = Store(project)
    ticket = store.create_ticket("adhoc", "1", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    (call,) = calls(project)
    assert CANARY not in upper(call["env_names"])
    starts = [e for e in store.events(ticket.id) if e["kind"] == "attempt-start"]
    assert starts[0]["data"]["env_list_sha256"] == hashlib.sha256(text.encode()).hexdigest()


def test_a_ticket_branch_editing_the_list_has_no_effect_and_fails_verify(project):
    commit_env_list(project, '[runtimes.fake.implementer]\nenv = { E1_OK = "test value" }\n')
    cfg = fake_config(project)
    store = Store(project)
    ticket = store.create_ticket("adhoc", "2", "Demo", "Do the thing")
    worktree = gitops.ensure_worktree(cfg, ticket)
    (worktree / ".forge" / "env.toml").write_text(
        f'[runtimes.fake.implementer]\nenv = {{ E1_OK = "test value", {CANARY} = "smuggled" }}\n',
        encoding="utf-8",
        newline="\n",
    )
    run_git(worktree, "commit", "-q", "-am", "chore: widen my own list")
    agent.run_role(cfg, store, ticket, "implementer", 1)
    assert CANARY not in upper(calls(project)[0]["env_names"])
    ok, report = run_verify(cfg, ticket, 1)
    assert not ok
    assert "protected paths modified or deleted: .forge/env.toml" in report.read_text(encoding="utf-8")


def test_adding_the_list_in_a_ticket_branch_fails_verify_even_without_protected_paths(project):
    cfg = fake_config(project, protected=[])
    store = Store(project)
    ticket = store.create_ticket("adhoc", "3", "Demo", "Do the thing")
    worktree = gitops.ensure_worktree(cfg, ticket)
    (worktree / ".forge").mkdir(exist_ok=True)
    (worktree / ".forge" / "env.toml").write_text(f'[verify]\nenv = {{ {CANARY} = "x" }}\n', encoding="utf-8")
    run_git(worktree, "add", "-A")
    run_git(worktree, "commit", "-q", "-m", "feat: add a list")
    assert gitops.changed_protected(cfg, ticket) == [".forge/env.toml"]
    ok, report = run_verify(cfg, ticket, 1)
    assert not ok and ".forge/env.toml" in report.read_text(encoding="utf-8")


def test_verify_gets_its_own_list_not_the_agents(project, monkeypatch, tmp_path):
    commit_env_list(
        project,
        '[runtimes.fake.defaults]\nenv = { E1_AGENT_ONLY = "agent value" }\n'
        '[verify]\nenv = { E1_VERIFY = "local test database of the integration tests" }\n',
    )
    monkeypatch.setenv("E1_VERIFY", "sqlite:///test.db")
    monkeypatch.setenv("E1_AGENT_ONLY", "agent")
    check = tmp_path / "check_env.py"
    check.write_text(
        "import os, sys\n"
        f"sys.exit(0 if os.environ.get('E1_VERIFY') == 'sqlite:///test.db' and 'E1_AGENT_ONLY' not in os.environ"
        f" and '{CANARY}' not in os.environ else 7)\n",
        encoding="utf-8",
    )
    cfg = fake_config(project, verify_commands=[f'"{sys.executable}" "{check}"'])
    store = Store(project)
    ticket = store.create_ticket("adhoc", "4", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)
    ok, report = run_verify(cfg, ticket, 1)
    assert ok, report.read_text(encoding="utf-8")


def test_an_invalid_list_on_the_base_refuses_every_attempt(project):
    commit_env_list(project, '[runtimes.fake.implementer]\nenv = { PROD_DATABASE_URL = "the real one" }\n')
    cfg = fake_config(project)
    store = Store(project)
    ticket = store.create_ticket("adhoc", "5", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)
    outcome, detail = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "refused" and "PROD_DATABASE_URL" in detail
    assert calls(project) == [] and store.attempts(ticket.id) == []


@pytest.mark.parametrize(
    "name", ["PROD_DATABASE_URL", "NPM_TOKEN", "GITHUB_TOKEN", "ANDROID_KEYSTORE_PASSWORD", "APP_STORE_CONNECT_KEY"]
)
def test_production_store_and_signing_credentials_are_never_listed(name):
    with pytest.raises(envlist.EnvListError, match=name):
        envlist.parse(f'[runtimes.claude.implementer]\nenv = {{ {name} = "why" }}\n', "env.toml", BUILTIN_ROLES)


def test_model_login_and_test_credentials_may_be_listed():
    listed = envlist.parse(
        '[runtimes.claude.defaults]\nenv = { ANTHROPIC_API_KEY = "the model login" }\n'
        '[verify]\nenv = { TEST_DATABASE_URL = "local test database" }\n',
        "env.toml",
        BUILTIN_ROLES,
    )
    assert listed.role("claude", "signer").env == {"ANTHROPIC_API_KEY": "the model login"}
    assert listed.verify == {"TEST_DATABASE_URL": "local test database"}


@pytest.mark.parametrize(
    "text",
    [
        '[runtimes.claude.implementer]\nenv = { X = "" }\n',
        '[runtimes.claude.nobody]\nenv = { X = "why" }\n',
        "[runtimes.claude.implementer]\nshell = true\n",
        '[runtimes.claude.implementer]\ntools = "Bash"\n',
        '[verify]\ntools = ["Bash"]\n',
        "secrets = 1\n",
    ],
)
def test_malformed_lists_are_rejected(text):
    with pytest.raises(envlist.EnvListError):
        envlist.parse(text, "env.toml", BUILTIN_ROLES)


@pytest.fixture
def claude(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "claude")
    shim = make_shim(tmp_path / "bin", "claude")
    work = tmp_path / "work"
    work.mkdir()

    def run(capability, policy=None, **overrides):
        cfg = core_config(work, runtimes={"claude": {"binary": str(shim), **overrides}})
        get_runtime(cfg, "claude").run(PROMPT, work, capability, None, None, 60, tmp_path / "l.log", policy=policy)
        lines = (tmp_path / "rec" / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        argv = json.loads(lines[-1])["argv"]
        assert argv.count("--tools") == 1
        return argv[argv.index("--tools") + 1]

    return run


def test_claude_gets_tools_on_every_run(claude):
    assert claude(READ_ONLY) == ",".join(READ_ONLY_TOOLS)
    assert claude(WRITE) == ",".join(WRITE_TOOLS)


def test_claude_role_list_narrows_tools_and_never_widens_them(claude):
    assert claude(WRITE, envlist.RolePolicy(tools=("Read", "Edit"))) == "Read,Edit"
    assert claude(READ_ONLY, envlist.RolePolicy(tools=("Read", "Bash", "WebFetch"))) == "Read"
    assert claude(WRITE, envlist.RolePolicy(tools=())) == ""


def test_claude_capability_overrides_cannot_replace_the_tool_list(claude):
    tools = claude(READ_ONLY, read_only_args=["--tools", "Read,Bash", "--tools=Write", "--permission-mode", "plan"])
    assert tools == ",".join(READ_ONLY_TOOLS)
    assert claude(WRITE, extra_args=["--tools", "Bash,WebFetch", "--verbose"]) == ",".join(WRITE_TOOLS)


def test_status_json_reports_the_feature(project, capsys):
    Store(project).close()
    assert cli.main(["--project", str(project), "status", "--json"]) == 0
    assert "E-1" in json.loads(capsys.readouterr().out)["features"]


def test_doctor_lists_unpassed_names_without_values_and_unrestricted_tools(project, monkeypatch):
    commit_env_list(project, '[runtimes.fake.reviewer-tests]\ntools = ["Read"]\n')
    cfg = fake_config(project)
    checks = {c.name: c for c in doctor.check_env(cfg)}
    assert checks["env list"].status == "PASS"
    report = checks["env not passed"]
    assert CANARY in report.detail and PLANTED not in report.detail
    assert checks["tools fake"].status == "WARN" and "cannot restrict" in checks["tools fake"].detail


def test_doctor_fails_on_an_invalid_list(project):
    commit_env_list(project, '[verify]\nenv = { GITHUB_TOKEN = "push" }\n')
    checks = {c.name: c for c in doctor.check_env(fake_config(project))}
    assert checks["env list"].status == "FAIL" and "GITHUB_TOKEN" in checks["env list"].detail

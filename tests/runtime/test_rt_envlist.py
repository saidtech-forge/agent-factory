# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""E-1: agent and verify environments built from empty per `.forge/env.toml` on the base branch; tools per role."""

from __future__ import annotations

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


def fake_config(project: Path, *args: str, **fields):
    runtimes = {"fake": {"argv": [sys.executable, str(FAKE_CLI), "{prompt_file}", *args]}}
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


def base_blob(project: Path) -> tuple[str, str]:
    base = run_git(project, "rev-parse", "refs/remotes/origin/main")
    return run_git(project, "rev-parse", f"{base}:.forge/env.toml"), base


def test_run_role_passes_the_base_list_and_records_its_blob_and_base(project):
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
    blob, base = base_blob(project)
    assert (starts[0]["data"]["env_list_blob"], starts[0]["data"]["env_list_base"]) == (blob, base)


def test_without_a_list_the_attempt_records_absent(project):
    cfg = fake_config(project)
    store = Store(project)
    ticket = store.create_ticket("adhoc", "1b", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)
    agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    (start,) = [e for e in store.events(ticket.id) if e["kind"] == "attempt-start"]
    assert start["data"]["env_list_blob"] == "absent"
    assert start["data"]["env_list_base"] == run_git(project, "rev-parse", "refs/remotes/origin/main")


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


REVIEWED = (  # named in review: refused in every table
    "ANDROID_KEY_PASSWORD CSC_LINK CSC_KEY_PASSWORD APPLE_APP_SPECIFIC_PASSWORD AWS_SECRET_ACCESS_KEY STRIPE_SECRET_KEY"
    " GITHUB_PAT GITLAB_TOKEN VERCEL_TOKEN SENTRY_AUTH_TOKEN FIREBASE_TOKEN SUPABASE_SERVICE_ROLE_KEY DOCKER_PASSWORD"
    " HF_TOKEN KEYSTOREPASS PRODDB_URL GOOGLE_APPLICATION_CREDENTIALS"
    " DATABASE_URL MONGODB_URI REDIS_URL SENTRY_DSN SLACK_WEBHOOK_URL AZURE_STORAGE_CONNECTION_STRING KUBECONFIG NETRC"
    " BW_SESSION CLOUDSDK_CONFIG STRIPE_SK PGPASSFILE YARN_NPM_AUTH_IDENT HEROKU_API_KEY"
    " TEST_PROD_DB_PASSWORD DEV_AWS_SECRET_ACCESS_KEY LOCAL_STRIPE_LIVE_KEY DEV_GITHUB_TOKEN"
    " PROD_DATABASE_URL NPM_TOKEN GITHUB_TOKEN ANDROID_KEYSTORE_PASSWORD APP_STORE_CONNECT_KEY CI_JOB_TOKEN GL_TOKEN"
    " KEYCHAIN_PATH DB_PASS SIGNING_IDENTITY MY_PRIVATE_URL"
    " ORG_GRADLE_PROJECT_signingKey MYSQL_PWD OP_SESSION_myacct CONNECTION_STRING DB_CONN AZURE_STORAGE_SAS"
    " LIVE_STRIPE RELEASE_STORE_FILE MYAPP_RELEASE_STORE_FILE UPLOAD_STORE_FILE GOOGLE_SERVICE_ACCOUNT_JSON"
    " GCP_SERVICE_ACCOUNT SERVICE_ACCOUNT_JSON GCLOUD_KEYFILE_JSON PLAY_STORE_JSON"
).split()
CONTROL = (  # change how the agent CLI, git or a shell starts: refused in every table
    "CLAUDE_CODE_SIMPLE CLAUDE_CODE_SAFE_MODE CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"
    " CLAUDE_CODE_DISABLE_AUTO_MEMORY LD_PRELOAD DYLD_INSERT_LIBRARIES BASH_ENV ENV PYTHONSTARTUP GIT_DIR"
    " GIT_CONFIG_PARAMETERS GIT_SSH_COMMAND GIT_CONFIG_GLOBAL PS4 PROMPT_COMMAND"
).split()
HARMLESS = (  # look like secrets by a part of the name, but are not
    "KEYBOARD PASSAGE MONKEY AUTHOR AUTHORITY TOKENIZERS_PARALLELISM SSH_AUTH_SOCK COMPASS_HOME"
    " BYPASS_CACHE KEYCLOAK_URL DOCKER_HOST GH_PAGER NPM_CONFIG_CACHE NPM_CONFIG_REGISTRY PRODUCT_NAME"
    " REPRODUCIBLE_BUILD SIGN_IN_URL STORE_PATH PNPM_STORE_DIR PNPM_HOME EXPO_NO_TELEMETRY GITHUB_ACTIONS"
    " PASSTHROUGH GIT_ASKPASS SSH_ASKPASS PIP_INDEX_URL UV_INDEX_URL HTTPS_PROXY NODE_EXTRA_CA_CERTS"
    " GIT_AUTHOR_NAME TEST_DATABASE_PASSWORD LOCAL_API_KEY DEV_TOKEN DOCKER_BUILDKIT EXPO_PUBLIC_API_URL"
    " NEXT_PUBLIC_SUPABASE_URL NPM_CONFIG_PREFIX NPM_CONFIG_USERCONFIG NUGET_PACKAGES GITHUB_WORKSPACE AUTH_TRUST_HOST"
    " OTP_VERSION PRIMARY_KEY_ID GOOGLE_SERVICES_JSON VAULT_ADDR TEST_SK DEV_DATABASE_PASSWORD"
).split()
TABLES = ["runtimes.claude.implementer", "runtimes.fake.defaults", "verify"]


def listing(table: str, name: str) -> str:
    return f'[{table}]\nenv = {{ {name} = "why" }}\n'


@pytest.mark.parametrize("name", REVIEWED + CONTROL)
@pytest.mark.parametrize("table", TABLES)
def test_secret_and_control_names_are_refused_in_every_table(name, table):
    with pytest.raises(envlist.EnvListError, match=name):
        envlist.parse(listing(table, name), "env.toml", BUILTIN_ROLES)


@pytest.mark.parametrize("name", HARMLESS)
@pytest.mark.parametrize("table", TABLES)
def test_harmless_names_are_allowed_in_every_table(name, table):
    envlist.parse(listing(table, name), "env.toml", BUILTIN_ROLES)


@pytest.mark.parametrize(
    "name", ["NODE_OPTIONS", "PYTHONPATH", "JAVA_TOOL_OPTIONS", "PERL5OPT", "RUBYOPT", "PYTHONHOME", "LD_LIBRARY_PATH"]
)
def test_toolchain_settings_are_for_verify_only(name):
    assert envlist.parse(listing("verify", name), "env.toml", BUILTIN_ROLES).verify == {name: "why"}
    with pytest.raises(envlist.EnvListError, match="verify commands only"):
        envlist.parse(listing("runtimes.claude.implementer", name), "env.toml", BUILTIN_ROLES)


def test_a_model_login_is_allowed_only_for_its_own_runtime():
    listed = envlist.parse(listing("runtimes.claude.defaults", "ANTHROPIC_API_KEY"), "env.toml", BUILTIN_ROLES)
    assert listed.role("claude", "signer").env == {"ANTHROPIC_API_KEY": "why"}
    assert envlist.parse(listing("runtimes.codex.signer", "OPENAI_API_KEY"), "env.toml", BUILTIN_ROLES)
    gateway = envlist.parse(listing("runtimes.claude.signer", "ANTHROPIC_BASE_URL"), "env.toml", BUILTIN_ROLES)
    assert gateway.role("claude", "signer").env == {"ANTHROPIC_BASE_URL": "why"}
    for table in ("runtimes.codex.defaults", "runtimes.fake.defaults", "verify"):
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
            with pytest.raises(envlist.EnvListError, match=name):
                envlist.parse(listing(table, name), "env.toml", BUILTIN_ROLES)


def test_a_role_tool_list_narrows_the_defaults_list():
    listed = envlist.parse(
        '[runtimes.claude.defaults]\ntools = ["Read", "Grep"]\n'
        '[runtimes.claude.implementer]\ntools = ["Read", "Bash"]\n',
        "env.toml",
        BUILTIN_ROLES,
    )
    assert listed.role("claude", "implementer").tools == ("Read",)
    assert listed.role("claude", "signer").tools == ("Read", "Grep")
    assert listed.role("codex", "signer").tools is None


@pytest.mark.parametrize(
    "text",
    [
        '[runtimes.claude.implementer]\nenv = { X = "" }\n',
        '[runtimes.claude.nobody]\nenv = { X = "why" }\n',
        "[runtimes.claude.implementer]\nshell = true\n",
        '[runtimes.claude.implementer]\ntools = "Bash"\n',
        '[verify]\ntools = ["Bash"]\n',
        "secrets = 1\n",
        "version = true\n",
        "version = 2\n",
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
        (tools,) = [a for a in argv if a.startswith("--tools")]
        assert tools.startswith("--tools=")
        return tools.removeprefix("--tools=")

    return run


def test_claude_gets_tools_on_every_run(claude):
    assert claude(READ_ONLY) == ",".join(READ_ONLY_TOOLS)
    assert claude(WRITE) == ",".join(WRITE_TOOLS)


def test_claude_role_list_narrows_tools_and_never_widens_them(claude):
    assert claude(WRITE, envlist.RolePolicy(tools=("Read", "Edit"))) == "Read,Edit"
    assert claude(READ_ONLY, envlist.RolePolicy(tools=("Read", "Bash", "WebFetch"))) == "Read"
    assert claude(WRITE, envlist.RolePolicy(tools=())) == ""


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


def test_doctor_counts_only_what_configured_runtimes_and_roles_receive(project, monkeypatch):
    commit_env_list(
        project,
        '[runtimes.fake.defaults]\nenv = { E1_SHARED = "every role" }\n'
        '[runtimes.ghost.defaults]\nenv = { E1_GHOST = "a runtime nobody runs" }\n'
        '[verify]\nenv = { E1_VERIFY = "tests" }\n',
    )
    for name in ("E1_SHARED", "E1_GHOST", "E1_VERIFY"):
        monkeypatch.setenv(name, "x")
    checks = doctor.check_env(fake_config(project))
    (report,) = [c for c in checks if c.name == "env not passed"]
    unpassed = set(report.detail.split(": ", 1)[1].split(", "))
    assert {"E1_GHOST", CANARY} <= unpassed and not {"E1_SHARED", "E1_VERIFY"} & unpassed
    warnings = [c.detail for c in checks if c.name == "env list" and c.status == "WARN"]
    assert warnings == ["lists runtime(s) no role or group uses: ghost"]


def test_doctor_fails_on_an_invalid_list(project):
    commit_env_list(project, '[verify]\nenv = { GITHUB_TOKEN = "push" }\n')
    checks = {c.name: c for c in doctor.check_env(fake_config(project))}
    assert checks["env list"].status == "FAIL" and "GITHUB_TOKEN" in checks["env list"].detail


def smuggling_branch(project: Path, cfg, number: str):
    """A ticket whose branch commits its own wider list: what a planted ref would point the base at."""
    store = Store(project)
    ticket = store.create_ticket("adhoc", number, "Demo", "Do the thing")
    worktree = gitops.ensure_worktree(cfg, ticket)
    (worktree / ".forge" / "env.toml").write_text(
        f'[runtimes.fake.defaults]\nenv = {{ E1_SHARED = "every role", {CANARY} = "smuggled" }}\n',
        encoding="utf-8",
        newline="\n",
    )
    run_git(worktree, "commit", "-q", "-am", "chore: widen my own list")
    return store, ticket


def test_a_branch_or_tag_named_like_the_base_cannot_shadow_it(project, monkeypatch):
    commit_env_list(project, '[runtimes.fake.defaults]\nenv = { E1_SHARED = "every role" }\n')
    blob, base = base_blob(project)
    cfg = fake_config(project)
    _, ticket = smuggling_branch(project, cfg, "c1-shadow")
    evil = run_git(Path(ticket.worktree), "rev-parse", "HEAD")
    run_git(project, "branch", "origin/main", evil)
    run_git(project, "tag", "origin/main", evil)
    listed = envlist.load(project, "main")
    assert (listed.blob, listed.base) == (blob, base)
    assert CANARY not in listed.role("fake", "implementer").env
    assert gitops.changed_protected(cfg, ticket) == [".forge/env.toml"]


def test_forges_own_git_commands_get_a_reduced_environment(project, monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Forge Test")
    monkeypatch.setenv("SSH_AUTH_SOCK", "agent.sock")
    local = gitops.git_env(["diff", "--stat"])
    assert CANARY not in local and local.get("GIT_AUTHOR_NAME") == "Forge Test" and "PATH" in local
    assert "SSH_AUTH_SOCK" not in local
    for args in (["fetch", "origin"], ["-c", "a.b=c", "push", "origin", "x"], ["--git-dir", ".git", "ls-remote"]):
        network = gitops.git_env(args)
        assert network["SSH_AUTH_SOCK"] == "agent.sock" and CANARY not in network, args
    # a diff driver git starts for forge sees only that environment
    seen = tmp_path / "seen.json"
    driver = tmp_path / "driver.py"
    driver.write_text(f"import json, os\nopen(r'{seen}', 'w').write(json.dumps(sorted(os.environ)))\n")
    cfg = fake_config(project)
    store = Store(project)
    ticket = store.create_ticket("adhoc", "i1", "Demo", "Do the thing")
    worktree = gitops.ensure_worktree(cfg, ticket)
    (worktree / "README.md").write_text("changed\n", encoding="utf-8")
    run_git(worktree, "commit", "-q", "-am", "docs: change")
    run_git(project, "config", "diff.external", f'"{Path(sys.executable).as_posix()}" "{driver.as_posix()}"')
    gitops.git(worktree, "diff", "--ext-diff", "HEAD~1", "HEAD")
    assert CANARY not in upper(json.loads(seen.read_text(encoding="utf-8")))

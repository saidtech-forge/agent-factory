# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Context economy P1.1: deterministic preflight before every paid attempt, on the real store and fake CLIs.

Every failure class seen in the sandbox run (read-only worktree, held git index.lock, missing verify tool,
unreachable or logged-out runtime) is refused before the runtime is spawned: no attempt row, no price. Also the
fast-fail timeout per task weight and the wasted-attempt share reported by `forge budget`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from rt_support import FAKE_CLI, make_project, run_git

from agent_factory import agent, gitops, preflight, roles
from agent_factory.config import parse_config
from agent_factory.ext import budget
from agent_factory.state import Store, utcnow

EXE = sys.executable.replace("\\", "/")
CLI = str(FAKE_CLI).replace("\\", "/")
GONE = str(Path(sys.executable).parent / "no-such-agent-cli.exe").replace("\\", "/")
READY = "VERDICT: READY\n\nDone."


def runtime_table(name: str, mode: str = "reply", *, binary: str = EXE, extra: str = "") -> str:
    return f"[runtimes.{name}]\nargv = ['{binary}', '{CLI}', '{{prompt_file}}', 'FAKE_AGENT_MODE={mode}']\n{extra}"


def member(name: str, runtime: str) -> str:
    return f'{{ name = "{name}", runtime = "{runtime}" }}'


@pytest.fixture(autouse=True)
def _fresh_cache():
    preflight.clear_cache()
    yield
    preflight.clear_cache()


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nLooks right.")
    return project


def setup(project: Path, text: str, **fields):
    text = runtime_table("good") + text
    cfg = dataclasses.replace(parse_config(project, text), preflight_lock_wait_seconds=0, **fields)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)
    return cfg, store, store.get(ticket.id)


def agent_called(project: Path) -> bool:
    return (project.parent / "rec" / "calls.jsonl").exists()


def assert_refused(store, ticket, check: str) -> dict:
    assert store.attempts(ticket.id) == [], "a refused attempt has no row and no price"
    (event,) = store.events(ticket.id, "preflight.failed")
    assert event["data"]["check"] == check
    return event["data"]


@contextlib.contextmanager
def read_only(path: Path):
    """Deny creating files in `path` (an ACL deny on Windows, where a directory's read-only bit is ignored; only
    add-file/add-subdirectory: a generic W deny would also deny SYNCHRONIZE and so any use of the directory)."""
    if os.name == "nt":
        grant = ["icacls", str(path), "/deny", "*S-1-1-0:(OI)(CI)(WD,AD)"]
        subprocess.run(grant, check=True, capture_output=True)
        try:
            yield
        finally:
            subprocess.run(["icacls", str(path), "/remove:d", "*S-1-1-0"], check=True, capture_output=True)
        return
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    mode = path.stat().st_mode
    path.chmod(0o555)
    try:
        yield
    finally:
        path.chmod(mode)


def git_dir(worktree: Path) -> Path:
    return Path(run_git(worktree, "rev-parse", "--absolute-git-dir"))


# ---------------------------------------------------------------- refused before spawn


@pytest.mark.parametrize("where", ["worktree", "git dir"])
def test_a_read_only_checkout_is_refused_before_spawn(project, monkeypatch, where):
    monkeypatch.setenv("FAKE_AGENT_REPLY", READY)
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n')
    target = Path(ticket.worktree) if where == "worktree" else git_dir(Path(ticket.worktree))
    with read_only(target):
        outcome, detail = agent.run_role(cfg, store, ticket, "implementer", 1)
    assert outcome == "refused" and "is not writable" in detail
    data = assert_refused(store, ticket, "worktree")
    assert Path(data["path"]) == target
    assert not agent_called(project)
    assert store.last_event(ticket.id, "role.failed")["data"]["outcome"] == "refused"


def test_an_index_lock_held_by_a_live_git_is_reported_and_never_removed(project, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_REPLY", READY)
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n')
    lock = git_dir(Path(ticket.worktree)) / "index.lock"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setattr(preflight, "git_processes", lambda: [4242])
    outcome, detail = agent.run_role(cfg, store, ticket, "implementer", 1)
    assert outcome == "refused" and "live git process(es) 4242" in detail
    data = assert_refused(store, ticket, "index-lock")
    assert data["holders"] == [4242] and Path(data["path"]) == lock
    assert lock.exists(), "a lock with a live git process is never deleted"
    assert not agent_called(project)


def test_an_index_lock_with_an_unknown_holder_is_not_removed(project, monkeypatch):
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n')
    lock = git_dir(Path(ticket.worktree)) / "index.lock"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setattr(preflight, "git_processes", lambda: None)  # the process list cannot be read
    assert agent.run_role(cfg, store, ticket, "implementer", 1)[0] == "refused"
    assert lock.exists() and assert_refused(store, ticket, "index-lock")["holders"] is None


def test_a_stale_index_lock_without_any_git_process_is_removed_and_the_attempt_runs(project, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_REPLY", READY)
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n')
    lock = git_dir(Path(ticket.worktree)) / "index.lock"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setattr(preflight, "git_processes", lambda: [])
    agent.run_role(cfg, store, ticket, "implementer", 1)
    assert not lock.exists() and agent_called(project)
    assert store.last_event(ticket.id, "preflight.lock-removed")["data"]["path"] == str(lock)
    assert len(store.attempts(ticket.id)) == 1 and not store.events(ticket.id, "preflight.failed")


def test_a_missing_verify_tool_is_refused_before_spawn(project, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_REPLY", READY)
    commands = [f'"{sys.executable}" -c "pass"', "FOO=1 forge-missing-tool-p11 run -q && echo done"]
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n', verify_commands=commands)
    outcome, detail = agent.run_role(cfg, store, ticket, "implementer", 1)
    assert outcome == "refused" and "forge-missing-tool-p11" in detail
    assert assert_refused(store, ticket, "tools")["missing"] == ["forge-missing-tool-p11"]
    assert not agent_called(project)


def test_preflight_tools_adds_required_tools(project):
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n', preflight_tools=["no-such-tool-x"])
    assert agent.run_role(cfg, store, ticket, "implementer", 1)[0] == "refused"
    assert assert_refused(store, ticket, "tools")["missing"] == ["no-such-tool-x"]


def test_an_unreachable_runtime_is_refused_before_spawn(project):
    text = runtime_table("gone", binary=GONE) + '[roles.reviewer-correctness]\nruntime = "gone"\n'
    cfg, store, ticket = setup(project, text)
    outcome, detail = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "refused" and "runtime gone is not reachable" in detail
    assert assert_refused(store, ticket, "runtime")["reason"].startswith("runtime gone")
    assert store.member_health() == {}


def test_an_unreachable_member_moves_to_the_next_member_without_an_attempt(project):
    text = (
        runtime_table("gone", binary=GONE)
        + f"[groups.g]\nmembers = [{member('a', 'gone')}, {member('b', 'good')}]\n"
        + '[roles.reviewer-correctness]\ngroup = "g"\n'
    )
    cfg, store, ticket = setup(project, text)
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    assert [(a["member"], a["outcome"]) for a in store.attempts(ticket.id)] == [("b", "ok")]
    assert store.last_event(ticket.id, "preflight.failed")["data"]["member"] == "a"
    health = store.member_health()["a"]
    assert (health["state"], health["failure_class"]) == ("cooling", "unavailable")
    # the next step skips the cooling member: it is never tried again
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    assert len(store.events(ticket.id, "preflight.failed")) == 1


def test_a_failing_auth_check_blocks_the_member_and_the_group_moves_on(project):
    auth = f"auth_argv = ['{EXE}', '-c', 'import sys; sys.exit(\"Not logged in\")']\n"
    text = (
        runtime_table("locked", extra=auth)
        + f"[groups.g]\nmembers = [{member('a', 'locked')}, {member('b', 'good')}]\n"
        + '[roles.reviewer-correctness]\ngroup = "g"\n'
    )
    cfg, store, ticket = setup(project, text)
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    data = store.last_event(ticket.id, "preflight.failed")["data"]
    assert data["check"] == "auth" and "Not logged in" in data["reason"]
    assert store.member_health()["a"]["state"] == "blocked"
    assert [a["member"] for a in store.attempts(ticket.id)] == ["b"]


def test_a_passing_auth_check_lets_the_attempt_run(project):
    auth = f"auth_argv = ['{EXE}', '-c', 'print(\"Logged in\")']\n"
    text = runtime_table("ok-auth", extra=auth) + '[roles.reviewer-correctness]\nruntime = "ok-auth"\n'
    cfg, store, ticket = setup(project, text)
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    assert not store.events(ticket.id, "preflight.failed")


def test_the_auth_check_runs_with_the_attempts_env(project, monkeypatch):
    # E-1: the probe gets exactly the environment of the attempt it guards: the role's list, nothing inherited
    monkeypatch.setenv("FORGE_P11_LOGIN", "yes")
    monkeypatch.setenv("FORGE_P11_UNLISTED", "yes")
    probe = (
        "import os, sys; sys.exit(0 if os.environ.get('FORGE_P11_LOGIN') == 'yes'"
        " and 'FORGE_P11_UNLISTED' not in os.environ else 'Not logged in')"
    )
    table = (
        f"[runtimes.envauth]\nargv = ['{EXE}', '{CLI}', '{{prompt_file}}']\nauth_argv = ['{EXE}', '-c', \"{probe}\"]\n"
    )
    env_list = project / ".forge" / "env.toml"
    env_list.parent.mkdir(exist_ok=True)
    env_list.write_text('[runtimes.envauth.defaults]\nenv = { FORGE_P11_LOGIN = "test login" }\n', encoding="utf-8")
    run_git(project, "add", "-A")
    run_git(project, "commit", "-q", "-m", "chore: env list")
    run_git(project, "push", "-q", "origin", "main")
    cfg, store, ticket = setup(project, table + '[roles.reviewer-correctness]\nruntime = "envauth"\n')
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    assert not store.events(ticket.id, "preflight.failed")


def test_preflight_can_be_turned_off(project):
    cfg, store, ticket = setup(
        project, runtime_table("gone", binary=GONE) + '[roles.reviewer-correctness]\nruntime = "gone"\n'
    )
    cfg = dataclasses.replace(cfg, preflight_enabled=False)
    outcome, _ = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "invalid" and len(store.attempts(ticket.id)) == 2  # the old path: spawned, exit 127


def test_preflight_config_is_validated(project):
    cfg = parse_config(project, '[preflight]\nenabled = false\ntools = ["uv"]\nlock_wait_seconds = 0\n')
    assert (cfg.preflight_enabled, cfg.preflight_tools, cfg.preflight_lock_wait_seconds) == (False, ["uv"], 0)
    with pytest.raises(Exception, match="unknown key"):
        parse_config(project, "[preflight]\ntool = []\n")


# ---------------------------------------------------------------- verify tools (shared with doctor)


def test_verify_tools_takes_only_the_programs_a_command_cannot_succeed_without():
    required = {
        "uv run --with pytest python -m pytest -q": ["uv"],
        "CI=1 npm test && npm run lint": ["npm"],  # every command of an && chain must succeed
        "cargo build && cargo test -q;": ["cargo"],
        "make check 2>&1 | tee log": ["tee"],  # a pipeline's status is its last command's
        "flake8 --version; mypy .": ["mypy"],  # only the last `;` part decides the exit status
        '"C:/Program Files/x/tool.exe" --flag': ["C:/Program Files/x/tool.exe"],
        "python -c 'import sys; assert True; print(\"ok\")' > out.txt": ["python"],  # quoted separators are data
        "go vet ./... && cd web && vitest run": ["go"],  # after `cd` the parent's PATH says nothing
        "2>/dev/null python -c 'pass'": ["python"],  # a file-descriptor prefix is not a program
        "pytest -q 2> err.txt 1>&2": ["pytest"],
    }
    nothing = [
        "python3 -m pytest || python -m pytest",  # an optional branch: either may be missing
        "python -c 'pass' || forge-optional-fallback-p11 --check",
        "if [ -f x ]; then cargo test; fi",
        "for f in a b; do ruff check $f; done",
        "(cd sub && cargo test)",
        "slow-server & pytest",
        "./scripts/check.sh",
        "test -f README.md",
        "$TOOL run",
        "echo ';' notaprogram",
        "broken 'quote",  # unbalanced: never a guess
        'PATH="$PWD/node_modules/.bin:$PATH" eslint .',
        "export PATH=$PWD/bin:$PATH && localtool --check",
    ]
    assert {c: preflight.required_programs(c) for c in required} == required
    assert {c: preflight.required_programs(c) for c in nothing} == dict.fromkeys(nothing, [])
    assert preflight.verify_tools(["npm test", "npm run lint && tee x"], ["extra"]) == ["npm", "tee", "extra"]


def test_a_newline_separates_commands_like_the_shell_does():
    required = {
        # only the last line decides the exit status: the first program may be missing
        'forge-optional-missing-p11 --version\npython -c "pass"': ["python"],
        "flake8 .\r\nmypy src\r\n": ["mypy"],
        "npm ci &&\n  npm test": ["npm"],  # a newline after `&&` or `|` continues the command
        "make check |\n  tee log": ["tee"],
        "ruff check . \\\n  --fix && \\\n  mypy src": ["ruff", "mypy"],  # backslash-newline joins the lines
        "python -c 'import sys\nsys.exit(0)'": ["python"],  # a quoted newline is data
        "lint-a # see b; c\npytest -q": ["pytest"],  # a comment ends at the newline, its `;` is data
        "pytest -q  # unit tests": ["pytest"],
        "a-b#c --flag": ["a-b#c"],  # `#` inside a word starts no comment
    }
    nothing = [
        "python - <<EOF\nimport sys\nEOF",  # a here-document body is data, not commands
        "lint-a # don't\npytest -q",  # a quote inside a comment: not parsed, never a guess
        "pytest -q\nforge-optional-missing-p11 || true",
        "make check\n&& pytest",  # an operator at the start of a line: not parsed
    ]
    assert {c: preflight.required_programs(c) for c in required} == required
    assert {c: preflight.required_programs(c) for c in nothing} == dict.fromkeys(nothing, [])


def test_no_program_is_inferred_from_commands_that_cmd_runs():
    # cmd.exe has another grammar (`&` runs both sides, a newline ends the command line): POSIX inference
    # would guess, so only `[preflight] tools` are required there
    inferred = ["forge-missing-tool-p11"] if os.name != "nt" else []  # off Windows, shell "cmd" runs /bin/sh
    assert preflight.verify_tools(["forge-missing-tool-p11 -q"], ["extra"], "cmd") == [*inferred, "extra"]


def test_a_multiline_verify_command_whose_first_line_may_fail_is_not_refused(project, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_REPLY", READY)
    commands = [f'forge-optional-missing-p11 --version\n"{EXE}" -c "pass"']
    cfg, store, ticket = setup(project, '[roles.implementer]\nruntime = "good"\n', verify_commands=commands)
    agent.run_role(cfg, store, ticket, "implementer", 1)
    assert agent_called(project) and not store.events(ticket.id, "preflight.failed")
    assert len(store.attempts(ticket.id)) == 1


def test_missing_tools_checks_absolute_paths_and_the_shell_path(tmp_path):
    present = tmp_path / "tool.exe"
    present.write_text("", encoding="utf-8")
    names = [str(present), str(tmp_path / "gone.exe"), "git", "forge-missing-tool-p11"]
    assert preflight.missing_tools(None, names) == [str(tmp_path / "gone.exe"), "forge-missing-tool-p11"]


def test_doctor_warns_on_a_missing_verify_tool_unless_preflight_is_off(project):
    from agent_factory import doctor

    cfg = dataclasses.replace(parse_config(project, ""), verify_commands=["forge-missing-tool-p11 -q"])
    (check,) = doctor.check_verify_tools(cfg)
    # a WARN: a doctor FAIL would stop `forge run` for every ticket, preflight only refuses the implementer
    assert (check.status, check.name) == ("WARN", "verify tools") and "forge-missing-tool-p11" in check.detail
    assert doctor.check_verify_tools(dataclasses.replace(cfg, preflight_enabled=False)) == []


# ---------------------------------------------------------------- fast-fail timeout per task weight


def test_light_read_only_steps_get_the_weight_timeout_and_write_roles_keep_theirs(project):
    cfg = parse_config(project, "")
    assert roles.weight_timeout(cfg, "reviewer-correctness", "light", 1800) == 120
    assert roles.weight_timeout(cfg, "reviewer-correctness", "standard", 1800) == 1800
    assert roles.weight_timeout(cfg, "implementer", "light", 1800) == 1800
    assert roles.weight_timeout(cfg, "triager", "light", 60) == 60
    custom = parse_config(project, "[roles.weight_timeouts]\nlight = 0\nheavy = 600\n")
    assert custom.weight_timeouts == {"light": 0, "heavy": 600}
    assert roles.weight_timeout(custom, "signer", "light", 1800) == 1800  # 0 = no cap
    assert roles.weight_timeout(custom, "signer", "heavy", 1800) == 600


def test_a_light_step_times_out_at_its_weight_cap(project):
    text = (
        runtime_table("slow", "sleep")
        + '[roles.reviewer-correctness]\nruntime = "slow"\n[jev.weight]\nreviewer-correctness = "light"\n'
    )
    cfg, store, ticket = setup(project, text, weight_timeouts={"light": 1})
    outcome, detail = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "timeout" and detail.startswith("no result within 1s")


# ---------------------------------------------------------------- metric: wasted-attempt share


def _attempt(store, ticket_id, role, outcome, verdict=None):
    attempt_id = store.start_attempt(ticket_id, role, "good", None)
    store.finish_attempt(attempt_id, 0, outcome, None)
    if outcome == "ok":
        store.event(ticket_id, "attempt.ok", {"attempt_id": attempt_id, "role": role, "detail": verdict})
    return attempt_id


def test_wasted_attempt_share_counts_failures_and_implementer_steps_that_went_to_the_owner(project, capsys):
    cfg, store, ticket = setup(project, "")
    store.move(ticket.id, "plan")
    _attempt(store, ticket.id, "triager", "violation")
    _attempt(store, ticket.id, "planner", "timeout")
    _attempt(store, ticket.id, "planner", "ok", "PLANNED")
    store.move(ticket.id, "implement")
    _attempt(store, ticket.id, "implementer", "ok", "BLOCKED")
    store.move(ticket.id, "needs-owner", "implementer blocked")
    store.move(ticket.id, "implement", "retry requested by owner")
    _attempt(store, ticket.id, "implementer", "ok", "READY")
    store.move(ticket.id, "verify")
    store.event(ticket.id, "preflight.failed", {"check": "tools"})
    assert preflight.waste(store, [ticket.id]) == {
        "attempts": 5,
        "wasted": 3,
        "share": 0.6,
        "refused_by_preflight": 1,
    }
    report = budget.report(cfg, store, None, utcnow())
    assert report["waste"]["wasted"] == 3 and report["run_waste"] is None

    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "config.toml").write_text("", encoding="utf-8")
    args = {"project_root": str(project), "ticket": None, "add": None, "json": False, "by_member": False}
    budget.cmd_budget(type("A", (), args)())
    assert "wasted attempts: 3 of 5 (60.0%) made no progress; 1 refused by preflight" in capsys.readouterr().out


def test_run_waste_counts_only_the_current_run(project):
    cfg, store, ticket = setup(project, "")
    _attempt(store, ticket.id, "triager", "timeout")
    store.event(ticket.id, "preflight.failed", {"check": "tools"})
    assert store.acquire_run_lock("test")
    _attempt(store, ticket.id, "triager", "ok", "ACCEPT")
    store.event(ticket.id, "preflight.failed", {"check": "runtime"})
    run = preflight.run_waste(store)
    store.release_run_lock()
    assert run == {"attempts": 1, "wasted": 0, "share": 0.0, "refused_by_preflight": 1}
    assert json.dumps(run)

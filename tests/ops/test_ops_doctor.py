# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ops_support import make_cfg, run_cli, sh

from agent_factory import doctor as forge_doctor
from agent_factory.doctor import Check, collect, doctor, exit_code
from agent_factory.init import InitOptions, init_project
from agent_factory.opsutil import resolve_shell


@pytest.fixture
def ready(repo: Path, fake_gh, fake_agents) -> Path:
    """A repo that passes every check: initialised, labels present, runtime binary on PATH."""
    assert init_project(repo, InitOptions()) == 0
    fake_gh.clear_calls()
    return repo


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def statuses(checks: list[Check], status: str) -> list[str]:
    return [c.name for c in checks if c.status == status]


def test_exit_code_mapping() -> None:
    assert exit_code([Check("PASS", "a", "")]) == 0
    assert exit_code([Check("PASS", "a", ""), Check("WARN", "b", "")]) == 1
    assert exit_code([Check("WARN", "b", ""), Check("FAIL", "c", "")]) == 2


def controlled_cfg(root: Path) -> object:
    """BASE_CONFIG with the fake agent run as a Claude-kind runtime (the only kind E-2 controls), on a fake Claude
    binary that reports a recent enough version."""
    cfg = make_cfg(root)
    return make_cfg(root, runtimes={**cfg.runtimes, "fakeagent": {"kind": "claude", "binary": "fakeclaude"}})


def test_doctor_all_pass(ready: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert doctor(controlled_cfg(ready)) == 0, capsys.readouterr().out
    out = capsys.readouterr().out
    for name in (
        "python",
        "git repo",
        "git remote",
        "base branch",
        "gh auth",
        "gh push permission",
        "labels",
        "config",
        "gitignore",
        "runtime fakeagent",
        "shell",
        "state",
        "controlled sources",
    ):
        assert f"PASS  {name}:" in out, name
    assert "0 warn, 0 fail" in out


def test_doctor_warns_about_a_runtime_e2_does_not_control(ready: Path) -> None:
    checks = collect(ready, make_cfg(ready))
    assert statuses(checks, "WARN") == ["controlled sources"]
    assert "fakeagent" in by_name(checks)["controlled sources"].detail


def test_doctor_warns_about_a_claude_version_older_than_e2_needs(ready: Path) -> None:
    cfg = make_cfg(ready)
    cfg = make_cfg(ready, runtimes={**cfg.runtimes, "fakeagent": {"kind": "claude", "binary": "fakeagent"}})
    check = by_name(collect(ready, cfg))["controlled sources"]
    assert check.status == "WARN" and "fakeagent 1.2.3, older than 2.1.211" in check.detail


def test_doctor_reports_runtime_version(ready: Path) -> None:
    check = by_name(collect(ready, make_cfg(ready)))["runtime fakeagent"]
    assert check.status == "PASS" and "1.2.3" in check.detail


def test_doctor_gh_not_authenticated(ready: Path, fake_gh) -> None:
    fake_gh.update(auth=False)
    checks = collect(ready, make_cfg(ready))
    assert by_name(checks)["gh auth"].status == "FAIL"
    assert exit_code(checks) == 2


def test_doctor_gh_missing(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_GH", "no-such-gh-binary")
    assert by_name(collect(ready, make_cfg(ready)))["gh"].status == "FAIL"


def test_doctor_read_only_permission_fails(ready: Path, fake_gh) -> None:
    fake_gh.update(permission="READ")
    check = by_name(collect(ready, make_cfg(ready)))["gh push permission"]
    assert check.status == "FAIL" and "READ" in check.detail


def test_doctor_missing_labels_warn(ready: Path, fake_gh) -> None:
    fake_gh.update(labels=[{"name": "forge"}])
    checks = collect(ready, make_cfg(ready))
    assert by_name(checks)["labels"].status == "WARN" and "forge:needs-owner" in by_name(checks)["labels"].detail
    assert exit_code(checks) == 1


def test_doctor_custom_intake_label(ready: Path) -> None:
    cfg = make_cfg(ready, sources={"github": {"label": "agent-queue"}})
    check = by_name(collect(ready, cfg))["labels"]
    assert check.status == "WARN" and "agent-queue" in check.detail


def test_doctor_missing_base_branch(ready: Path) -> None:
    check = by_name(collect(ready, make_cfg(ready, base_branch="release")))["base branch"]
    assert check.status == "FAIL" and "origin/release" in check.detail


def test_doctor_no_origin(ready: Path) -> None:
    sh(ready, "git", "remote", "remove", "origin")
    checks = collect(ready, make_cfg(ready))
    assert by_name(checks)["git remote"].status == "FAIL"


def test_doctor_not_a_repo(tmp_path: Path, fake_gh, fake_agents) -> None:
    plain = tmp_path / "plain dir"
    plain.mkdir()
    assert by_name(collect(plain, make_cfg(plain)))["git repo"].status == "FAIL"


def test_doctor_missing_runtime_binary(ready: Path) -> None:
    cfg = make_cfg(
        ready,
        roles={"signer": {"runtime": "ghostagent", "model": None, "profile": None, "timeout_minutes": 30}},
        runtimes={"ghostagent": {"kind": "command", "argv": ["ghostagent-binary-missing", "{prompt_file}"]}},
    )
    check = by_name(collect(ready, cfg))["runtime ghostagent"]
    assert check.status == "FAIL"


def test_doctor_hermes_profiles(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_HERMES_PROFILES", "solution-architect")
    roles = {
        "signer": {"runtime": "hermes", "model": None, "profile": "solution-architect", "timeout_minutes": 30},
        "planner": {"runtime": "hermes", "model": None, "profile": "ghost-profile", "timeout_minutes": 30},
    }
    checks = by_name(collect(ready, make_cfg(ready, roles=roles, runtimes={})))
    assert checks["hermes profile solution-architect"].status == "PASS"
    assert checks["hermes profile ghost-profile"].status == "FAIL"


def test_doctor_checks_member_profiles_of_used_groups_only(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_factory.ext.settings import GroupSettings, Member

    monkeypatch.setenv("FAKE_HERMES_PROFILES", "solution-architect")
    used = GroupSettings("bots", (Member("h-ghost", "hermes", group="bots", profile="ghost-bot"),))
    spare = GroupSettings("spare", (Member("h-later", "hermes", group="spare", profile="future-bot"),))
    roles = {"signer": {"runtime": "claude", "model": None, "profile": None, "timeout_minutes": 30, "group": "bots"}}
    checks = by_name(collect(ready, make_cfg(ready, roles=roles, groups={"bots": used, "spare": spare})))
    assert checks["hermes profile ghost-bot"].status == "WARN"  # the group falls back to its other members
    assert "hermes profile future-bot" not in checks  # a group no role uses is never a preflight failure


def test_doctor_warns_without_verify_commands(ready: Path) -> None:
    checks = collect(ready, make_cfg(ready, verify_commands=[]))
    assert by_name(checks)["verify"].status == "WARN"


def test_doctor_gitignore_warning(repo: Path, fake_gh, fake_agents) -> None:
    assert by_name(collect(repo, make_cfg(repo)))["gitignore"].status == "WARN"


def test_doctor_config_error_is_fail(ready: Path) -> None:
    checks = collect(ready, None, "config.toml: bad value")
    assert by_name(checks)["config"].status == "FAIL" and exit_code(checks) == 2


def test_doctor_cli_with_broken_config(ready: Path) -> None:
    (ready / ".forge" / "config.toml").write_text("this is = = not toml\n", encoding="utf-8")
    code, out, _ = run_cli([forge_doctor.register], ["--project", str(ready), "doctor"])
    assert code == 2 and "FAIL  config:" in out


def test_doctor_cli_json(ready: Path) -> None:
    (ready / ".forge" / "config.toml").write_text("broken = [\n", encoding="utf-8")
    code, out, _ = run_cli([forge_doctor.register], ["--project", str(ready), "doctor", "--json"])
    data = json.loads(out)
    assert data["exit_code"] == code == 2
    assert {"status", "name", "detail"} <= set(data["checks"][0])


def test_doctor_cli_loads_real_config(ready: Path) -> None:
    # The generated config defaults to claude; point it at the fake agent so the result does not depend on
    # which agent CLIs the machine has installed.
    config = ready / ".forge" / "config.toml"
    text = config.read_text(encoding="utf-8").replace('runtime = "claude"', 'runtime = "fakeagent"', 1)
    config.write_text(
        text + '\n[runtimes.fakeagent]\nkind = "command"\nargv = ["fakeagent", "{prompt_file}"]\n', encoding="utf-8"
    )
    code, out, _ = run_cli([forge_doctor.register], ["--project", str(ready), "doctor"])
    assert "PASS  config:" in out and "PASS  runtime fakeagent: fakeagent 1.2.3" in out and code in (0, 1), out


def test_run_checks_use_clean_base_worktree(ready: Path) -> None:
    (ready / "local-only.txt").write_text("not committed\n", encoding="utf-8")
    cfg = make_cfg(ready, verify_commands=["test -f README.md", "test -f local-only.txt"])
    checks = collect(ready, cfg, run_checks=True)
    assert by_name(checks)["check `test -f README.md`"].status == "PASS"
    assert by_name(checks)["check `test -f local-only.txt`"].status == "FAIL"
    # base has no committed .forge/config.toml yet, so the local commands are used and that is flagged
    assert by_name(checks)["verify source"].status == "WARN"
    listed = sh(ready, "git", "worktree", "list", "--porcelain")
    assert listed.count("worktree ") == 1


def test_run_checks_failure_includes_output_tail(ready: Path) -> None:
    cfg = make_cfg(ready, verify_commands=["echo boom-detail; exit 3"])
    check = by_name(collect(ready, cfg, run_checks=True))["check `echo boom-detail; exit 3`"]
    assert check.status == "FAIL" and "exit 3" in check.detail and "boom-detail" in check.detail


def test_run_checks_read_base_branch_config(ready: Path) -> None:
    config = ready / ".forge" / "config.toml"
    config.write_text(config.read_text(encoding="utf-8").replace("commands = []", 'commands = ["echo from-base"]'))
    sh(ready, "git", "add", ".forge", ".gitignore")
    sh(ready, "git", "commit", "-q", "-m", "chore: forge config")
    sh(ready, "git", "push", "-q", "origin", "main")
    checks = by_name(collect(ready, make_cfg(ready, verify_commands=["exit 9"]), run_checks=True))
    assert checks["check `echo from-base`"].status == "PASS"
    assert "check `exit 9`" not in checks


def test_run_checks_fail_when_commands_rewrite_tracked_files(ready: Path) -> None:
    checks = by_name(collect(ready, make_cfg(ready, verify_commands=["echo changed > README.md"]), run_checks=True))
    assert checks["check `echo changed > README.md`"].status == "PASS"
    assert checks["run-checks"].status == "FAIL" and "README.md" in checks["run-checks"].detail


def test_run_checks_use_the_base_shell_and_the_pipeline_runner(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_factory import verify

    config = ready / ".forge" / "config.toml"
    text = config.read_text(encoding="utf-8").replace("commands = []", 'commands = ["echo from-base"]')
    config.write_text(text.replace('# shell = "bash"', 'shell = "bash"', 1), encoding="utf-8")
    sh(ready, "git", "add", ".forge", ".gitignore")
    sh(ready, "git", "commit", "-q", "-m", "chore: forge config")
    sh(ready, "git", "push", "-q", "origin", "main")
    seen = []
    monkeypatch.setattr(verify, "run_command", lambda shell, command, cwd, env: seen.append(shell) or (0, "", 0.1))
    collect(ready, make_cfg(ready, shell=None), run_checks=True)
    assert seen == ["bash"], "doctor must run checks with the base branch's shell, like verify does"


def test_run_checks_work_from_a_single_branch_clone_of_another_branch(ready: Path, tmp_path: Path) -> None:
    sh(ready, "git", "push", "-q", "origin", "main:feature")
    origin = sh(ready, "git", "config", "--get", "remote.origin.url").strip()
    clone = tmp_path / "single clone"
    sh(tmp_path, "git", "clone", "-q", "--single-branch", "--branch", "feature", origin, str(clone))
    checks = by_name(collect(clone, make_cfg(clone, verify_commands=["test -f README.md"]), run_checks=True))
    assert checks["check `test -f README.md`"].status == "PASS"


def test_stale_worktree_dirs_and_locks(ready: Path) -> None:
    state = ready / ".forge" / "state"
    (state / "worktrees" / "T-orphan").mkdir(parents=True)
    conn = sqlite3.connect(state / "forge.db")
    old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    conn.execute("CREATE TABLE locks (name TEXT, owner TEXT, heartbeat_at TEXT)")
    conn.execute("INSERT INTO locks VALUES ('run', 'pid 4242', ?)", (old,))
    conn.execute("CREATE TABLE tickets (id TEXT, phase TEXT)")
    conn.execute("INSERT INTO tickets VALUES ('T-orphan', 'landed')")
    conn.commit()
    conn.close()
    checks = collect(ready, make_cfg(ready))
    warnings = [c.detail for c in checks if c.status == "WARN"]
    assert any("unregistered ticket worktree dirs: T-orphan" in w for w in warnings)
    assert any("finished tickets still have worktrees: T-orphan" in w for w in warnings)
    assert any("stale" in w and "pid 4242" in w for w in warnings)
    assert by_name(checks)["state db"].status == "PASS"


def test_prunable_worktree_warns(ready: Path, tmp_path: Path) -> None:
    gone = tmp_path / "gone wt"
    sh(ready, "git", "worktree", "add", "-q", "--detach", str(gone))
    shutil.rmtree(gone)
    checks = collect(ready, make_cfg(ready))
    assert any(c.status == "WARN" and "prunable" in c.detail for c in checks)


def test_corrupt_state_db_fails(ready: Path) -> None:
    db = ready / ".forge" / "state" / "forge.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"definitely not sqlite" * 100)
    assert by_name(collect(ready, make_cfg(ready)))["state db"].status == "FAIL"


def test_shell_configured_missing(ready: Path) -> None:
    check = by_name(collect(ready, make_cfg(ready, shell="no-such-shell-xyz")))["shell"]
    assert check.status == "FAIL" and "no-such-shell-xyz" in check.detail


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows bash resolution")
def test_windows_shell_is_git_bash_not_wsl() -> None:
    shell = resolve_shell(None)
    assert shell and shell.lower().endswith("bash.exe") and "system32" not in shell.lower()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell resolution")
def test_posix_shell_resolves() -> None:
    assert resolve_shell(None)


@pytest.mark.parametrize(
    ("snippet", "fragment"),
    [
        ('[roles.panel]\nlow = ["reviewer-vibes"]\n', "unknown reviewer(s) reviewer-vibes"),
        ('[roles.signer.alternate]\nmodel = "x"\n', "roles.signer.alternate.runtime is required"),
        ('[roles.defaults]\nruntime = "nope"\n', "unknown runtime"),
        ('[runtimes.codex]\nmodle = "x"\n', "unknown key(s) in [runtimes.codex]"),
    ],
)
def test_doctor_reports_invalid_role_and_runtime_settings(ready: Path, snippet: str, fragment: str) -> None:
    config = ready / ".forge" / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + "\n" + snippet, encoding="utf-8")
    code, out, _ = run_cli([forge_doctor.register], ["--project", str(ready), "doctor"])
    assert code == 2 and "FAIL  config:" in out and fragment in out

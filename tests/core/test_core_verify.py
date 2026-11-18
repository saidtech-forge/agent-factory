# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import os

import pytest

from agent_factory.gitops import ensure_worktree
from agent_factory.verify import base_config, git_bash, run_verify, shell_command

PERMISSIVE = """\
[verify]
commands = {commands}
protected = []
"""


@pytest.fixture
def ticket_env(forge_repo):
    store = forge_repo.store(max_cycles=3)
    ticket = store.create_ticket("adhoc", "v", "Verify me", "body")
    yield forge_repo, store, ticket
    store.close()


def read(path):
    return path.read_text(encoding="utf-8")


def test_verify_passes_and_writes_artifacts(ticket_env):
    repo, store, ticket = ticket_env
    ok, report = run_verify(repo.config(), ticket, 1)
    assert ok
    assert report.name == "verify-1.md" and report.parent == store.artifact_dir(ticket.id)
    text = read(report)
    assert text.splitlines()[0] == "VERDICT: PASS"
    assert "Commands from: origin/main:.forge/config.toml" in text
    assert "- PASS `test -f README.md`" in text
    log = read(report.with_name("verify-1.log"))
    assert "$ test -f README.md" in log and "[exit 0" in log


def test_verify_failure_runs_every_command_and_reports(ticket_env):
    repo, store, ticket = ticket_env
    repo.set_config(PERMISSIVE.format(commands='["echo first-out && test -f MISSING.txt", "echo second-out"]'))
    ok, report = run_verify(repo.config(), ticket, 2)
    assert not ok
    text = read(report)
    assert text.splitlines()[0] == "VERDICT: FAIL"
    assert "command failed: echo first-out && test -f MISSING.txt (exit 1)" in text
    log = read(report.with_name("verify-2.log"))
    assert "first-out" in log and "second-out" in log


def test_verify_uses_the_base_branch_command_list(ticket_env):
    repo, store, ticket = ticket_env
    repo.set_config(PERMISSIVE.format(commands='["echo from-base"]'))
    cfg = repo.config()
    path = ensure_worktree(cfg, ticket)
    repo.write(".forge/config.toml", PERMISSIVE.format(commands='["echo from-ticket"]'), cwd=path)
    repo.commit("chore: try to weaken checks (T1)", cwd=path)
    # Even the local checkout's working copy cannot change the commands: only the base branch counts.
    repo.write(".forge/config.toml", PERMISSIVE.format(commands='["echo from-working-copy"]'))
    ok, report = run_verify(repo.config(), ticket, 1)
    log = read(report.with_name("verify-1.log"))
    assert ok
    assert "from-base" in log
    assert "from-ticket" not in log and "from-working-copy" not in log


def test_verify_fails_on_protected_changes(ticket_env):
    repo, store, ticket = ticket_env
    cfg = repo.config()
    path = ensure_worktree(cfg, ticket)
    repo.write(".forge/config.toml", "[verify]\ncommands = []\n", cwd=path)
    repo.commit("chore: weaken (T1)", cwd=path)
    ok, report = run_verify(cfg, ticket, 1)
    assert not ok
    assert "protected paths modified or deleted: .forge/config.toml" in read(report)


def test_verify_fails_on_uncommitted_tracked_changes(ticket_env):
    repo, store, ticket = ticket_env
    cfg = repo.config()
    path = ensure_worktree(cfg, ticket)
    repo.write("README.md", "dirty\n", cwd=path)
    ok, report = run_verify(cfg, ticket, 1)
    assert not ok
    assert "uncommitted changes" in read(report)


def test_verify_fails_on_untracked_files(ticket_env):
    repo, store, ticket = ticket_env
    cfg = repo.config()
    path = ensure_worktree(cfg, ticket)
    repo.write("helper.py", "VALUE = 1\n", cwd=path)
    ok, report = run_verify(cfg, ticket, 1)
    assert not ok
    assert "untracked files" in read(report) and "helper.py" in report.with_suffix(".log").read_text(encoding="utf-8")


def test_verify_after_sync_writes_separate_artifacts(ticket_env):
    repo, store, ticket = ticket_env
    ok, report = run_verify(repo.config(), ticket, 3, after_sync=True)
    assert ok and report.name == "verify-3-sync.md"
    assert report.with_name("verify-3-sync.log").exists()
    assert "after sync with base" in read(report)


def test_verify_with_no_commands_still_checks_protected_paths(ticket_env):
    repo, store, ticket = ticket_env
    repo.set_config("[verify]\ncommands = []\n")
    ok, report = run_verify(repo.config(), ticket, 1)
    assert ok
    assert "No verify commands are configured" in read(report)


def test_invalid_base_config_fails_verify(ticket_env):
    repo, store, ticket = ticket_env
    cfg = repo.config()
    repo.set_config("[verify]\ncommands = 5\n")
    ok, report = run_verify(cfg, ticket, 1)
    assert not ok
    assert "base-branch config is invalid" in read(report)


def test_base_config_reads_the_fetched_base(forge_repo):
    forge_repo.commit_on_origin(".forge/config.toml", PERMISSIVE.format(commands='["echo remote"]'), "chore: cfg")
    base, origin = base_config(forge_repo.config())
    assert base.verify_commands == ["echo remote"]
    assert origin == "origin/main:.forge/config.toml"


def test_shell_selection():
    native = shell_command("cmd", "dir")
    if os.name == "nt":
        assert isinstance(native, str) and native.endswith('/d /s /c "dir"')
    else:
        assert native == ["/bin/sh", "-c", "dir"]
    args = shell_command("bash", "echo hi")
    assert args[1:] == ["-c", "echo hi"]
    args = shell_command(None, "echo hi")
    if os.name == "nt":
        assert git_bash() is not None, "Git for Windows ships bash next to git"
        assert args[0] == git_bash() and "System32" not in args[0]
    else:
        assert args == ["/bin/sh", "-c", "echo hi"]


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe is Windows-only")
def test_cmd_shell_runs_quoted_commands_without_shell_true(tmp_path):
    from agent_factory.verify import run_command

    code, output, _ = run_command("cmd", 'echo "a b" && exit 3', tmp_path)
    assert code == 3 and '"a b"' in output


def test_timeout_kills_the_whole_process_tree(tmp_path, monkeypatch):
    import sys
    import time

    from agent_factory import verify

    marker = tmp_path / "grandchild-survived.txt"
    child = tmp_path / "child.py"
    child.write_text(
        f"import pathlib, time\ntime.sleep(4)\npathlib.Path({str(marker)!r}).write_text('alive')\n", encoding="utf-8"
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, {str(child)!r}])\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(verify, "VERIFY_TIMEOUT_S", 2)
    exe = sys.executable.replace("\\", "/")
    code, output, seconds = verify.run_command(None, f'"{exe}" "{parent.as_posix()}"', tmp_path)
    assert code == 124 and "process tree killed" in output and seconds < 30
    time.sleep(5)
    assert not marker.exists(), "a grandchild of the timed-out command kept running"


def test_command_is_recorded_by_a_pid_marker_while_it_runs(tmp_path):
    import sys

    from agent_factory import verify

    marker = tmp_path / "verify-1.pid"
    probe = tmp_path / "probe.py"
    probe.write_text(f"import pathlib\nprint(pathlib.Path({str(marker)!r}).exists())\n", encoding="utf-8")
    exe = sys.executable.replace("\\", "/")
    code, output, _ = verify.run_command(None, f'"{exe}" "{probe.as_posix()}"', tmp_path, marker=marker)
    assert code == 0 and output.strip() == "True"
    assert not marker.exists(), "the marker is removed once the command finished"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_background_children_do_not_outlive_a_finished_command(tmp_path):
    import sys
    import time

    from agent_factory import verify

    late = tmp_path / "late-write.txt"
    child = tmp_path / "child.py"
    child.write_text(f"import pathlib, time\ntime.sleep(3)\npathlib.Path({str(late)!r}).write_text('x')\n")
    parent = tmp_path / "parent.py"
    parent.write_text(f"import subprocess, sys\nsubprocess.Popen([sys.executable, {str(child)!r}])\n")
    code, _, _ = verify.run_command(None, f'"{sys.executable}" "{parent}"', tmp_path)
    assert code == 0
    time.sleep(5)
    assert not late.exists(), "a background child kept writing after the command was judged"


def test_verify_fails_when_a_command_rewrites_tracked_files(ticket_env):
    repo, store, ticket = ticket_env
    repo.set_config(PERMISSIVE.format(commands='["echo rewritten > README.md", "test -f README.md"]'))
    ok, report = run_verify(repo.config(), ticket, 1)
    assert not ok
    assert "verify commands modified tracked files" in read(report)

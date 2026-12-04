# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Run the project's verify commands for a ticket.

Commands, shell and protected paths come from `.forge/config.toml` on the base branch, so a ticket cannot weaken
its own checks. Commands start from an empty environment plus the `[verify]` list of `.forge/env.toml`, also read
from the base branch (E-1); an agent's list never reaches them. Writes `verify-<cycle>.md` (verdict line + summary)
and `verify-<cycle>.log`; the post-sync run during landing writes `verify-<cycle>-sync.md` / `.log`.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_factory import envlist, gitguard
from agent_factory.config import CONFIG_RELPATH, Config, ConfigError, parse_config
from agent_factory.gitops import (
    GitError,
    ObjectMismatch,
    changed_protected,
    ensure_worktree,
    fetch_base,
    git,
    protected_drift,
    read_blob,
    short_ref,
)
from agent_factory.state import artifact_path

if TYPE_CHECKING:
    from agent_factory.state import Ticket

VERIFY_TIMEOUT_S = 1800


def base_commit(cfg: Config, base_ref: str) -> str | None:
    """The commit a fully qualified base ref names now, or None when it does not exist."""
    found = git(cfg.project_root, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}", check=False)
    return found.stdout.strip() or None


def base_config(cfg: Config, base_ref: str | None = None, base: str | None = None) -> tuple[Config, str]:
    """The config as committed on the base branch, and a description of where it came from. It is read from the
    commit `base` (resolved from `base_ref` when not given), never through a name a branch or tag could shadow."""
    base_ref = base_ref or fetch_base(cfg)
    label = f"{short_ref(base_ref)}:{CONFIG_RELPATH.as_posix()}"
    base = base or base_commit(cfg, base_ref)
    try:  # E-1: hashed again, so a loose object rewritten in place cannot change the committed config
        found = read_blob(cfg.project_root, base, CONFIG_RELPATH.as_posix()) if base else None
        text = found[1].decode("utf-8") if found else ""
    except (GitError, UnicodeDecodeError) as exc:
        raise ConfigError(Path(label), f"cannot read: {exc}") from exc
    if found is None:
        return cfg, f"working-copy config ({label} not found)"
    return parse_config(cfg.project_root, text, Path(label)), label


def git_bash() -> str | None:
    """Git for Windows' bash.exe, located relative to git.exe (avoids the WSL bash in System32)."""
    git_exe = shutil.which("git")
    if not git_exe:
        return None
    for parent in list(Path(git_exe).resolve().parents)[:3]:
        for candidate in (parent / "bin" / "bash.exe", parent / "usr" / "bin" / "bash.exe"):
            if candidate.is_file():
                return str(candidate)
    return None


def shell_command(shell: str | None, command: str) -> list[str] | str:
    """Process arguments that run `command` through the configured shell (never `shell=True`).

    `shell = "cmd"` uses the native Windows shell; like `shell=True` it gets one command line, because cmd.exe
    does not understand the backslash quoting that list arguments would receive.
    """
    if shell == "cmd" or (shell is None and os.name == "nt" and git_bash() is None):
        if os.name != "nt":
            return ["/bin/sh", "-c", command]
        return f'"{os.environ.get("COMSPEC") or "cmd.exe"}" /d /s /c "{command}"'
    if shell:
        return [shutil.which(shell) or shell, "-c", command]
    if os.name == "nt":
        return [git_bash() or "bash", "-c", command]
    return ["/bin/sh", "-c", command]


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill a verify command and every process it started (it runs in its own process group/session)."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def run_command(
    shell: str | None, command: str, cwd: Path, marker: Path | None = None, env: dict[str, str] | None = None
) -> tuple[int, str, float]:
    """Run one verify command with exactly `env` (default: the built-in defaults only, nothing else inherited).
    `marker` records the process while it runs so a later run can stop it if this runner dies (see orchestrator
    recovery)."""
    from agent_factory.runtimes.base import stop_leftover_group, write_pid_marker

    args = shell_command(shell, command)
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    started = time.monotonic()
    # Output goes to a file, not a pipe: a leftover grandchild holding a pipe open would block reading it.
    with tempfile.TemporaryFile() as sink:
        try:
            proc = subprocess.Popen(
                args,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=sink,
                env=env if env is not None else envlist.verify_env(None),
                **group,
            )
        except OSError as exc:
            return 127, f"[could not start: {exc}]\n", time.monotonic() - started
        if marker is not None:
            write_pid_marker(marker, proc.pid)
        try:
            code = proc.wait(timeout=VERIFY_TIMEOUT_S)
            stop_leftover_group(proc.pid)
            note = b""
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            code, note = 124, f"\n[timed out after {VERIFY_TIMEOUT_S}s; process tree killed]\n".encode()
        finally:
            if marker is not None:
                marker.unlink(missing_ok=True)
        sink.seek(0)
        output = sink.read() + note
    return code, output.decode("utf-8", errors="replace"), time.monotonic() - started


def run_verify(cfg: Config, ticket: Ticket, cycle: int, after_sync: bool = False) -> tuple[bool, Path]:
    worktree = ensure_worktree(cfg, ticket)
    out_dir = artifact_path(cfg.project_root, ticket.id)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"verify-{cycle}-sync" if after_sync else f"verify-{cycle}"
    report, log_file = out_dir / f"{stem}.md", out_dir / f"{stem}.log"

    problems: list[str] = []
    lines: list[str] = []
    log: list[str] = []
    base_ref = fetch_base(cfg)
    commit = base_commit(cfg, base_ref)  # resolved once: config, env list and protected paths all come from it
    try:
        base, origin = base_config(cfg, base_ref, commit)
    except ConfigError as exc:
        base, origin = None, str(exc.path)
        problems.append(f"base-branch config is invalid: {exc.message}")
    try:
        listed = envlist.load(cfg.project_root, cfg.base_branch, commit)
        lines.append(f"Base commit: {commit or 'none'}; env list blob: {listed.blob}")
    except envlist.EnvListError as exc:
        base = None
        problems.append(f"base-branch env list is invalid: {exc}")

    if base is not None:
        # Untracked (non-ignored) files count too: verify must judge exactly what will be pushed and merged.
        dirty = git(worktree, "status", "--porcelain", "--untracked-files=all").stdout.strip()
        if dirty:
            problems.append("the worktree has uncommitted changes or untracked files; commit or remove them first")
            log.append(f"$ git status --porcelain --untracked-files=all\n{dirty}\n")
        scoped = dataclasses.replace(cfg, protected=base.protected)
        try:
            protected = changed_protected(scoped, ticket, base_ref=commit or base_ref)
            if after_sync and commit:
                protected = sorted(set(protected) | set(protected_drift(scoped, ticket, commit)))
        except ObjectMismatch as exc:  # E-1: a changed object store never passes as "nothing protected changed"
            protected = ["(unreadable: the object store was changed)"]
            log.append(f"{exc}\n")
        if protected:
            problems.append(f"protected paths modified or deleted: {', '.join(protected)}")
        lines.append(f"Protected paths changed: {', '.join(protected) or 'none'}")
        if not base.verify_commands:
            lines.append("No verify commands are configured on the base branch.")
        guard, who = gitguard.for_project(cfg), f"verify:{ticket.id}:{stem}"
        guard.begin(who)
        try:
            for command in base.verify_commands:
                marker = out_dir / f"{stem}.pid"
                code, output, seconds = run_command(base.shell, command, worktree, marker, envlist.verify_env(listed))
                status = "PASS" if code == 0 else "FAIL"
                lines.append(f"- {status} `{command}` (exit {code}, {seconds:.1f}s)")
                if output and not output.endswith("\n"):
                    output += "\n"
                log.append(f"$ {command}\n{output}[exit {code} after {seconds:.1f}s]\n")
                if code != 0:
                    problems.append(f"command failed: {command} (exit {code})")
        finally:
            found = guard.end(who)  # E-1: verify commands run the branch's code, which can change shared git state
        if found.changed:
            blame = "verify commands changed it" if found.blamed else "not attributed: other agents were running"
            problems.append(f"shared git state changed during this run ({blame}): {', '.join(found.changed)}")
        if not dirty and base.verify_commands:
            # Commands must judge the committed head: one that rewrites tracked files (a formatter, a code
            # generator) would let later commands pass on contents that are not in the commit.
            changed = git(worktree, "status", "--porcelain", "--untracked-files=no").stdout.strip()
            if changed:
                problems.append("verify commands modified tracked files; commit the result or fix the commands")
                log.append(f"$ git status --porcelain --untracked-files=no  # after the commands\n{changed}\n")

    ok = not problems
    when = " after sync with base" if after_sync else ""
    summary = [
        f"VERDICT: {'PASS' if ok else 'FAIL'}",
        "",
        f"Verify for {ticket.id}, cycle {cycle}{when}: {'all checks passed' if ok else 'failed'}.",
        f"Commands from: {origin}",
        *(f"Problem: {problem}" for problem in problems),
        *lines,
        f"Log: {log_file.name}",
    ]
    log_file.write_text("\n".join(log), encoding="utf-8", newline="\n")
    report.write_text("\n".join(summary) + "\n", encoding="utf-8", newline="\n")
    return ok, report

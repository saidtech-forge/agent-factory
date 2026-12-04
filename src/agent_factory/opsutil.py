# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Small process/path helpers shared by the ops commands (init, doctor, sources, board)."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from agent_factory.gitops import HOOKS_OFF, gh_env, git_env

INTAKE_LABEL = "forge"
INTAKE_LABEL_SPEC = ("1d76db", "Queue this issue for Agent Factory")
STATUS_LABELS: dict[str, tuple[str, str]] = {
    "forge:in-progress": ("0e8a16", "Agent Factory is working on this"),
    "forge:needs-input": ("fbca04", "Agent Factory is waiting for the requester"),
    "forge:needs-owner": ("b60205", "Agent Factory needs a decision from the owner"),
    "forge:declined": ("cfd3d7", "Agent Factory declined this request"),
}
STATE_IGNORE_ENTRY = ".forge/state/"


def labels_for(intake_label: str = INTAKE_LABEL) -> dict[str, tuple[str, str]]:
    """Every label the tool relies on, name -> (colour, description)."""
    return {intake_label: INTAKE_LABEL_SPEC, **STATUS_LABELS}


def gh_binary() -> str:
    return os.environ.get("FORGE_GH") or "gh"


def run(
    argv: Sequence[str],
    cwd: Path | str | None = None,
    stdin: str | None = None,
    timeout: float | None = 120,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run argv without a shell. A missing binary or a timeout becomes a non-zero result, never an exception."""
    exe = shutil.which(argv[0]) or argv[0]
    try:
        return subprocess.run(
            [exe, *argv[1:]],
            cwd=cwd,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(list(argv), 127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(argv), 124, "", f"{argv[0]}: timed out after {timeout}s")


def git(root: Path, *args: str, timeout: float | None = 120) -> subprocess.CompletedProcess[str]:
    return run(["git", *HOOKS_OFF, *args], cwd=root, timeout=timeout, env=git_env(args))


def gh(
    root: Path, *args: str, stdin: str | None = None, timeout: float | None = 120
) -> subprocess.CompletedProcess[str]:
    return run([gh_binary(), *args], cwd=root, stdin=stdin, timeout=timeout, env=gh_env())


def find_project_root(start: Path | str | None = None) -> Path:
    """The git top-level containing `start` (default: cwd), or `start` itself outside a repository."""
    base = Path(start or Path.cwd()).resolve()
    proc = git(base, "rev-parse", "--show-toplevel")
    return Path(proc.stdout.strip()).resolve() if proc.returncode == 0 and proc.stdout.strip() else base


def root_from_args(args: object) -> Path:
    """cli.py resolves `args.project_root` (nearest `.forge/`); fall back to the git top-level when it is absent."""
    resolved = getattr(args, "project_root", None)
    if resolved:
        return Path(resolved).resolve()
    return find_project_root(getattr(args, "project", None))


def first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def resolve_shell(configured: str | None) -> str | None:
    """Shell used to run verify commands: the configured one, else a POSIX shell (Git for Windows bash on Windows)."""
    if configured:
        found = shutil.which(configured)
        if found:
            return found
        return configured if Path(configured).is_file() else None
    if os.name != "nt":
        return shutil.which("bash") or shutil.which("sh")
    candidates: list[Path] = []
    git_exe = shutil.which("git")
    if git_exe:
        git_path = Path(git_exe).resolve()
        candidates += [parent / "bin" / "bash.exe" for parent in git_path.parents[:3]]
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = os.environ.get(env)
        if value:
            candidates += [
                Path(value) / "Git" / "bin" / "bash.exe",
                Path(value) / "Programs" / "Git" / "bin" / "bash.exe",
            ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    bash = shutil.which("bash")
    # System32\bash.exe is the WSL launcher: it runs Linux, not the Windows checkout's toolchain.
    if bash and "system32" not in bash.lower():
        return bash
    return None

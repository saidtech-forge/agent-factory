# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Helpers for runtime tests: isolated git, a project repo with a bare origin, and fake CLI shims."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
FAKE_CLI = HERE / "fake_cli.py"
FAKE_ROLE_AGENT = HERE / "fake_role_agent.py"


def isolate_git(monkeypatch, tmp_path: Path) -> None:
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = Forge Test\n\temail = forge@example.invalid\n"
        "[core]\n\tautocrlf = false\n[init]\n\tdefaultBranch = main\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


def run_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def make_project(tmp_path: Path) -> Path:
    """A project checkout (path with spaces) whose origin is a local bare repository."""
    origin = tmp_path / "remote origin.git"
    project = tmp_path / "my project"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(project)], check=True)
    (project / ".gitignore").write_text(".forge/state/\n", encoding="utf-8")
    (project / "README.md").write_text("demo\n", encoding="utf-8")
    run_git(project, "add", "-A")
    run_git(project, "commit", "-q", "-m", "chore: initial")
    run_git(project, "remote", "add", "origin", str(origin))
    run_git(project, "push", "-q", "origin", "main")
    run_git(project, "fetch", "-q", "origin")
    return project


def make_shim(bin_dir: Path, name: str, script: Path = FAKE_CLI) -> Path:
    """A fake executable `name` that runs `script` with this interpreter (.cmd on Windows, sh elsewhere)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        shim = bin_dir / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        shim = bin_dir / name
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        shim.chmod(shim.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return shim

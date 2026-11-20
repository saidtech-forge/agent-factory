# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Shared pytest fixtures for every owner's tests (re-exported by tests/conftest.py).

- `isolated_git_env` (autouse): hermetic git config/identity, no FORGE_GH leaking from the host.
- `forge_repo` / `make_forge_repo`: a project checkout with `.forge/config.toml`, pushed to a local bare origin,
  under a path containing spaces.
- `fake_gh`: a scripted fake `gh` (FORGE_GH points at it and it is first on PATH) that records every call.
- `fake_agent`: factory creating scripted fake agent CLIs (`fake_agent("claude")`) on PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

FIXTURES_DIR = Path(__file__).resolve().parent

DEFAULT_CONFIG = """\
version = 1

[project]
base_branch = "main"

[verify]
commands = ["test -f README.md"]
protected = [".forge/**", ".github/workflows/**"]

[land]
auto = true
wait_minutes = 60
required_checks = "required"
"""


def run_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        [shutil.which("git") or "git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed in {cwd}:\n{proc.stdout}{proc.stderr}")
    return proc.stdout.strip()


def make_shim(bin_dir: Path, name: str, script: Path, state_dir: Path) -> Path:
    """Executable `name` on PATH running `script` with the state dir as first argument.

    Windows gets only `name.cmd` (CreateProcess cannot run an extensionless script); POSIX gets an sh script.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        shim = bin_dir / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" "{state_dir}" %*\r\n', encoding="utf-8", newline="")
    else:
        shim = bin_dir / name
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "{state_dir}" "$@"\n', encoding="utf-8")
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return shim


def _read_calls(state_dir: Path) -> list[dict[str, Any]]:
    folder = state_dir / "calls"
    if not folder.is_dir():
        return []
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))]


@dataclass
class ForgeRepo:
    workspace: Path
    root: Path
    origin: Path

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return run_git(cwd or self.root, *args)

    def write(self, rel: str, text: str, cwd: Path | None = None) -> Path:
        path = (cwd or self.root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def commit(self, message: str, cwd: Path | None = None) -> str:
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-q", "-m", message, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def push(self, cwd: Path | None = None, branch: str = "main") -> None:
        self.git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=cwd)

    def set_config(self, text: str) -> None:
        """Commit a new .forge/config.toml on main and push it."""
        self.write(".forge/config.toml", text)
        self.commit("chore: update forge config")
        self.push()

    def clone(self, name: str = "other clone") -> Path:
        target = self.workspace / name
        if not target.exists():
            run_git(self.workspace, "clone", "-q", str(self.origin), str(target))
        else:
            self.git("pull", "-q", "--no-rebase", "origin", "main", cwd=target)
        return target

    def commit_on_origin(self, rel: str, text: str, message: str) -> str:
        """Simulate someone else pushing to main."""
        other = self.clone()
        self.write(rel, text, cwd=other)
        sha = self.commit(message, cwd=other)
        self.push(cwd=other)
        return sha

    def config(self):
        from agent_factory.config import load_config

        return load_config(self.root)

    def store(self, **kwargs: Any):
        from agent_factory.state import Store

        return Store(self.root, **kwargs)


@dataclass
class FakeGh:
    state_dir: Path
    shim: Path
    _count: int = field(default=0)

    def respond(
        self,
        *prefix: str,
        stdout: str = "",
        json_data: Any = None,
        stderr: str = "",
        exit_code: int = 0,
        times: int | None = None,
        contains: tuple[str, ...] = (),
        sleep: float = 0,
    ) -> None:
        """Script a reply for calls whose argv starts with `prefix` and includes every token in `contains`."""
        self._count += 1
        folder = self.state_dir / "responses"
        folder.mkdir(parents=True, exist_ok=True)
        spec = {
            "match": list(prefix),
            "contains": list(contains),
            "stdout": json.dumps(json_data) if json_data is not None else stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "times": times,
            "sleep": sleep,
        }
        (folder / f"{self._count:04d}.json").write_text(json.dumps(spec), encoding="utf-8")

    def reset(self) -> None:
        shutil.rmtree(self.state_dir / "responses", ignore_errors=True)
        shutil.rmtree(self.state_dir / "calls", ignore_errors=True)

    def calls(self, *prefix: str) -> list[dict[str, Any]]:
        return [call for call in _read_calls(self.state_dir) if call["argv"][: len(prefix)] == list(prefix)]


@dataclass
class FakeAgent:
    name: str
    state_dir: Path
    shim: Path
    _count: int = field(default=0)

    def queue(
        self,
        stdout: str = "",
        *,
        exit_code: int = 0,
        stderr: str = "",
        sleep: float = 0,
        write_files: dict[str, str] | None = None,
        output_arg: str | None = None,
        repeat: bool = False,
    ) -> None:
        self._count += 1
        folder = self.state_dir / "responses"
        folder.mkdir(parents=True, exist_ok=True)
        spec = {
            "stdout": stdout,
            "exit_code": exit_code,
            "stderr": stderr,
            "sleep": sleep,
            "write_files": write_files or {},
            "output_arg": output_arg,
            "repeat": repeat,
        }
        (folder / f"{self._count:04d}.json").write_text(json.dumps(spec), encoding="utf-8")

    def calls(self) -> list[dict[str, Any]]:
        return _read_calls(self.state_dir)


@pytest.fixture(autouse=True)
def isolated_git_env(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path_factory.mktemp("git home")
    gitconfig = home / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = Forge Test\n\temail = forge@example.invalid\n"
        "[core]\n\tautocrlf = false\n[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Forge Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "forge@example.invalid")
    monkeypatch.delenv("FORGE_GH", raising=False)


@pytest.fixture
def make_forge_repo(tmp_path: Path):
    counter = {"n": 0}

    def factory(config_text: str = DEFAULT_CONFIG) -> ForgeRepo:
        counter["n"] += 1
        workspace = tmp_path / f"forge ws {counter['n']}"
        origin = workspace / "origin.git"
        root = workspace / "my project"
        workspace.mkdir(parents=True)
        run_git(workspace, "init", "-q", "--bare", "-b", "main", str(origin))
        run_git(workspace, "init", "-q", "-b", "main", str(root))
        repo = ForgeRepo(workspace=workspace, root=root.resolve(), origin=origin.resolve())
        repo.git("remote", "add", "origin", str(origin))
        repo.write("README.md", "# Demo project\n")
        repo.write(".gitignore", ".forge/state/\n")
        repo.write(".forge/config.toml", config_text)
        repo.commit("chore: initial commit")
        repo.git("push", "-q", "-u", "origin", "main")
        return repo

    return factory


@pytest.fixture
def forge_repo(make_forge_repo) -> ForgeRepo:
    return make_forge_repo()


@pytest.fixture
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "fake bin"
    bin_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return bin_dir


@pytest.fixture
def fake_gh(tmp_path: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    state_dir = tmp_path / "fake gh state"
    state_dir.mkdir()
    shim = make_shim(fake_bin, "gh", FIXTURES_DIR / "fake_gh.py", state_dir)
    monkeypatch.setenv("FORGE_GH", str(shim))
    return FakeGh(state_dir=state_dir, shim=shim)


@pytest.fixture
def fake_agent(tmp_path: Path, fake_bin: Path):
    created: dict[str, FakeAgent] = {}

    def factory(name: str) -> FakeAgent:
        if name not in created:
            state_dir = tmp_path / f"fake agent {name}"
            state_dir.mkdir()
            shim = make_shim(fake_bin, name, FIXTURES_DIR / "fake_agent.py", state_dir)
            created[name] = FakeAgent(name=name, state_dir=state_dir, shim=shim)
        return created[name]

    return factory

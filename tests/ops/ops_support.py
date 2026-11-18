# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Helpers for ops tests: real git repos with a local bare origin, fake CLIs on PATH, contract-shaped doubles."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent


def sh(cwd: Path, *argv: str) -> str:
    proc = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"{argv} failed: {proc.stderr}")
    return proc.stdout


def make_repo(base: Path) -> Path:
    """A work tree on `main` with one pushed commit; origin is a local bare repository."""
    bare, work = base / "origin remote.git", base / "work tree"
    sh(base, "git", "init", "--bare", "-b", "main", str(bare))
    work.mkdir()
    sh(work, "git", "init", "-b", "main")
    (work / "README.md").write_text("demo\n", encoding="utf-8")
    sh(work, "git", "add", "README.md")
    sh(work, "git", "commit", "-m", "chore: initial")
    sh(work, "git", "remote", "add", "origin", str(bare))
    sh(work, "git", "push", "-q", "-u", "origin", "main")
    sh(work, "git", "remote", "set-head", "origin", "main")
    return work


def install_tool(bin_dir: Path, name: str, script: Path) -> Path:
    """Put `name` on PATH running `script` with this interpreter (.cmd on Windows, sh elsewhere)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        shim = bin_dir / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        shim = bin_dir / name
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
    return shim


def write_script(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


class FakeGh:
    def __init__(self, state_file: Path, shim: Path) -> None:
        self.state_file, self.shim = state_file, shim

    @property
    def state(self) -> dict[str, Any]:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def update(self, **values: Any) -> None:
        state = self.state
        state.update(values)
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    @property
    def calls(self) -> list[list[str]]:
        return [c["argv"] for c in self.state.get("calls", [])]

    def clear_calls(self) -> None:
        self.update(calls=[])


def make_cfg(root: Path, **overrides: Any) -> SimpleNamespace:
    """An object with the Appendix A `Config` fields, for functions that take a loaded config."""
    values: dict[str, Any] = {
        "project_root": root,
        "base_branch": "main",
        "concurrency": 1,
        "max_cycles": 3,
        "verify_commands": ["echo verify-ok"],
        "protected": [".forge/**"],
        "shell": None,
        "land_auto": False,
        "land_wait_minutes": 120,
        "required_checks": "required",
        "review_bot": None,
        "roles": {"implementer": {"runtime": "fakeagent", "model": None, "profile": None, "timeout_minutes": 30}},
        "runtimes": {"fakeagent": {"kind": "command", "argv": ["fakeagent", "{prompt_file}"]}},
        "sources": {"github": {"enabled": True, "label": "forge"}},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def run_cli(register_fns: list[Any], argv: list[str]) -> tuple[int, str, str]:
    """Build a parser from the ops register() functions the way cli.py does, run one command, capture output."""
    parser = argparse.ArgumentParser(prog="forge")
    parser.add_argument("--project")
    sub = parser.add_subparsers(dest="command", required=True)
    for register in register_fns:
        register(sub)
    args = parser.parse_args(argv)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = args.func(args)
    return code, out.getvalue(), err.getvalue()


@dataclass
class ContractTicket:
    id: str
    source: str
    source_ref: str
    title: str
    body: str = ""
    phase: str = "triage"
    extra: dict[str, Any] = field(default_factory=dict)


class ContractStore:
    """Stand-in for `agent_factory.state.Store` (owned by [core]) until it lands on main.

    Real SQLite file, same idempotency contract: create_ticket is idempotent on (source, source_ref).
    """

    def __init__(self, project_root: Path) -> None:
        db = Path(project_root) / ".forge" / "state" / "contract-test.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS tickets (id INTEGER PRIMARY KEY, source TEXT, source_ref TEXT, title TEXT,"
            " body TEXT, UNIQUE(source, source_ref))"
        )

    def create_ticket(self, source: str, source_ref: str, title: str, body: str) -> ContractTicket:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO tickets (source, source_ref, title, body) VALUES (?, ?, ?, ?)",
                (source, source_ref, title, body),
            )
        row = self.conn.execute(
            "SELECT id, source, source_ref, title, body FROM tickets WHERE source = ? AND source_ref = ?",
            (source, source_ref),
        ).fetchone()
        return ContractTicket(str(row[0]), row[1], row[2], row[3], row[4])

    def list(self, phases: Any = None) -> list[ContractTicket]:
        rows = self.conn.execute("SELECT id, source, source_ref, title, body FROM tickets ORDER BY id")
        return [ContractTicket(str(r[0]), r[1], r[2], r[3], r[4]) for r in rows]


def open_store(root: Path) -> Any:
    try:
        from agent_factory.state import Store
    except ImportError:
        return ContractStore(root)
    return Store(root)

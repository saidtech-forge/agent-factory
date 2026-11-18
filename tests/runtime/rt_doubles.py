# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Thin test doubles for the [core]/[ops] modules (Appendix A contracts), used only by tests/runtime.

They are real implementations on real SQLite and real git, kept small; they exist because the runtime worker is
built in parallel with core. Nothing here is imported by src/.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

PHASES = ("triage", "plan", "implement", "verify", "review", "signoff", "land")
WAITING = ("needs-input", "needs-owner")
TERMINAL = ("landed", "declined")
ESCALATE = {"needs-owner"}
TRANSITIONS = {
    "triage": {"plan", "needs-input", "declined"} | ESCALATE,
    "plan": {"implement", "needs-input"} | ESCALATE,
    "implement": {"verify"} | ESCALATE,
    "verify": {"review", "implement"} | ESCALATE,
    "review": {"signoff", "implement"} | ESCALATE,
    "signoff": {"land", "implement"} | ESCALATE,
    "land": {"landed", "implement"} | ESCALATE,
    "needs-input": {"triage", "plan"} | ESCALATE,
    "needs-owner": set(PHASES) | {"declined"},
}


class IllegalTransition(Exception):
    pass


@dataclass(frozen=True)
class Config:
    project_root: Path
    base_branch: str = "main"
    concurrency: int = 1
    max_cycles: int = 3
    verify_commands: list[str] = field(default_factory=list)
    protected: list[str] = field(default_factory=lambda: [".forge/**", ".github/workflows/**"])
    shell: str | None = None
    land_auto: bool = True
    land_wait_minutes: int = 60
    required_checks: str = "all"
    review_bot: dict | None = None
    roles: dict = field(default_factory=dict)
    runtimes: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)


@dataclass
class Ticket:
    id: str
    source: str
    source_ref: str
    title: str
    phase: str
    phase_entered_at: str
    cycle: int
    max_cycles: int
    risk: str | None
    surfaces: list[str]
    pr: int | None
    head_sha: str | None
    branch: str
    worktree: Path
    next_check_at: str | None
    note: str | None


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return kernel32.GetLastError() == 5
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Store:
    STALE_SECONDS = 120

    def __init__(self, project_root: Path, max_cycles: int = 3):
        self.root = Path(project_root)
        self.state_dir = self.root / ".forge" / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.state_dir / "forge.db", timeout=30, check_same_thread=False,
                                  isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self._mutex = threading.Lock()
        self.max_cycles = max_cycles
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, n INTEGER, source TEXT, source_ref TEXT,"
            " data TEXT, UNIQUE(source, source_ref));"
            "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ticket_id TEXT, kind TEXT, data TEXT,"
            " at TEXT);"
            "CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY, ticket_id TEXT, role TEXT, runtime TEXT,"
            " model TEXT, started_at TEXT, ended_at TEXT, exit_code INTEGER, outcome TEXT, usage TEXT);"
            "CREATE TABLE IF NOT EXISTS locks (name TEXT PRIMARY KEY, owner TEXT, pid INTEGER, heartbeat_at TEXT);"
        )

    def _tx(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._mutex:
            return self.db.execute(sql, args)

    def _load(self, row) -> Ticket:
        data = json.loads(row[0])
        data["worktree"] = Path(data["worktree"])
        return Ticket(**data)

    def _save(self, ticket: Ticket) -> None:
        data = {**ticket.__dict__, "worktree": str(ticket.worktree)}
        self._tx("UPDATE tickets SET data=? WHERE id=?", (json.dumps(data), ticket.id))

    def create_ticket(self, source: str, source_ref: str, title: str, body: str) -> Ticket:
        row = self._tx("SELECT data FROM tickets WHERE source=? AND source_ref=?", (source, source_ref)).fetchone()
        if row:
            return self._load(row)
        n = (self._tx("SELECT COALESCE(MAX(n), 0) FROM tickets").fetchone()[0]) + 1
        tid = f"F{n}"
        ticket = Ticket(tid, source, source_ref, title, "triage", utcnow(), 0, self.max_cycles, None, [], None,
                        None, f"forge/{tid}", self.state_dir / "worktrees" / tid, None, None)
        data = {**ticket.__dict__, "worktree": str(ticket.worktree)}
        self._tx("INSERT INTO tickets (id, n, source, source_ref, data) VALUES (?,?,?,?,?)",
                 (tid, n, source, source_ref, json.dumps(data)))
        adir = self.artifact_dir(tid)
        quoted = "\n".join("> " + line for line in body.splitlines())
        (adir / "source.md").write_text(f"# {title}\n\n{quoted}\n", encoding="utf-8")
        self.event(tid, "created", {"source": source, "ref": source_ref})
        return ticket

    def get(self, ticket_id: str) -> Ticket:
        row = self._tx("SELECT data FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            raise KeyError(ticket_id)
        return self._load(row)

    def list(self, phases=None) -> list[Ticket]:
        tickets = [self._load(r) for r in self._tx("SELECT data FROM tickets ORDER BY n").fetchall()]
        return [t for t in tickets if phases is None or t.phase in set(phases)]

    def move(self, ticket_id: str, to_phase: str, note: str = "", **fields) -> Ticket:
        ticket = self.get(ticket_id)
        if to_phase not in TRANSITIONS.get(ticket.phase, set()):
            raise IllegalTransition(f"{ticket.phase} -> {to_phase}")
        old = ticket.phase
        ticket.phase, ticket.phase_entered_at, ticket.note = to_phase, utcnow(), note
        for key, value in fields.items():
            setattr(ticket, key, value)
        self._save(ticket)
        self.event(ticket_id, "moved", {"from": old, "to": to_phase, "note": note})
        return ticket

    def update(self, ticket_id: str, **fields) -> Ticket:
        if "phase" in fields:
            raise ValueError("use move() for phase changes")
        ticket = self.get(ticket_id)
        for key, value in fields.items():
            setattr(ticket, key, value)
        self._save(ticket)
        return ticket

    def event(self, ticket_id: str, kind: str, data: dict) -> None:
        self._tx("INSERT INTO events (ticket_id, kind, data, at) VALUES (?,?,?,?)",
                 (ticket_id, kind, json.dumps(data), utcnow()))

    def events(self, ticket_id: str) -> list[tuple[str, dict]]:
        rows = self._tx("SELECT kind, data FROM events WHERE ticket_id=? ORDER BY id", (ticket_id,)).fetchall()
        return [(k, json.loads(d)) for k, d in rows]

    def start_attempt(self, ticket_id, role, runtime, model) -> int:
        cur = self._tx("INSERT INTO attempts (ticket_id, role, runtime, model, started_at) VALUES (?,?,?,?,?)",
                       (ticket_id, role, runtime, model, utcnow()))
        return int(cur.lastrowid)

    def finish_attempt(self, attempt_id, exit_code, outcome, usage) -> None:
        self._tx("UPDATE attempts SET ended_at=?, exit_code=?, outcome=?, usage=? WHERE id=?",
                 (utcnow(), exit_code, outcome, json.dumps(usage) if usage is not None else None, attempt_id))

    def attempts(self, ticket_id: str) -> list[dict]:
        rows = self._tx("SELECT role, runtime, outcome, exit_code, usage, ended_at FROM attempts WHERE ticket_id=?"
                        " ORDER BY id", (ticket_id,)).fetchall()
        keys = ("role", "runtime", "outcome", "exit_code", "usage", "ended_at")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def acquire_run_lock(self, owner: str) -> bool:
        with self._mutex:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute("SELECT owner, pid, heartbeat_at FROM locks WHERE name='run'").fetchone()
                if row:
                    _, pid, beat = row
                    age = datetime.now(UTC) - datetime.fromisoformat(beat)
                    if pid != os.getpid() and pid_alive(pid) and age < timedelta(seconds=self.STALE_SECONDS):
                        self.db.execute("ROLLBACK")
                        return False
                self.db.execute("INSERT OR REPLACE INTO locks (name, owner, pid, heartbeat_at) VALUES"
                                " ('run', ?, ?, ?)", (owner, os.getpid(), utcnow()))
                self.db.execute("COMMIT")
                return True
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def heartbeat(self) -> None:
        self._tx("UPDATE locks SET heartbeat_at=? WHERE name='run' AND pid=?", (utcnow(), os.getpid()))

    def release_run_lock(self) -> None:
        self._tx("DELETE FROM locks WHERE name='run' AND pid=?", (os.getpid(),))

    def lock_row(self):
        return self._tx("SELECT owner, pid, heartbeat_at FROM locks WHERE name='run'").fetchone()

    def artifact_dir(self, ticket_id) -> Path:
        path = self.state_dir / "tickets" / str(ticket_id)
        path.mkdir(parents=True, exist_ok=True)
        return path


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {args}: {proc.stderr}")
    return proc.stdout.strip()


class gitops:  # noqa: N801 - stands in for the module agent_factory.gitops
    @staticmethod
    def snapshot(path: Path) -> str:
        try:
            head = git(path, "rev-parse", "HEAD")
            status = git(path, "status", "--porcelain", "--untracked-files=all")
        except RuntimeError:
            head, status = "", ""
        return hashlib.sha256(f"{head}\n{status}".encode()).hexdigest()

    @staticmethod
    def ensure_worktree(cfg, ticket) -> Path:
        path = Path(ticket.worktree)
        if not (path / ".git").exists():
            git(cfg.project_root, "fetch", "-q", "origin")
            path.parent.mkdir(parents=True, exist_ok=True)
            git(cfg.project_root, "worktree", "add", "-q", "-B", ticket.branch, str(path), f"origin/{cfg.base_branch}")
        return path

    @staticmethod
    def push_branch(cfg, ticket) -> None:
        git(Path(ticket.worktree), "push", "-q", "origin", f"HEAD:refs/heads/{ticket.branch}")


class GitHub:
    calls: list = []

    def __init__(self, cfg):
        self.cfg = cfg

    def comment(self, issue, body):
        GitHub.calls.append(("comment", issue, body))

    def ensure_draft_pr(self, ticket, title, body) -> int:
        GitHub.calls.append(("ensure_draft_pr", ticket.id, title))
        return int(ticket.id.lstrip("F")) + 100


class verify:  # noqa: N801
    @staticmethod
    def run_verify(cfg, ticket, cycle, after_sync=False):
        adir = Path(cfg.project_root) / ".forge" / "state" / "tickets" / ticket.id
        log_lines, ok = [], True
        for command in cfg.verify_commands:
            proc = subprocess.run(command, shell=True, cwd=str(ticket.worktree), capture_output=True, text=True)
            log_lines.append(f"$ {command}\n{proc.stdout}{proc.stderr}exit {proc.returncode}")
            ok = ok and proc.returncode == 0
        (adir / f"verify-{cycle}.log").write_text("\n".join(log_lines), encoding="utf-8")
        report = adir / f"verify-{cycle}.md"
        report.write_text(f"VERDICT: {'PASS' if ok else 'FAIL'}\n\nverify cycle {cycle}\n", encoding="utf-8")
        return ok, report


class land:  # noqa: N801
    results: list[str] = []

    @staticmethod
    def try_land(cfg, store, gh, ticket) -> str:
        result = land.results.pop(0) if len(land.results) > 1 else (land.results[0] if land.results else "landed")
        (Path(store.artifact_dir(ticket.id)) / "land.md").write_text(f"VERDICT: {result.upper()}\n\nland\n",
                                                                     encoding="utf-8")
        return result


class doctor:  # noqa: N801
    result = 0

    @staticmethod
    def doctor(cfg, run_checks=False) -> int:
        return doctor.result


class sources:  # noqa: N801
    @staticmethod
    def sync_github(cfg, store, gh):
        return []


def install_gitops_if_missing() -> None:
    """agent.py imports agent_factory.gitops (owned by core). Until core lands, serve this double instead."""
    import importlib
    import sys
    import types

    import agent_factory

    try:
        importlib.import_module("agent_factory.gitops")
    except ImportError:
        module = types.ModuleType("agent_factory.gitops")
        module.snapshot = gitops.snapshot
        module.ensure_worktree = gitops.ensure_worktree
        module.push_branch = gitops.push_branch
        sys.modules["agent_factory.gitops"] = module
        agent_factory.gitops = module

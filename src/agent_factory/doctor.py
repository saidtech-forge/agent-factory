# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""`forge doctor`: prove the environment can run the pipeline before any agent is started.

Exit codes: 0 every check passed, 1 warnings only, 2 at least one failure.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_factory.gitops import stale_review_checkouts
from agent_factory.opsutil import (
    INTAKE_LABEL,
    first_line,
    gh,
    gh_binary,
    git,
    labels_for,
    resolve_shell,
    root_from_args,
    run,
)

PUSH_PERMISSIONS = {"ADMIN", "MAINTAIN", "WRITE"}
TERMINAL_PHASES = {"landed", "declined"}
STALE_LOCK_SECONDS = 600


@dataclass
class Check:
    status: str  # PASS | WARN | FAIL
    name: str
    detail: str


def _ok(name: str, detail: str) -> Check:
    return Check("PASS", name, detail)


def _warn(name: str, detail: str) -> Check:
    return Check("WARN", name, detail)


def _fail(name: str, detail: str) -> Check:
    return Check("FAIL", name, detail)


def exit_code(checks: list[Check]) -> int:
    statuses = {c.status for c in checks}
    return 2 if "FAIL" in statuses else 1 if "WARN" in statuses else 0


def _err(proc: subprocess.CompletedProcess[str]) -> str:
    return first_line(proc.stderr) or first_line(proc.stdout) or f"exit {proc.returncode}"


def check_python() -> Check:
    version = ".".join(map(str, sys.version_info[:3]))
    return _ok("python", version) if sys.version_info >= (3, 11) else _fail("python", f"{version} < 3.11")


def check_git(root: Path, base: str | None) -> list[Check]:
    version = git(root, "--version")
    if version.returncode != 0:
        return [_fail("git", "git not found on PATH")]
    checks = [_ok("git", first_line(version.stdout))]
    if git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        return [*checks, _fail("git repo", f"{root} is not a git work tree")]
    checks.append(_ok("git repo", str(root)))
    origin = git(root, "remote", "get-url", "origin")
    if origin.returncode != 0:
        return [*checks, _fail("git remote", "no `origin` remote")]
    checks.append(_ok("git remote", origin.stdout.strip()))
    if base:
        heads = git(root, "ls-remote", "--exit-code", "--heads", "origin", base, timeout=60)
        checks.append(
            _ok("base branch", f"origin/{base}")
            if heads.returncode == 0
            else _fail("base branch", f"origin/{base} not found ({_err(heads)})")
        )
    return checks


def check_github(root: Path, intake_label: str) -> list[Check]:
    binary = gh_binary()
    if not shutil.which(binary):
        return [_fail("gh", f"`{binary}` not found (install GitHub CLI or set FORGE_GH)")]
    checks = [_ok("gh", first_line(run([binary, "--version"]).stdout) or binary)]
    auth = gh(root, "auth", "status")
    if auth.returncode != 0:
        return [*checks, _fail("gh auth", f"not authenticated: run `gh auth login` ({_err(auth)})")]
    checks.append(_ok("gh auth", "authenticated"))
    repo = gh(root, "repo", "view", "--json", "nameWithOwner,viewerPermission")
    try:
        info = json.loads(repo.stdout) if repo.returncode == 0 else None
    except ValueError:
        info = None
    if not info:
        checks.append(_fail("gh repo", f"cannot read repository: {_err(repo)}"))
    elif info.get("viewerPermission") in PUSH_PERMISSIONS:
        checks.append(_ok("gh push permission", f"{info.get('nameWithOwner')} ({info['viewerPermission']})"))
    else:
        checks.append(_fail("gh push permission", f"{info.get('nameWithOwner')}: {info.get('viewerPermission')}"))
    listed = gh(root, "label", "list", "--json", "name", "--limit", "1000")
    try:
        existing = {item["name"] for item in json.loads(listed.stdout)} if listed.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        existing = None
    if existing is None:
        checks.append(_warn("labels", f"cannot list labels: {_err(listed)}"))
    else:
        missing = sorted(set(labels_for(intake_label)) - existing)
        checks.append(
            _warn("labels", f"missing {', '.join(missing)} (run `forge init`)") if missing else _ok("labels", "present")
        )
    return checks


def check_gitignore(root: Path) -> Check:
    ignored = git(root, "check-ignore", "-q", ".forge/state/forge.db")
    return (
        _ok("gitignore", ".forge/state/ is ignored")
        if ignored.returncode == 0
        else _warn("gitignore", ".forge/state/ is not git-ignored (run `forge init`)")
    )


def _runtime_names(cfg: Any) -> list[str]:
    """Runtimes of roles that run on one runtime; a role assigned to an agent group runs on its members instead."""
    return sorted(
        {spec.get("runtime") for spec in (cfg.roles or {}).values() if spec.get("runtime") and not spec.get("group")}
    )


def _member_runtime_names(cfg: Any) -> list[str]:
    used = {spec["group"] for spec in (cfg.roles or {}).values() if spec.get("group")}
    groups = getattr(cfg, "groups", None) or {}
    return sorted(
        {m.runtime for name in used if name in groups for m in groups[name].members} - set(_runtime_names(cfg))
    )


def _probe_binary(cfg: Any, name: str) -> tuple[bool, str]:
    spec = (cfg.runtimes or {}).get(name, {})
    argv = spec.get("argv") or []
    binary = spec.get("binary") or (argv[0] if argv else name)
    found = shutil.which(binary)
    if not found:
        return False, f"`{binary}` not found on PATH"
    version = run([found, "--version"], timeout=30)
    return True, first_line(version.stdout) or first_line(version.stderr) or found


def check_controlled_sources(cfg: Any) -> Check:
    """E-2: settings, hooks, tool servers and instruction files come only from forge for every agent it starts."""
    from agent_factory.roles import configured_runtimes, e2_version_too_old, uncontrolled_runtimes
    from agent_factory.runtimes.claude import E2_MIN_VERSION

    uncontrolled = uncontrolled_runtimes(cfg)
    old = {name: v for name in sorted(configured_runtimes(cfg)) if (v := e2_version_too_old(cfg, name))}
    if not uncontrolled and not old:
        return _ok("controlled sources", "every configured runtime loads no settings or instructions from the worktree")
    problems = []
    if uncontrolled:
        problems.append(
            f"{', '.join(uncontrolled)} may load settings or instruction files (AGENTS.md, project config) from the"
            " ticket worktree"
        )
    if old:
        minimum = ".".join(map(str, E2_MIN_VERSION))
        problems += [
            f"{name} is {version}, older than {minimum}: nested .claude/rules in the worktree still load"
            for name, version in old.items()
        ]
    return _warn(
        "controlled sources",
        "; ".join(problems) + "; `forge status --json` does not list E-2 while one is configured",
    )


def check_runtimes(cfg: Any) -> list[Check]:
    names = _runtime_names(cfg)
    if not names:
        return [_warn("runtimes", "no role has a runtime configured")]
    try:
        from agent_factory.runtimes.base import get_runtime
    except ImportError:
        get_runtime = None
    checks = []
    # a missing group member is a warning: the group falls back to its other members (attempt class `unavailable`)
    members = _member_runtime_names(cfg)
    for name in [*names, *members]:
        try:
            ok, detail = get_runtime(cfg, name).available() if get_runtime else _probe_binary(cfg, name)
        except Exception as exc:  # an adapter misconfiguration must be reported, not crash doctor
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        missing = _warn if name in members else _fail
        checks.append(_ok(f"runtime {name}", detail) if ok else missing(f"runtime {name}", detail))
    role_profiles = {
        spec["profile"]
        for spec in cfg.roles.values()
        if spec.get("runtime") == "hermes" and spec.get("profile") and not spec.get("group")
    }
    # only groups some role uses; a missing member profile is a warning like a missing member runtime
    groups = getattr(cfg, "groups", None) or {}
    used = {spec["group"] for spec in cfg.roles.values() if spec.get("group")}
    member_profiles = (
        {m.profile for name in used if name in groups for m in groups[name].members if m.runtime == "hermes"}
        - {None}
        - role_profiles
    )
    if (role_profiles or member_profiles) and shutil.which("hermes"):
        for profile in sorted(role_profiles | member_profiles):
            shown = run(["hermes", "profile", "show", profile], timeout=60)
            missing = _warn if profile in member_profiles else _fail
            checks.append(
                _ok(f"hermes profile {profile}", "exists")
                if shown.returncode == 0
                else missing(f"hermes profile {profile}", "not found (`hermes profile list`)")
            )

    return checks


def check_env(cfg: Any) -> list[Check]:
    """E-1: the base branch's `.forge/env.toml`, which used runtimes cannot restrict tools per role, and the variables
    of this environment that reach no agent or verify command (names only, never values)."""
    from agent_factory import envlist
    from agent_factory.config import BUILTIN_ROLES
    from agent_factory.runtimes.base import get_runtime

    try:
        listed = envlist.load(Path(cfg.project_root), cfg.base_branch)
    except envlist.EnvListError as exc:
        return [_fail("env list", f"{exc}; every agent attempt and verify run is refused")]
    checks = [_ok("env list", f"{listed.source} (blob {listed.blob})")]
    used = _role_runtimes(cfg)
    configured = set(used) | set(cfg.runtimes or {})
    unknown = sorted(set(listed.runtimes) - configured)
    if unknown:
        checks.append(_warn("env list", f"lists runtime(s) no role or group uses: {', '.join(unknown)}"))
    # what some process really receives: each role's effective list on each runtime it may run on, the runtimes'
    # own start and sign-in variables, and the verify list
    passed = set(listed.verify)
    for name in sorted({r for runtimes in used.values() for r in runtimes}):
        try:
            adapter = get_runtime(cfg, name)
        except Exception:  # check_runtimes reports a misconfigured runtime
            continue
        passed |= set(getattr(adapter, "env_names", {}))
        passed |= {n for role in BUILTIN_ROLES if name in used.get(role, ()) for n in listed.role(name, role).env}
        if getattr(adapter, "restricts_tools", False):
            checks.append(_ok(f"tools {name}", "each role runs with only its tools (--tools)"))
            continue
        note = f"{name} cannot restrict tools per role; read-only roles rely on its sandbox and the snapshot check"
        listed_tools = sorted(r for r, p in listed.runtimes.get(name, {}).items() if p.tools is not None)
        if listed_tools:
            checks.append(_warn(f"tools {name}", f"{note}; the tools listed for {', '.join(listed_tools)} are ignored"))
        else:
            checks.append(_ok(f"tools {name}", note))
    unpassed = envlist.unlisted(passed)
    detail = f"{len(unpassed)} variable(s) here reach no agent or verify command: {', '.join(unpassed) or 'none'}"
    checks.append(_ok("env not passed", detail))
    return checks


def _role_runtimes(cfg: Any) -> dict[str, set[str]]:
    """The runtimes each role may run on: its own runtime, or every member runtime of its group."""
    groups = getattr(cfg, "groups", None) or {}
    out: dict[str, set[str]] = {}
    for role, spec in (cfg.roles or {}).items():
        group = groups.get(spec.get("group")) if spec.get("group") else None
        out[role] = {m.runtime for m in group.members} if group is not None else {spec.get("runtime")} - {None}
    return out


def check_groups(cfg: Any) -> list[Check]:
    """Warn when a high-risk ticket could find no signer independent of the member that implemented it (5.5)."""
    from agent_factory import roles
    from agent_factory.ext import groups as ext_groups

    if not getattr(cfg, "groups", None):
        return []
    implementer_group = ext_groups.role_group(cfg, "implementer")
    if implementer_group is not None:
        implementers = [ext_groups.member_identity(cfg, m) for m in implementer_group.members]
    else:
        implementers = [ext_groups.configured_implementer(cfg)]
    signer_group = ext_groups.role_group(cfg, "signer")
    unsatisfied = []
    for implementer in implementers:
        if signer_group is not None:
            ok = any(
                ext_groups.differs(ext_groups.member_identity(cfg, m), implementer, signer_group.diversity)
                for m in signer_group.members
            )
        else:
            ok = roles.signer_settings(cfg, type("T", (), {"risk": "high"})(), implementer=implementer) is not None
        if not ok:
            unsatisfied.append(implementer.member or f"{implementer.runtime}/{implementer.model or 'default'}")
    if unsatisfied:
        return [
            _warn(
                "signer diversity",
                f"no high-risk signer differs from implementer {', '.join(unsatisfied)};"
                " such tickets go to needs-owner",
            )
        ]
    return [_ok("signer diversity", "every implementer member has an independent signer")]


def check_budget(cfg: Any) -> list[Check]:
    """Warn for every member or role that can produce unpriced attempts while budgets are enforced (6.7)."""
    from agent_factory.ext import budget

    if not budget.enforced(cfg) or cfg.budget.unknown_attempt_usd is not None:
        return []
    unpriced = budget.unpriced_sources(cfg)
    if not unpriced:
        return [_ok("budget pricing", "every member and role reports or prices its cost")]
    return [
        _warn(
            "budget pricing",
            f"may produce unpriced attempts (no reported cost, no price): {', '.join(unpriced)};"
            " they add no USD and only the attempt limit bounds them (set a member price or [budget]"
            " unknown_attempt_usd)",
        )
    ]


def check_prompt_floor(cfg: Any) -> list[Check]:
    """P1.2: warn when a light read-only role runs on the member with the highest measured prompt floor."""
    from agent_factory.ext import budget

    db = Path(cfg.project_root) / ".forge" / "state" / "forge.db"
    if not db.is_file():
        return []
    try:
        conn = open_db_readonly(db)
        rows = [dict(row) for row in conn.execute("SELECT * FROM attempts")] if _columns(conn, "attempts") else []
        conn.close()
    except sqlite3.DatabaseError:
        return []  # check_state reports an unreadable database
    return [_warn("prompt floor", warning) for warning in budget.floor_warnings(cfg, rows)]


def check_jev(cfg: Any) -> list[Check]:
    """List every JEV decision that can fall back, and why (6.9.1): a table without a catch-all, or a tie rule."""
    from agent_factory.ext import engine, jev

    if not jev.enabled(cfg):
        return []
    gaps = []
    for name, table in sorted(engine.resolve(cfg).items()):
        if table.semantics == "union":
            continue
        reasons = []
        if not any(not rule.when for rule in table.rules):
            reasons.append("no catch-all")
        if table.semantics == "most-specific" and table.tie == "fallback":
            reasons.append('tie = "fallback"')
        if reasons:
            gaps.append(f"{name} ({', '.join(reasons)}; fallback {table.fallback})")
    if not gaps:
        return [_ok("jev rules", "every decision is settled by a rule: zero fallback calls")]
    return [_warn("jev rules", "can fall back: " + "; ".join(gaps))]


def check_council(cfg: Any) -> list[Check]:
    """Council (design 7.3, 7.9): the resolved persona library with source and SHA-256, and decisive personas that
    no member can take on a high-risk ticket (the independence guard would send it to the owner)."""
    from agent_factory.ext import council_run

    makers = {"ok": _ok, "warn": _warn, "fail": _fail}
    return [makers[level](name, detail) for level, name, detail in council_run.doctor_checks(cfg)]


def check_skills(cfg: Any) -> list[Check]:
    """Skill search (design 8.3, 8.6): files the index skips, and locked skills whose content changed."""
    from agent_factory.ext import skills as ext_skills

    settings = ext_skills.settings_of(cfg)
    if not settings.enabled:
        return []
    result = ext_skills.scan(cfg)
    active = [s for s in result.skills if not s.shadowed_by]
    sources = sorted({s.source for s in active})
    checks = [_ok("skills", f"{len(active)} skill(s) from {len(sources)} source(s): {', '.join(sources) or 'none'}")]
    for name in settings.sources:
        configured = settings.source[name]
        root = ext_skills.source_root(cfg, name)
        if configured.path and root is not None and not root.is_dir():
            checks.append(_warn("skills", f"source {name}: {root} is not a directory"))
    checks += [_warn("skills", warning) for warning in result.warnings]
    lock = ext_skills.read_lock(cfg)
    if lock.error:
        checks.append(_warn("skills lock", f"{lock.error}; every skill is excluded"))
    elif settings.lock and not lock.present:
        checks.append(_warn("skills lock", "[skills] lock = true but .forge/skills.lock is missing; no skill is used"))
    locked = lock.entries if lock.present else {}
    changed = sorted(s.name for s in active if s.name in locked and locked[s.name] != s.sha256)
    if changed:
        checks.append(
            _warn("skills lock", f"changed since locking, excluded until `forge skills lock`: {', '.join(changed)}")
        )
    unlisted = sorted(s.name for s in active if settings.lock and lock.present and s.name not in lock.entries)
    if unlisted:
        checks.append(_warn("skills lock", f"not in .forge/skills.lock, excluded: {', '.join(unlisted)}"))
    return checks


def check_connector(cfg: Any) -> list[Check]:
    """The optional Mahmoud OS connector (design 9.2), checked offline. Only WARNs: a connector problem makes forge
    fall back to its built-ins, it never blocks a run. `forge connector test` probes the API itself."""
    found = (getattr(cfg, "connectors", None) or {}).get("mahmoud-os")
    if found is None or not found.enabled:
        return []
    from urllib.parse import urlsplit

    from agent_factory.connectors.base import read_token

    name = "mahmoud-os"
    where = f"${found.token_env}" + (f" or keyring service {found.token_keyring!r}" if found.token_keyring else "")
    checks = []
    if read_token(found.token_env, found.token_keyring) is None:
        checks.append(_warn(name, f"no token in {where}: every connector call falls back to the built-ins"))
    else:
        checks.append(_ok(name, f"enabled ({found.base_url}); token from {where}; use {', '.join(found.use)}"))
    parts = urlsplit(found.base_url or "")
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        checks.append(_warn(name, f"{found.base_url} is plain http: the token would travel unencrypted"))
    if found.token_keyring:
        try:
            import keyring  # noqa: F401
        except ImportError:
            checks.append(_warn(name, "token_keyring is set but the `keyring` package is not installed"))
    skill_sources = getattr(getattr(cfg, "skills", None), "sources", ()) or ()
    if "skills" in found.use and "mahmoud-os" not in skill_sources:
        checks.append(_warn(name, 'use has "skills" but [skills] sources does not list "mahmoud-os"'))
    if "allowance" in found.use and not found.ledger_id:
        checks.append(_warn(name, 'use has "allowance" but [connectors.mahmoud-os.allowance] ledger_id is not set'))
    jev_on = bool(getattr(getattr(cfg, "jev", None), "enabled", False))
    if "jev" in found.use and found.workflow_template and not jev_on:
        checks.append(_warn(name, "workflow_template is set but JEV routing is off, so it is never used"))
    return checks


def check_shell(cfg: Any) -> Check:
    shell = resolve_shell(getattr(cfg, "shell", None))
    if shell:
        return _ok("shell", shell)
    detail = (
        f"configured shell {cfg.shell!r} not found" if cfg.shell else "no POSIX shell found (install Git for Windows)"
    )
    return _fail("shell", detail) if cfg.verify_commands else _warn("shell", detail)


def check_verify_tools(cfg: Any) -> list[Check]:
    """The programs the verify commands require (and `[preflight] tools`) resolve in the verify shell: the same
    check the attempt preflight runs before every implementer attempt (context economy P1.1). A WARN, never a FAIL:
    a failing doctor stops `forge run` for every ticket, while preflight refuses only the implementer; skipped when
    `[preflight] enabled = false`."""
    from agent_factory import preflight

    if not getattr(cfg, "preflight_enabled", True):
        return []
    names = preflight.verify_tools(cfg.verify_commands, getattr(cfg, "preflight_tools", []), cfg.shell)
    if not names:
        return []
    missing = preflight.missing_tools(cfg.shell, names)
    if missing:
        return [_warn("verify tools", f"not found: {', '.join(missing)} (implementer attempts are refused)")]
    return [_ok("verify tools", ", ".join(names))]


def _load_base_settings(worktree: Path, cfg: Any) -> tuple[list[str], str | None, Check | None]:
    """Verify commands and shell as committed on the base branch (what the pipeline will run)."""
    fallback = (list(cfg.verify_commands), cfg.shell)
    if not (worktree / ".forge" / "config.toml").is_file():
        note = _warn("verify source", "base branch has no .forge/config.toml yet; using the local config")
        return *fallback, note
    try:
        from agent_factory.config import load_config

        base = load_config(worktree)
        return list(base.verify_commands), base.shell, None
    except Exception as exc:
        return *fallback, _warn("verify source", f"cannot read base config ({exc}); using the local config")


def run_verify_checks(cfg: Any) -> list[Check]:
    """Run the verify commands, as defined on the base branch, in a throwaway clean worktree of origin/<base>.

    Commands run exactly as the pipeline runs them (core's verify shell selection, timeout and tree kill).
    """
    from agent_factory import envlist
    from agent_factory.verify import run_command

    root, base = Path(cfg.project_root), cfg.base_branch
    # Explicit destination: a single-branch clone of another branch would not create origin/<base> otherwise.
    fetched = git(
        root, "fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}", timeout=300
    )
    if fetched.returncode != 0:
        return [_fail("run-checks", f"git fetch origin {base}: {_err(fetched)}")]
    holder = Path(tempfile.mkdtemp(prefix="forge-doctor-"))
    worktree = holder / "base"
    added = git(root, "worktree", "add", "--detach", str(worktree), f"refs/remotes/origin/{base}")
    if added.returncode != 0:
        shutil.rmtree(holder, ignore_errors=True)
        return [_fail("run-checks", f"git worktree add: {_err(added)}")]
    checks: list[Check] = []
    try:
        commands, shell, note = _load_base_settings(worktree, cfg)
        checks += [note] if note else []
        try:
            commit = git(worktree, "rev-parse", "HEAD").stdout.strip()
            env = envlist.verify_env(envlist.load(root, base, commit))
        except envlist.EnvListError as exc:
            checks.append(_fail("run-checks", str(exc)))
            commands, env = [], {}
        if not commands:
            checks.append(_warn("run-checks", "no verify commands configured"))
        for command in commands:
            code, output, seconds = run_command(shell, command, worktree, env=env)
            took = f"{seconds:.1f}s"
            if code == 0:
                checks.append(_ok(f"check `{command}`", took))
            else:
                tail = output.strip().splitlines()[-5:]
                checks.append(_fail(f"check `{command}`", f"exit {code} after {took}: " + " | ".join(tail)))
        changed = [
            line for line in git(worktree, "status", "--porcelain", "--untracked-files=no").stdout.splitlines() if line
        ]
        if changed:
            # verify fails a ticket in this case, so doctor must not report the checks as healthy.
            files = ", ".join(line[3:] for line in changed)
            checks.append(_fail("run-checks", f"verify commands modified tracked files: {files}"))
    finally:
        git(root, "worktree", "remove", "--force", str(worktree))
        shutil.rmtree(holder, ignore_errors=True)
        git(root, "worktree", "prune")
    return checks


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def parse_time(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def open_db_readonly(path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
    except sqlite3.OperationalError:
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def check_state(root: Path) -> list[Check]:
    checks: list[Check] = []
    listing = git(root, "worktree", "list", "--porcelain")
    registered = {
        Path(line[len("worktree ") :]).resolve() for line in listing.stdout.splitlines() if line.startswith("worktree ")
    }
    prunable = [line for line in listing.stdout.splitlines() if line.startswith("prunable")]
    if prunable:
        checks.append(_warn("worktrees", f"{len(prunable)} prunable worktree(s): run `git worktree prune`"))
    state = root / ".forge" / "state"
    wt_dir = state / "worktrees"
    orphans = (
        sorted(p.name for p in wt_dir.iterdir() if p.is_dir() and p.resolve() not in registered)
        if wt_dir.is_dir()
        else []
    )
    if orphans:
        checks.append(_warn("worktrees", f"unregistered ticket worktree dirs: {', '.join(orphans)}"))
    reviews = stale_review_checkouts(state)
    if reviews:
        names = ", ".join(p.name for p in reviews)
        detail = f"{names} under {reviews[0].parent} (in use by a running `forge run`, else the next run removes them)"
        checks.append(_warn("review checkouts", detail))
    db = state / "forge.db"
    if not db.is_file():
        checks.append(_ok("state", "no state database yet"))
        return checks
    try:
        conn = open_db_readonly(db)
        verdict = conn.execute("PRAGMA quick_check").fetchone()[0]
        checks.append(_ok("state db", str(db)) if verdict == "ok" else _fail("state db", f"quick_check: {verdict}"))
        checks += _stale_locks(conn) + _finished_worktrees(conn, wt_dir)
        conn.close()
    except sqlite3.DatabaseError as exc:
        checks.append(_fail("state db", f"{db}: {exc}"))
    if not any(c.name == "worktrees" for c in checks):
        checks.append(_ok("worktrees", f"{len(registered)} registered, none stale"))
    return checks


def _stale_locks(conn: sqlite3.Connection) -> list[Check]:
    cols = _columns(conn, "locks")
    stamp = next((c for c in ("heartbeat_at", "heartbeat", "updated_at", "acquired_at") if c in cols), None)
    if not stamp:
        return []
    now = datetime.now(UTC)
    stale = []
    for row in conn.execute("SELECT * FROM locks"):
        seen = parse_time(row[stamp])
        if seen and (now - seen).total_seconds() > STALE_LOCK_SECONDS:
            owner = row["owner"] if "owner" in cols else "?"
            stale.append(f"{owner} (last heartbeat {seen.isoformat(timespec='seconds')})")
    return [_warn("run lock", "stale: " + "; ".join(stale) + " — the next `forge run` takes it over")] if stale else []


def _finished_worktrees(conn: sqlite3.Connection, wt_dir: Path) -> list[Check]:
    if not wt_dir.is_dir() or not {"id", "phase"} <= _columns(conn, "tickets"):
        return []
    done = [str(r["id"]) for r in conn.execute("SELECT id, phase FROM tickets") if r["phase"] in TERMINAL_PHASES]
    leftovers = sorted(t for t in done if (wt_dir / t).exists())
    return [_warn("worktrees", f"finished tickets still have worktrees: {', '.join(leftovers)}")] if leftovers else []


def collect(root: Path, cfg: Any | None, config_error: str | None = None, run_checks: bool = False) -> list[Check]:
    checks = [check_python()]
    checks += check_git(root, getattr(cfg, "base_branch", None))
    if cfg is None:
        checks.append(_fail("config", config_error or "not loaded"))
        intake = INTAKE_LABEL
    else:
        checks.append(_ok("config", str(Path(cfg.project_root) / ".forge" / "config.toml")))
        if not cfg.verify_commands:
            checks.append(_warn("verify", "no [verify] commands configured: verify would prove nothing"))
        intake = ((cfg.sources or {}).get("github") or {}).get("label", INTAKE_LABEL)
    checks += check_github(root, intake)
    checks.append(check_gitignore(root))
    if cfg is not None:
        checks += check_runtimes(cfg)
        checks += check_env(cfg)
        checks.append(check_controlled_sources(cfg))
        checks += check_groups(cfg)
        checks += check_budget(cfg)
        checks += check_prompt_floor(cfg)
        checks += check_jev(cfg)
        checks += check_council(cfg)
        checks += check_skills(cfg)
        checks += check_connector(cfg)
        checks.append(check_shell(cfg))
        checks += check_verify_tools(cfg)
        if run_checks:
            checks += run_verify_checks(cfg)
    checks += check_state(root)
    checks += check_git_state(root, cfg)
    return checks


def check_git_state(root: Path, cfg: Any | None) -> list[Check]:
    """E-1: a run that found shared git state changed (`gitguard`) leaves a record; until the owner has looked and
    removed it, `forge run` does not start (its baseline would take the change as the known-good state)."""
    from agent_factory import gitguard

    record = gitguard.tampered_record(root)
    if record is None:
        return []
    found = ", ".join(record.get("changed") or []) or "unknown"
    detail = f"changed during a run (names only): {found}"
    if record.get("suspects"):
        detail += f"; running then: {', '.join(record['suspects'])}"
    baseline = gitguard.recorded_baseline(root)
    if baseline and cfg is not None:
        now = gitguard.diff(baseline, gitguard.snapshot(root, cfg.base_branch)) + gitguard.broken_links(root)
        detail += f"; differs from that run's baseline now: {', '.join(now) or 'nothing'}"
    where = gitguard.state_dir_of(root) / gitguard.TAMPERED_FILE
    return [_fail("git state", f"{detail}; inspect .git, undo what you did not do, then delete {where}")]


def report(checks: list[Check], as_json: bool = False) -> int:
    code = exit_code(checks)
    if as_json:
        print(json.dumps({"exit_code": code, "checks": [asdict(c) for c in checks]}, indent=2))
        return code
    for c in checks:
        print(f"{c.status}  {c.name}: {c.detail}")
    counts = {s: sum(c.status == s for c in checks) for s in ("PASS", "WARN", "FAIL")}
    print(f"doctor: {counts['PASS']} pass, {counts['WARN']} warn, {counts['FAIL']} fail")
    return code


def doctor(cfg: Any, run_checks: bool = False) -> int:
    return report(collect(Path(cfg.project_root), cfg, run_checks=run_checks))


def _command(args: argparse.Namespace) -> int:
    root = root_from_args(args)
    cfg, error = None, None
    try:
        from agent_factory.config import load_config

        cfg = load_config(root)
    except ImportError as exc:
        error = f"config module unavailable: {exc}"
    except Exception as exc:  # ConfigError(path, message) and TOML errors are reported as a FAIL line
        error = str(exc) or type(exc).__name__
    return report(collect(root, cfg, error, args.run_checks), args.json)


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("doctor", help="check git, GitHub, config, runtimes and state")
    parser.add_argument("--run-checks", action="store_true", help="run verify commands on a clean worktree of the base")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.set_defaults(func=_command)

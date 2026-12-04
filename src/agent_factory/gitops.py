# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Git operations for tickets: worktrees, snapshots, syncing with the base branch, pushing, protected paths.

History is never rewritten: syncing is a normal merge, pushing is never forced.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_factory.config import Config
    from agent_factory.state import Ticket


class GitError(Exception):
    def __init__(self, args: list[str], returncode: int, output: str) -> None:
        super().__init__(f"git {' '.join(args)} failed ({returncode}): {output.strip()}")
        self.git_args = args
        self.returncode = returncode
        self.output = output


def git_binary() -> str:
    found = shutil.which("git")
    if not found:
        raise GitError(["--version"], 127, "git executable not found on PATH")
    return found


# Git commands that reach the remote and may need the user's credentials (credential helper, ssh agent, tokens).
NETWORK_COMMANDS = frozenset({"fetch", "push", "pull", "clone", "ls-remote"})
# E-1: forge's own git commands start from the system and git identity defaults (`envlist.verify_env`), never from
# forge's whole environment: the repository config can name programs git starts (diff drivers, credential helpers),
# and they must not see forge's variables. Inherited GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, object directories and
# GIT_CONFIG_* entries are never passed. Network commands add only what reaching the remote can need.
NETWORK_ENV = (
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "SSH_ASKPASS",
    "SSH_ASKPASS_REQUIRE",
    "GIT_ASKPASS",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "GIT_SSH_VARIANT",
    "GIT_SSL_CAINFO",
    "GIT_SSL_CAPATH",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CURL_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    # `gh auth git-credential`, the helper `gh auth setup-git` installs, signs in with these
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST",
    "GH_CONFIG_DIR",
)
NETWORK_ENV_PREFIXES = ("GCM_",)  # Git Credential Manager
# Every forge git command reads the real objects and history: `git replace` refs and `info/grafts` an agent wrote
# could otherwise show forge a different base tree (the env list, protected paths) than the one origin has.
NEUTRAL_ENV = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": "/dev/null"}
_OPTIONS_WITH_VALUE = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"})


def subcommand(args: tuple[str, ...] | list[str]) -> str:
    """The git subcommand of `args`, past global options (`-c k=v fetch` is a fetch)."""
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in _OPTIONS_WITH_VALUE:
            skip = True
        elif not arg.startswith("-"):
            return arg
    return ""


def git_env(args: tuple[str, ...] | list[str]) -> dict[str, str]:
    """The environment of one of forge's own git commands."""
    from agent_factory import envlist

    env = envlist.verify_env(None)
    if subcommand(args) in NETWORK_COMMANDS:
        env |= envlist.pick(NETWORK_ENV)
        env |= {k: v for k, v in os.environ.items() if k.upper().startswith(NETWORK_ENV_PREFIXES)}
    return {**env, **NEUTRAL_ENV}


def git(cwd: Path, *args: str, check: bool = True, timeout: float | None = 600) -> subprocess.CompletedProcess[str]:
    command = subcommand(args)
    if command not in NETWORK_COMMANDS:
        return _run_git(cwd, args, check, timeout)
    from agent_factory import gitguard

    guard = gitguard.lookup(cwd)
    if guard is None:
        return _run_git(cwd, args, check, timeout)
    with guard.lock:  # E-1: never reach the remote with shared git state an agent changed
        found = guard.check(f"git {command}")
        if found.changed:
            raise GitError(list(args), 1, f"shared git state changed during this run: {', '.join(found.changed)}")
        proc = _run_git(cwd, args, check, timeout)
        if command == "fetch":
            guard.accept_base()
        return proc


def _run_git(cwd: Path, args: tuple[str, ...], check: bool, timeout: float | None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [git_binary(), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=git_env(args),
    )
    if check and proc.returncode != 0:
        raise GitError(list(args), proc.returncode, proc.stdout + proc.stderr)
    return proc


def _has_remote(root: Path, name: str = "origin") -> bool:
    return git(root, "remote", check=False).stdout.split().count(name) > 0


def _ref_exists(cwd: Path, ref: str) -> bool:
    return git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).returncode == 0


def _tracking_refspec(branch: str) -> str:
    """Explicit destination: a single-branch clone's default refspec would not update origin/<branch>."""
    return f"+refs/heads/{branch}:refs/remotes/origin/{branch}"


def base_ref(root: Path, base_branch: str) -> str:
    """The base branch as a fully qualified ref, without fetching: `refs/remotes/origin/<base>`, else
    `refs/heads/<base>`. Never a short name: a branch or tag an agent creates (`origin/main`) cannot shadow it."""
    remote = f"refs/remotes/origin/{base_branch}"
    return remote if _ref_exists(root, remote) else f"refs/heads/{base_branch}"


def short_ref(ref: str) -> str:
    """`origin/main` for `refs/remotes/origin/main`, `main` for `refs/heads/main`: for messages only."""
    return ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")


def resolve(root: Path, ref: str) -> str:
    """The commit `ref` names now. Callers read files and diffs from this SHA, never from the ref again."""
    return git(root, "rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()


def fetch_base(cfg: Config) -> str:
    """Fetch the base branch and return the fully qualified ref to compare against (`refs/remotes/origin/<base>`,
    or `refs/heads/<base>`).

    A failed fetch raises GitError rather than silently comparing against a stale `origin/<base>`; only a base
    branch that does not exist on origin (e.g. a fresh repository) falls back to the local base branch.
    """
    if _has_remote(cfg.project_root):
        args = ["fetch", "--quiet", "--no-tags", "origin", _tracking_refspec(cfg.base_branch)]
        proc = git(cfg.project_root, *args, check=False)
        if proc.returncode != 0:
            output = proc.stdout + proc.stderr
            if "couldn't find remote ref" not in output.lower():
                raise GitError(args, proc.returncode, output)
            return f"refs/heads/{cfg.base_branch}"
    return base_ref(cfg.project_root, cfg.base_branch)


def _is_worktree(path: Path) -> bool:
    # A linked worktree has a `.git` file whose gitdir must still exist (it vanishes when pruned).
    marker = path / ".git"
    if not marker.is_file():
        return False
    text = marker.read_text(encoding="utf-8", errors="replace").strip()
    if not text.startswith("gitdir:"):
        return False
    gitdir = Path(text.removeprefix("gitdir:").strip())
    return (gitdir if gitdir.is_absolute() else path / gitdir).is_dir()


def ensure_worktree(cfg: Config, ticket: Ticket) -> Path:
    """Create (or reuse) the ticket's worktree on branch `forge/<id>`; resumes an existing local or remote branch."""
    path = Path(ticket.worktree)
    if _is_worktree(path):
        return path
    root = cfg.project_root
    git(root, "worktree", "prune")
    if path.exists() and any(path.iterdir()):
        # Leftover directory that git no longer knows as a worktree: keep its contents, out of the way.
        path.rename(path.with_name(f"{path.name}.stale-{time.strftime('%Y%m%d%H%M%S')}"))
    path.parent.mkdir(parents=True, exist_ok=True)
    base_ref = fetch_base(cfg)
    if _ref_exists(root, f"refs/heads/{ticket.branch}"):
        git(root, "worktree", "add", str(path), ticket.branch)
    else:
        remote_branch = f"refs/remotes/origin/{ticket.branch}"
        if _has_remote(root):
            git(root, "fetch", "--quiet", "origin", _tracking_refspec(ticket.branch), check=False)
        start = remote_branch if _ref_exists(root, remote_branch) else base_ref
        git(root, "worktree", "add", "--no-track", "-b", ticket.branch, str(path), start)
    return path


def _clear_readonly_and_retry(func, target, _exc) -> None:
    """rmtree error hook: Windows refuses to delete read-only files (git objects, caches) until the bit is cleared."""
    try:
        for path in (os.path.dirname(target), target):
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(target)
    except OSError:
        pass


def _rmtree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_readonly_and_retry)
    else:
        shutil.rmtree(path, onerror=_clear_readonly_and_retry)


def remove_worktree(cfg: Config, ticket: Ticket, attempts: int = 3, delay: float = 0.5) -> list[str]:
    """Remove the worktree directory; the branch is kept so no committed work is lost.

    Returns the paths that could not be deleted (empty when the directory is gone) so callers can report them.
    """
    path = Path(ticket.worktree)
    if path.exists():
        git(cfg.project_root, "worktree", "remove", "--force", str(path), check=False)
    for attempt in range(attempts):
        if not path.exists():
            break
        if attempt:
            time.sleep(delay)
        try:
            _rmtree(path)
        except OSError:
            pass
    git(cfg.project_root, "worktree", "prune")
    if not path.exists():
        return []
    return sorted(str(p) for p in path.rglob("*") if p.is_file()) or [str(path)]


def leftover_event(worktree: Path, leftover: list[str]) -> dict:
    """Payload for the `worktree.leftover` WARN event; the path list is capped so one event stays small."""
    return {"level": "WARN", "worktree": str(worktree), "count": len(leftover), "paths": leftover[:20]}


def _status_entries(path: Path) -> list[tuple[str, str]]:
    raw = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none").stdout
    parts = raw.split("\0")
    entries, index = [], 0
    while index < len(parts):
        item = parts[index]
        index += 1
        if not item:
            continue
        code, name = item[:2], item[3:]
        if code[0] in "RC":
            index += 1  # skip the rename/copy source path
        entries.append((code, name))
    return entries


def snapshot(path: Path) -> str:
    """Fingerprint of a checkout: HEAD, porcelain status and the bytes of every changed or untracked file.

    Two equal snapshots mean nothing visible to git changed, including edits to an already-modified file.
    """
    path = Path(path)
    head = git(path, "rev-parse", "--verify", "--quiet", "HEAD", check=False).stdout.strip() or "no-head"
    digest = hashlib.sha256(f"HEAD {head}\n".encode())
    # Index entries (mode + blob id) of changed paths: staged content counts even when the working tree is equal.
    staged = git(path, "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", check=False).stdout
    digest.update(f"INDEX {staged}\n".encode())
    for code, name in sorted(_status_entries(path), key=lambda entry: entry[1]):
        digest.update(f"{code} {name}\n".encode())
        target = path / name
        if target.is_symlink():
            # Git records the link itself, not what it points to: hash the target path, never follow it.
            digest.update(f"LINK {os.readlink(target)}\n".encode())
        elif target.is_file():
            digest.update(f"MODE {target.stat().st_mode & 0o111:o}\n".encode())
            digest.update(hashlib.sha256(target.read_bytes()).digest())
        elif (target / ".git").exists():
            # A submodule: its checked-out commit, index and files, fingerprinted the same way.
            digest.update(f"SUBMODULE {snapshot(target)}\n".encode())
    return digest.hexdigest()


def head_sha(path: Path) -> str:
    return git(Path(path), "rev-parse", "HEAD").stdout.strip()


def sync_with_base(cfg: Config, ticket: Ticket) -> tuple[bool, str]:
    """Merge the latest base into the ticket branch with a normal merge. On conflict the merge is aborted."""
    worktree = ensure_worktree(cfg, ticket)
    base_ref = fetch_base(cfg)
    proc = git(
        worktree,
        "merge",
        "--no-edit",
        "-m",
        f"chore: merge {short_ref(base_ref)} into {ticket.branch}",
        resolve(worktree, base_ref),
        check=False,
    )
    output = proc.stdout + proc.stderr
    if proc.returncode == 0:
        return True, output
    if _ref_exists(worktree, "MERGE_HEAD"):
        aborted = git(worktree, "merge", "--abort", check=False)
        output += aborted.stdout + aborted.stderr
    return False, output


def push_branch(cfg: Config, ticket: Ticket) -> None:
    """Push the ticket branch to origin. Never forced: a diverged remote raises GitError. Run from the project, never
    the worktree, whose `.git` file an agent could point at a repository (and config) of its own (E-1)."""
    ref = f"refs/heads/{ticket.branch}"
    git(cfg.project_root, "push", "--porcelain", "origin", f"{ref}:{ref}")


# Paths no ticket may add, modify or delete, whatever `[verify] protected` says: the agents' environment and tool
# lists (E-1) are read from the base branch, and a branch must not be able to land a change to them.
ALWAYS_PROTECTED = (".forge/env.toml",)


@lru_cache(maxsize=256)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    pattern = pattern.strip().lstrip("/")
    if pattern.endswith("/"):
        pattern += "**"
    out, index = [], 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif char == "*":
            out.append("[^/]*")
            index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(char))
            index += 1
    return re.compile("".join(out) + r"\Z")


def path_matches(path: str, patterns: list[str]) -> bool:
    """Match a repo-relative POSIX path. `*` and `?` stay within one directory; `**` spans directories;
    a trailing `/` means everything below that directory."""
    return any(_glob_regex(pattern).match(path) for pattern in patterns)


def changed_protected(cfg: Config, ticket: Ticket, *, base_ref: str | None = None) -> list[str]:
    """Protected paths that the ticket modified or deleted relative to the base (added files are allowed), plus any
    change to an `ALWAYS_PROTECTED` path, additions included. Committed and uncommitted changes to tracked files both
    count. Pass `base_ref` to skip the fetch."""
    worktree = ensure_worktree(cfg, ticket)
    base_ref = base_ref or fetch_base(cfg)
    merge_base = git(worktree, "merge-base", base_ref, "HEAD").stdout.strip()
    raw = git(worktree, "diff", "--name-status", "-z", "--no-renames", merge_base).stdout
    parts = [part for part in raw.split("\0") if part]
    hits = []
    for status, name in zip(parts[0::2], parts[1::2], strict=False):
        if name in ALWAYS_PROTECTED or (status[:1] != "A" and path_matches(name, cfg.protected)):
            hits.append(name)
    return sorted(set(hits))

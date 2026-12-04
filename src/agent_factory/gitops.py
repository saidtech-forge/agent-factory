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
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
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


# E-2: no git hook runs for forge or its agents. A ticket branch (or an agent with a shell) can change `.git/hooks`,
# a `core.hooksPath` directory inside the tree (husky and the like) or `core.fsmonitor`. Command-line `-c` outranks
# every config file. The literal `/dev/null` on every platform: on Windows `os.devnull` is `nul`, which git takes as
# a relative directory (an untracked `nul/pre-commit` in the worktree made every commit fail with "cannot spawn"),
# while Git for Windows maps `/dev/null` to the null device and never to a `dev/null` folder (both checked on 2.55).
HOOKS_PATH_OFF = "/dev/null"
HOOKS_OFF_CONFIG = (("core.hooksPath", HOOKS_PATH_OFF), ("core.fsmonitor", "false"))
# E-1: forge's own commands also ignore `objects/info/commit-graph`, a cache an agent can forge (patched parents made
# merge-base return the agent's commit, so a protected-path diff came back empty). Forge's commands only: on argv.
FORGE_GIT_CONFIG = (*HOOKS_OFF_CONFIG, ("core.commitGraph", "false"))
HOOKS_OFF = tuple(arg for key, value in FORGE_GIT_CONFIG for arg in ("-c", f"{key}={value}"))
# Worktree administration (add, remove, prune) on the shared .git takes turns within one forge process: git does
# not serialise it. Narrow on purpose: held only around those commands, never across a landing (the orchestrator's
# own repo lock covers pushes and landing, which can run a whole verify), so review checkouts are never held up by
# another ticket's landing. Always taken after the repo lock, never before it.
WORKTREE_LOCK = threading.RLock()


def hooks_off_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Env entries that turn hooks off for every git command an agent runs (env config outranks config files).
    Git reads `GIT_CONFIG_COUNT` entries first and `GIT_CONFIG_PARAMETERS` (the `-c` form) after them, last one
    winning, so forge's settings are appended at the end of both, after whatever `environ` already holds. An
    inherited count that is not a number makes git fail anyway; it is replaced, starting from 0."""
    environ = os.environ if environ is None else environ
    count = str(environ.get("GIT_CONFIG_COUNT") or "0").strip()
    start = int(count) if count.isdigit() else 0
    env = {"GIT_CONFIG_COUNT": str(start + len(HOOKS_OFF_CONFIG))}
    for offset, (key, value) in enumerate(HOOKS_OFF_CONFIG):
        env[f"GIT_CONFIG_KEY_{start + offset}"] = key
        env[f"GIT_CONFIG_VALUE_{start + offset}"] = value
    params = [environ.get("GIT_CONFIG_PARAMETERS", "").strip(), *(f"'{k}'='{v}'" for k, v in HOOKS_OFF_CONFIG)]
    env["GIT_CONFIG_PARAMETERS"] = " ".join(p for p in params if p)
    return env


def git_env(args: tuple[str, ...] | list[str]) -> dict[str, str]:
    """The environment of one of forge's own git commands."""
    from agent_factory import envlist

    env = envlist.verify_env(None)
    if subcommand(args) in NETWORK_COMMANDS:
        env |= envlist.pick(NETWORK_ENV)
        env |= {k: v for k, v in os.environ.items() if k.upper().startswith(NETWORK_ENV_PREFIXES)}
    return {**env, **NEUTRAL_ENV, **hooks_off_env(env)}


GH_ENV = ("GH_PROMPT_DISABLED", "GH_NO_UPDATE_NOTIFIER", "GH_REPO", "GH_PAGER", "NO_COLOR")


def gh_env() -> dict[str, str]:
    """The environment of forge's `gh` calls (E-1): what a network git command gets (the `gh` sign-in variables,
    `GH_HOST`, `GH_CONFIG_DIR`, proxies and CA bundles) and gh's own switches, never forge's whole environment."""
    from agent_factory import envlist

    return {**git_env(["fetch"]), **envlist.pick(GH_ENV)}


def git(cwd: Path, *args: str, check: bool = True, timeout: float | None = 600) -> subprocess.CompletedProcess[str]:
    return _guarded_git(cwd, args, check, timeout)


def _guarded_git(
    cwd: Path, args: tuple[str, ...], check: bool, timeout: float | None, accept_base: bool = False
) -> subprocess.CompletedProcess[str]:
    """E-1: a network command runs only while shared git state matches the baseline, and is checked again right
    after, under the guard's lock. Only `fetch_base` (`accept_base`) moves the recorded base ref, and only to the
    commit that fetch itself reported (`--porcelain`); anything else that changed meanwhile is tampering."""
    command = subcommand(args)
    if command not in NETWORK_COMMANDS:
        return _run_git(cwd, args, check, timeout)
    from agent_factory import gitguard

    guard = gitguard.lookup(cwd)
    if guard is None:
        return _run_git(cwd, args, check, timeout)
    with guard.lock:
        found = guard.check(f"git {command}")
        if found.changed or guard.tampered:  # sticky: a change undone since is still a change
            changed = found.changed or guard.tampered
            raise GitError(list(args), 1, f"shared git state changed during this run: {', '.join(changed)}")
        proc = _run_git(cwd, args, False, timeout)
        if accept_base and proc.returncode == 0:
            guard.accept_base(_fetched(proc.stdout).get(f"refs/remotes/origin/{guard.base_branch}"))
        found = guard.check(f"after git {command}")
        if found.changed:
            raise GitError(list(args), 1, f"shared git state changed during this run: {', '.join(found.changed)}")
    if check and proc.returncode != 0:
        raise GitError(list(args), proc.returncode, proc.stdout + proc.stderr)
    return proc


def _fetched(porcelain: str) -> dict[str, str]:
    """Local ref -> new commit, from `git fetch --porcelain` lines (`<flag> <old> <new> <ref>`; rejected ones `!`)."""
    moved = {}
    for line in porcelain.splitlines():
        parts = line[2:].split(" ")
        if len(line) > 2 and line[0] != "!" and len(parts) == 3:
            moved[parts[2]] = parts[1]
    return moved


def _run_git(cwd: Path, args: tuple[str, ...], check: bool, timeout: float | None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [git_binary(), *HOOKS_OFF, *args],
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


class ObjectMismatch(GitError):
    """An object's content no longer hashes to its id: the object store was changed in place."""


class VerifiedObjects:
    """Objects read through one `git cat-file --batch`, each hashed again against its id (E-1): a loose object
    rewritten in place (a commit, a tree on the path, the blob) keeps its id while git returns other content, which
    raises ObjectMismatch. Trees are parsed here, so the walk from a commit to a path uses verified objects only."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.algorithm = git(root, "rev-parse", "--show-object-format").stdout.strip() or "sha1"
        self.raw_size = hashlib.new(self.algorithm).digest_size
        args = ["cat-file", "--batch"]
        self.proc = subprocess.Popen(
            [git_binary(), *HOOKS_OFF, *args],
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=git_env(args),
        )

    def __enter__(self) -> VerifiedObjects:
        return self

    def __exit__(self, *_exc: object) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.proc.wait(timeout=60)

    def get(self, oid: str, kind: str) -> bytes:
        stdin, stdout = self.proc.stdin, self.proc.stdout
        assert stdin is not None and stdout is not None
        stdin.write(oid.encode() + b"\n")
        stdin.flush()
        header = stdout.readline().decode("utf-8", "replace").split()
        if len(header) != 3 or header[1] != kind:
            raise GitError(["cat-file", "--batch"], 1, f"{oid}: expected a {kind}, got {' '.join(header[1:])}")
        data = stdout.read(int(header[2]))
        stdout.read(1)
        actual = hashlib.new(self.algorithm, kind.encode() + b" %d\0" % len(data) + data).hexdigest()
        if actual != oid:
            raise ObjectMismatch(["cat-file", kind, oid], 1, f"object {oid} hashes to {actual}: the store was changed")
        return data

    def tree(self, oid: str) -> dict[str, tuple[str, str]]:
        """name -> (mode, id) of a verified tree."""
        data, entries, index = self.get(oid, "tree"), {}, 0
        while index < len(data):
            space = data.index(b" ", index)
            nul = data.index(b"\0", space)
            raw = data[nul + 1 : nul + 1 + self.raw_size]
            entries[data[space + 1 : nul].decode("utf-8", "surrogateescape")] = (data[index:space].decode(), raw.hex())
            index = nul + 1 + self.raw_size
        return entries

    def root_tree(self, commit: str) -> str:
        first = self.get(commit, "commit").split(b"\n", 1)[0].decode()
        if not first.startswith("tree "):
            raise GitError(["cat-file", "commit", commit], 1, f"{commit}: no tree line")
        return first.removeprefix("tree ")

    def entry(self, commit: str, path: str) -> tuple[str, str] | None:
        """(mode, id) of `path` at `commit`, walked through verified trees, or None when it is not there."""
        oid, mode = self.root_tree(commit), "40000"
        for part in path.split("/"):
            if mode != "40000":
                return None
            found = self.tree(oid).get(part)
            if found is None:
                return None
            mode, oid = found
        return mode, oid

    def files(self, commit: str) -> dict[str, str]:
        """Every file at `commit` (path -> "mode id"), every tree on the way verified."""
        out: dict[str, str] = {}
        pending = [("", self.root_tree(commit))]
        while pending:
            prefix, oid = pending.pop()
            for name, (mode, child) in self.tree(oid).items():
                if mode == "40000":
                    pending.append((f"{prefix}{name}/", child))
                else:
                    out[f"{prefix}{name}"] = f"{mode} {child}"
        return out


def read_blob(root: Path, commit: str, path: str) -> tuple[str, bytes] | None:
    """The blob id and bytes of `path` at `commit`, or None when there is none. The commit, every tree on the path and
    the blob are hashed again (`VerifiedObjects`); a changed object raises ObjectMismatch."""
    with VerifiedObjects(root) as objects:
        found = objects.entry(commit, path)
        if found is None or found[0] == "40000":
            return None
        return found[1], objects.get(found[1], "blob")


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
        args = ["fetch", "--porcelain", "--no-tags", "origin", _tracking_refspec(cfg.base_branch)]
        proc = _guarded_git(cfg.project_root, tuple(args), False, 600, accept_base=True)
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
    base_ref = fetch_base(cfg)
    local = _ref_exists(root, f"refs/heads/{ticket.branch}")
    remote_branch = f"refs/remotes/origin/{ticket.branch}"
    if not local and _has_remote(root):
        git(root, "fetch", "--quiet", "--no-tags", "origin", _tracking_refspec(ticket.branch), check=False)
    with WORKTREE_LOCK, forge_worktree_admin(root):
        if _is_worktree(path):
            return path
        git(root, "worktree", "prune")
        if path.exists() and any(path.iterdir()):
            # Leftover directory that git no longer knows as a worktree: keep its contents, out of the way.
            path.rename(path.with_name(f"{path.name}.stale-{time.strftime('%Y%m%d%H%M%S')}"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if local:
            git(root, "worktree", "add", str(path), ticket.branch)
        else:
            start = remote_branch if _ref_exists(root, remote_branch) else base_ref
            git(root, "worktree", "add", "--no-track", "-b", ticket.branch, str(path), start)
    return path


@contextmanager
def forge_worktree_admin(root: Path) -> Iterator[None]:
    """Around forge's own `git worktree add/remove/prune`, under WORKTREE_LOCK: the admin directories those add or
    remove (`.git/worktrees/<name>`, with the `config.worktree` git copies under worktreeConfig) are forge's, not a
    change to shared git state (E-1). Admin directories that already existed stay checked against the baseline."""
    from agent_factory import gitguard

    guard = gitguard.lookup(root)
    before = gitguard.admin_names(guard.common) if guard is not None else set()
    try:
        yield
    finally:
        if guard is not None:
            guard.accept_admin(before)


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
    return remove_checkout(cfg.project_root, Path(ticket.worktree), attempts, delay)


def remove_checkout(
    root: Path, path: Path, attempts: int = 3, delay: float = 0.5, *, check_prune: bool = True
) -> list[str]:
    """Remove a linked worktree directory and prune it; returns the paths that could not be deleted."""
    if path.exists():
        with WORKTREE_LOCK, forge_worktree_admin(root):
            git(root, "worktree", "remove", "--force", str(path), check=False)
    for attempt in range(attempts):
        if not path.exists():
            break
        if attempt:
            time.sleep(delay)
        try:
            _rmtree(path)
        except OSError:
            pass
    with WORKTREE_LOCK, forge_worktree_admin(root):
        git(root, "worktree", "prune", check=check_prune)
    if not path.exists():
        return []
    return sorted(str(p) for p in path.rglob("*") if p.is_file()) or [str(path)]


# Throwaway review checkouts (E-2) live in `<state>/r/<ticket>-<hex>`: short, so deep trees stay under MAX_PATH.
REVIEW_DIR = "r"


def review_checkout_dir(state_dir: Path) -> Path:
    return Path(state_dir) / REVIEW_DIR


def add_review_checkout(worktree: Path, dest: Path) -> Path:
    """A throwaway detached checkout of the ticket worktree's HEAD for read-only roles (E-2): only committed files,
    none of the ignored or untracked ones a cycle left behind. Created with git hooks off, under WORKTREE_LOCK."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with WORKTREE_LOCK, forge_worktree_admin(Path(worktree)):
        git(Path(worktree), "worktree", "add", "--detach", str(dest), "HEAD")
    return dest


def drop_review_checkout(root: Path, dest: Path) -> list[str]:
    """Remove a review checkout (its git commands under WORKTREE_LOCK). Never raises for a failed prune, so it cannot
    replace the step's result; returns what could not be deleted (the caller reports it as `worktree.leftover`)."""
    return remove_checkout(root, dest, check_prune=False)


@contextmanager
def review_checkout(root: Path, worktree: Path, dest: Path) -> Iterator[Path]:
    add_review_checkout(worktree, dest)
    try:
        yield dest
    finally:
        drop_review_checkout(root, dest)


def stale_review_checkouts(state_dir: Path) -> list[Path]:
    folder = review_checkout_dir(state_dir)
    return sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []


def sweep_review_checkouts(root: Path, state_dir: Path) -> dict[str, list[str]]:
    """At run start no review step is running (one runner per project): remove every review checkout a crashed run
    left behind. Returns the removed paths and, per path, what could not be deleted."""
    result: dict[str, list[str]] = {}
    for path in stale_review_checkouts(state_dir):
        result[str(path)] = drop_review_checkout(root, path)
    return result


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
    head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    with VerifiedObjects(worktree) as objects:  # E-1: not through trees git reads unverified
        hits += [name for name in ALWAYS_PROTECTED if objects.entry(merge_base, name) != objects.entry(head, name)]
    return sorted(set(hits))


def protected_drift(cfg: Config, ticket: Ticket, base: str) -> list[str]:
    """Protected paths whose entry at the ticket's HEAD differs from the base commit `base`, compared tree to tree
    without history (E-1): a merge-base can be faked (a forged commit-graph, grafts), two trees cannot. Only right
    after a sync with the base, when HEAD holds every base change: `ALWAYS_PROTECTED` paths must match exactly
    (absent on both counts as a match), configured protected paths that exist on the base must be unchanged."""
    worktree = ensure_worktree(cfg, ticket)
    head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    with VerifiedObjects(worktree) as objects:  # every tree of both listings hashed again
        on_base, on_head = objects.files(base), objects.files(head)
    names = set(ALWAYS_PROTECTED) | {name for name in on_base if path_matches(name, cfg.protected)}
    return sorted(name for name in names if on_base.get(name) != on_head.get(name))

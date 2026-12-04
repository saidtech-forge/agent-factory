# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""E-1: the shared git state forge trusts, recorded once and checked, never restored.

Agents and verify commands run as the owner's account, so they can change the repository every worktree shares: its
config (remotes, `url.*.insteadOf`, `core.sshCommand`, includes), per-worktree config, `info/attributes`,
`info/grafts`, `objects/info/alternates`, hooks, `refs/replace/*`, the remote-tracking base ref, refs named like the
base, and the owner's global git config. Forge records those once (`record`, at `forge run` start, before any agent)
and compares after every agent attempt, after every verify run and before every network git command. A difference
fails closed: the attempt or verify run is a `violation` (only when it alone could have made the change), a
`git.tampered` event names what changed (names only, never values), the run starts no new attempt, and
`.forge/state/git-tampered.json` keeps `forge run` from starting again until the owner has looked (`forge doctor`
shows it). Nothing is put back: a restore can race other attempts, be made to fail half-way, or undo an innocent change.

Forge's own fetch of the base moves `refs/remotes/origin/<base>`; that move is accepted into the baseline under the
guard's lock (`accept_base`). Worktree links (`<worktree>/.git`) are checked against git's own records each time,
since forge adds worktrees while it runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASELINE_FILE = "git-baseline.json"
TAMPERED_FILE = "git-tampered.json"
COMMON_FILES = ("config", "config.worktree", "info/attributes", "info/grafts", "objects/info/alternates")
ABSENT = "absent"


def _digest(data: bytes | None) -> str:
    return ABSENT if data is None else hashlib.sha256(data).hexdigest()


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def common_dir(cwd: Path) -> Path | None:
    from agent_factory.gitops import git

    found = git(Path(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    return Path(found.stdout.strip()).resolve() if found.returncode == 0 and found.stdout.strip() else None


def _global_configs() -> list[Path]:
    explicit = os.environ.get("GIT_CONFIG_GLOBAL")
    if explicit:
        return [Path(explicit)]
    home = Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or Path.home())
    xdg = Path(os.environ["XDG_CONFIG_HOME"]) if os.environ.get("XDG_CONFIG_HOME") else home / ".config"
    return [home / ".gitconfig", xdg / "git" / "config"]


def _guarded_ref(name: str, base: str) -> bool:
    if name.startswith("refs/replace/") or name == f"refs/remotes/origin/{base}":
        return True
    for space in ("refs/heads/", "refs/tags/"):
        if name.startswith(space):
            short = name[len(space) :]
            return short == base or short.startswith(("origin/", "refs/", "remotes/", "heads/", "tags/"))
    return False


def snapshot(root: Path, base_branch: str) -> dict[str, str]:
    """Name -> digest of everything guarded (values are hashed, never kept)."""
    from agent_factory.gitops import git

    common = common_dir(root)
    if common is None:
        return {}
    items = {f"file:{rel}": _digest(_read(common / rel)) for rel in COMMON_FILES}
    for path in sorted((common / "worktrees").glob("*/config.worktree")):
        items[f"file:worktrees/{path.parent.name}/config.worktree"] = _digest(_read(path))
    hooks = common / "hooks"
    for path in sorted(hooks.iterdir() if hooks.is_dir() else []):
        items[f"hook:{path.name}"] = _digest(_read(path)) if path.is_file() else "dir"
    for path in _global_configs():
        items[f"global:{path}"] = _digest(_read(path))
    listed = git(root, "config", "--local", "--includes", "--list", "-z", check=False).stdout
    values: dict[str, list[str]] = {}
    for entry in filter(None, listed.split("\0")):
        key, _, value = entry.partition("\n")
        values.setdefault(key.lower(), []).append(value)
    items |= {f"config:{key}": _digest("\0".join(v).encode()) for key, v in values.items()}
    refs = git(root, "for-each-ref", "--format=%(refname) %(objectname)", check=False).stdout
    for line in refs.splitlines():
        name, _, sha = line.partition(" ")
        if _guarded_ref(name, base_branch):
            items[f"ref:{name}"] = sha
    return items


def broken_links(root: Path) -> list[str]:
    """Linked worktrees whose `.git` file no longer points at git's own record of them (an agent could point it at
    a repository of its own, with its own config and history)."""
    common = common_dir(root)
    broken = []
    for record in sorted((common / "worktrees").glob("*/gitdir") if common else []):
        dotgit = Path((_read(record) or b"").decode("utf-8", "replace").strip())
        if not dotgit.parent.exists():
            continue
        text = (_read(dotgit) or b"").decode("utf-8", "replace").strip()
        target = text.removeprefix("gitdir:").strip() if text.startswith("gitdir:") else ""
        if not target or Path(target).resolve() != record.parent.resolve():
            broken.append(f"worktree-link:{record.parent.name}")
    return broken


def diff(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(name for name in set(before) | set(after) if before.get(name, ABSENT) != after.get(name, ABSENT))


@dataclass(frozen=True)
class Finding:
    """What one check found. `blamed`: the checked attempt alone was running since the last clean check."""

    changed: list[str]
    blamed: bool = False
    suspects: list[str] = field(default_factory=list)
    new: bool = False


class Guard:
    def __init__(self, root: Path, base_branch: str, state_dir: Path) -> None:
        self.root, self.base_branch, self.state_dir = Path(root), base_branch, Path(state_dir)
        self.lock = threading.RLock()
        self.baseline = snapshot(self.root, base_branch)
        self.active: set[str] = set()
        self.suspects: set[str] = set()
        self.tampered: list[str] = []
        self._persist(BASELINE_FILE, {"recorded_at": time.time(), "items": self.baseline})

    def _persist(self, name: str, data: dict[str, Any]) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            (self.state_dir / name).write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        except OSError:
            pass

    def changes(self) -> list[str]:
        from agent_factory.gitops import WORKTREE_LOCK

        # forge's own review checkouts (E-2) are added and removed under WORKTREE_LOCK: a half-made one has git's
        # record before its `.git` file and must not read as a broken link
        with WORKTREE_LOCK:
            return [*diff(self.baseline, snapshot(self.root, self.base_branch)), *broken_links(self.root)]

    def begin(self, who: str) -> None:
        with self.lock:
            self.active.add(who)
            self.suspects.add(who)

    def end(self, who: str) -> Finding:
        with self.lock:
            self.active.discard(who)
            return self._check(who)

    def check(self, where: str) -> Finding:
        with self.lock:
            return self._check(where)

    def _check(self, who: str) -> Finding:
        changed = self.changes()
        if not changed:
            self.suspects = set(self.active)
            return Finding([])
        fresh = sorted(set(changed) - set(self.tampered))
        suspects = sorted(self.suspects | {who})
        blamed = bool(fresh) and suspects == [who] and not self.tampered
        if fresh:
            self.tampered = sorted(set(self.tampered) | set(changed))
            self._persist(
                TAMPERED_FILE, {"changed": self.tampered, "suspects": suspects, "found_by": who, "at": time.time()}
            )
        return Finding(changed, blamed, suspects, bool(fresh))

    def accept_base(self) -> None:
        """After forge's own fetch: the remote-tracking base ref is where forge put it."""
        from agent_factory.gitops import git

        name = f"refs/remotes/origin/{self.base_branch}"
        sha = git(self.root, "rev-parse", "--verify", "--quiet", name, check=False).stdout.strip()
        with self.lock:
            if sha:
                self.baseline[f"ref:{name}"] = sha
            else:
                self.baseline.pop(f"ref:{name}", None)


_GUARDS: dict[Path, Guard] = {}
_REGISTRY = threading.Lock()


def state_dir_of(root: Path) -> Path:
    return Path(root) / ".forge" / "state"


def record(cfg: Any) -> Guard:
    """A fresh baseline for this project (at `forge run` start, before any agent)."""
    root = Path(cfg.project_root)
    common = common_dir(root) or root.resolve()
    guard = Guard(root, cfg.base_branch, state_dir_of(root))
    with _REGISTRY:
        _GUARDS[common] = guard
    return guard


def for_project(cfg: Any) -> Guard:
    """The project's guard, recording its baseline on first use in this process."""
    root = Path(cfg.project_root)
    common = common_dir(root) or root.resolve()
    with _REGISTRY:
        guard = _GUARDS.get(common)
    return guard if guard is not None else record(cfg)


def lookup(cwd: Path) -> Guard | None:
    """The guard of the repository `cwd` belongs to, if this process recorded one."""
    common = common_dir(cwd)
    with _REGISTRY:
        return _GUARDS.get(common) if common is not None else None


def tampered_record(root: Path) -> dict[str, Any] | None:
    """What an earlier check found (`forge doctor`, `forge run` start), or None."""
    data = _read(state_dir_of(root) / TAMPERED_FILE)
    try:
        return json.loads(data) if data else None
    except ValueError:
        return {"changed": ["(unreadable record)"]}


def recorded_baseline(root: Path) -> dict[str, str]:
    data = _read(state_dir_of(root) / BASELINE_FILE)
    try:
        return dict(json.loads(data)["items"]) if data else {}
    except (ValueError, KeyError, TypeError):
        return {}

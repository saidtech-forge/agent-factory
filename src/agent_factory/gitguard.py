# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""E-1: the shared git state forge trusts, recorded once and checked, never restored.

Agents and verify commands run as the owner's account, so they can change the repository every worktree shares and
the owner's git config. Forge records, once (`record`, at `forge run` start, before any agent):

- the effective values of the repository config (includes followed; remotes, `url.*.insteadOf`, `core.sshCommand`)
  and of the global and system config, and the files those come from;
- `config.worktree`, `info/attributes`, `info/exclude`, `info/grafts`, `objects/info/alternates`, `shallow`, hooks;
- each linked worktree's admin files (`gitdir`, `commondir`, `config.worktree`);
- the global ignore and attributes files (default and `core.excludesFile`/`core.attributesFile`);
- `refs/replace/*`, the remote-tracking base ref, and refs named like the base or like a qualified ref (the local
  base branch only when forge compares against it, i.e. there is no remote-tracking base).

It compares after every agent attempt, after every verify run, and before and after every network git command. A
difference fails closed: a `git.tampered` event names what changed (names only, never values), the run starts no new
attempt, and `.forge/state/git-tampered.json` keeps `forge run` from starting again until the owner has looked
(`forge doctor` shows it). The attempt or verify run is also a `violation` when it alone could have made the change
and the change is one that can run code or redirect forge (`dangerous`); otherwise nobody is blamed (`git-hold`).
Nothing is put back: a restore can race other attempts, be made to fail half-way, or undo an innocent change.

Forge's own changes are accepted: the base ref `fetch_base` moved, to the commit that fetch reported
(`accept_base`), and the admin directories forge's own `git worktree add/remove/prune` created or removed
(`accept_admin`). Worktree links (`<worktree>/.git`, `commondir`) are checked against git's own records each time.
Local config keys that cannot run anything or redirect forge (`branch.*.merge`, `gc.*`, ...) are not recorded.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASELINE_FILE = "git-baseline.json"
TAMPERED_FILE = "git-tampered.json"
COMMON_FILES = (
    "config.worktree",
    "info/attributes",
    "info/exclude",
    "info/grafts",
    "objects/info/alternates",
    "shallow",
)
ADMIN_FILES = ("gitdir", "commondir", "config.worktree")
ABSENT = "absent"
# Local config keys that run nothing and cannot redirect forge: editors and tools write them while forge runs.
_HARMLESS_KEYS = re.compile(
    r"(branch\..+\.(vscode-merge-base|remote|merge|description|rebase)|gc\..+|maintenance\..+)\Z"
)
# Config keys that can start a program, load other config or redirect what forge reads or where it pushes.
_DANGEROUS_KEYS = (
    "core.", "include", "url.", "credential", "filter.", "diff.", "merge.", "gpg.", "protocol.", "http.", "remote.",
    "alias.", "safe.", "extensions.", "uploadpack.", "receive.", "transfer.", "fetch.", "submodule.", "sequence.",
    "pager.", "difftool.", "mergetool.", "ssh.", "push.", "lfs.", "commit.gpgsign", "tag.gpgsign", "user.signingkey",
)  # fmt: skip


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


def _home() -> Path:
    """Home as git finds it: $HOME; on Windows, then %HOMEDRIVE%%HOMEPATH% if it exists, then %USERPROFILE%."""
    home = os.environ.get("HOME")
    if not home and os.name == "nt":
        drive_path = os.environ.get("HOMEDRIVE", "") + os.environ.get("HOMEPATH", "")
        home = drive_path if drive_path and Path(drive_path).is_dir() else os.environ.get("USERPROFILE")
    return Path(home) if home else Path.home()


def _xdg_git() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else _home() / ".config") / "git"


def _global_configs() -> list[Path]:
    explicit = os.environ.get("GIT_CONFIG_GLOBAL")
    return [Path(explicit)] if explicit else [_home() / ".gitconfig", _xdg_git() / "config"]


def dangerous(name: str) -> bool:
    """Whether a changed item can run code or redirect forge (a lone attempt that changed it is a violation)."""
    kind, _, rest = name.partition(":")
    if kind in ("config", "gconfig", "sconfig"):
        return rest.startswith(_DANGEROUS_KEYS)
    if kind == "ref":
        return not rest.startswith("refs/heads/") or "/" in rest.removeprefix("refs/heads/")
    return kind not in ("global",)


def _guarded_ref(name: str, base: str, local_base: bool) -> bool:
    if name.startswith("refs/replace/") or name == f"refs/remotes/origin/{base}":
        return True
    for space in ("refs/heads/", "refs/tags/"):
        if name.startswith(space):
            short = name[len(space) :]
            if short == base:
                return local_base or space == "refs/tags/"
            return short.startswith(("origin/", "refs/", "remotes/", "heads/", "tags/"))
    return False


_SCOPES = {"local": "config", "worktree": "config", "global": "gconfig", "system": "sconfig"}


def _config(root: Path, items: dict[str, str]) -> dict[str, str]:
    """Effective config values by scope, includes followed (`config:`, `gconfig:`, `sconfig:<key>`), and the global
    and system files they come from, in one git call. Returns the last value of each key (for paths it names)."""
    from agent_factory.gitops import git

    listed = git(root, "config", "--list", "--show-scope", "--show-origin", "--includes", "-z", check=False).stdout
    parts = listed.split("\0")
    values: dict[str, list[str]] = {}
    last: dict[str, str] = {}
    for scope, origin, entry in zip(parts[0::3], parts[1::3], parts[2::3], strict=False):
        prefix = _SCOPES.get(scope)
        key, _, value = entry.partition("\n")
        key = key.lower()
        if prefix is None or (prefix == "config" and _HARMLESS_KEYS.match(key)):
            continue
        values.setdefault(f"{prefix}:{key}", []).append(value)
        last[key] = value
        if prefix != "config" and origin.startswith("file:"):
            items[f"global:{origin.removeprefix('file:')}"] = _digest(_read(Path(origin.removeprefix("file:"))))
    items |= {name: _digest("\0".join(v).encode()) for name, v in values.items()}
    return last


def admin_names(common: Path | None) -> set[str]:
    worktrees = (common / "worktrees") if common else None
    return {p.name for p in worktrees.iterdir() if p.is_dir()} if worktrees and worktrees.is_dir() else set()


def _admin_items(common: Path, names: set[str] | None = None) -> dict[str, str]:
    worktrees = common / "worktrees"
    found = {p.name for p in worktrees.iterdir() if p.is_dir()} if worktrees.is_dir() else set()
    return {
        f"file:worktrees/{name}/{rel}": _digest(_read(worktrees / name / rel))
        for name in sorted(found if names is None else names & found)
        for rel in ADMIN_FILES
    }


def snapshot(root: Path, base_branch: str) -> dict[str, str]:
    """Name -> digest of everything guarded (values are hashed, never kept)."""
    return _snapshot(root, base_branch, common_dir(root))


def _snapshot(root: Path, base_branch: str, common: Path | None) -> dict[str, str]:
    from agent_factory.gitops import git

    if common is None:
        return {}
    items = {f"file:{rel}": _digest(_read(common / rel)) for rel in COMMON_FILES}
    items |= _admin_items(common)
    hooks = common / "hooks"
    for path in sorted(hooks.iterdir() if hooks.is_dir() else []):
        items[f"hook:{path.name}"] = _digest(_read(path)) if path.is_file() else "dir"
    for path in _global_configs():
        items[f"global:{path}"] = _digest(_read(path))
    last = _config(root, items)
    ignore_files = {_xdg_git() / "ignore", _xdg_git() / "attributes"}
    named = (last.get("core.excludesfile"), last.get("core.attributesfile"))
    ignore_files |= {Path(os.path.expanduser(value)) for value in named if value}
    items |= {f"gfile:{path}": _digest(_read(path)) for path in sorted(ignore_files)}
    refs = git(root, "for-each-ref", "--format=%(refname) %(objectname)", check=False).stdout
    pairs = [line.partition(" ")[::2] for line in refs.splitlines()]
    local_base = f"refs/remotes/origin/{base_branch}" not in {name for name, _ in pairs}
    items |= {f"ref:{name}": sha for name, sha in pairs if _guarded_ref(name, base_branch, local_base)}
    return items


def broken_links(root: Path) -> list[str]:
    """Linked worktrees whose `.git` file no longer points at git's own record of them, or whose record no longer
    points at this repository (`commondir`): an agent could point either at a repository of its own, with its own
    config and history."""
    return _broken_links(common_dir(root))


def _broken_links(common: Path | None) -> list[str]:
    broken = []
    for record in sorted((common / "worktrees").glob("*/gitdir") if common else []):
        admin = record.parent
        shared = (_read(admin / "commondir") or b"").decode("utf-8", "replace").strip()
        if not shared or (admin / shared).resolve() != common:
            broken.append(f"worktree-commondir:{admin.name}")
        dotgit = Path((_read(record) or b"").decode("utf-8", "replace").strip())
        if not dotgit.parent.exists():
            continue
        text = (_read(dotgit) or b"").decode("utf-8", "replace").strip()
        target = text.removeprefix("gitdir:").strip() if text.startswith("gitdir:") else ""
        if not target or Path(target).resolve() != admin.resolve():
            broken.append(f"worktree-link:{admin.name}")
    return broken


def diff(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(name for name in set(before) | set(after) if before.get(name, ABSENT) != after.get(name, ABSENT))


@dataclass(frozen=True)
class Finding:
    """What one check found. `blamed`: the checked attempt alone was running since the last clean check, and a
    change it found can run code or redirect forge."""

    changed: list[str]
    blamed: bool = False
    suspects: list[str] = field(default_factory=list)
    new: bool = False


class Guard:
    def __init__(self, root: Path, base_branch: str, state_dir: Path) -> None:
        self.root, self.base_branch, self.state_dir = Path(root), base_branch, Path(state_dir)
        self.lock = threading.RLock()
        self.admin_lock = threading.Lock()  # a leaf lock: taken under WORKTREE_LOCK by forge's worktree admin
        self.common = common_dir(self.root)  # the registry key: `lookup` finds this guard only by it
        self.baseline = _snapshot(self.root, base_branch, self.common)
        self.admin: dict[str, str] = {}  # forge's own worktree admin files, accepted since the baseline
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
            common = common_dir(self.root)
            now = _snapshot(self.root, self.base_branch, common)
            with self.admin_lock:
                expected = {**self.baseline, **self.admin}
            return [*diff(expected, now), *_broken_links(common)]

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
        blamed = any(map(dangerous, fresh)) and suspects == [who] and not self.tampered
        if changed == [self.base_name] and not self.tampered:
            # the owner's own fetch or pull, or an editor's auto-fetch: fine when it is origin's real tip
            if self._is_origin_tip():
                self.suspects = set(self.active)
                return Finding([])
            blamed = False
        if fresh:
            self.tampered = sorted(set(self.tampered) | set(changed))
            self._persist(
                TAMPERED_FILE, {"changed": self.tampered, "suspects": suspects, "found_by": who, "at": time.time()}
            )
        return Finding(changed, blamed, suspects, bool(fresh))

    @property
    def base_name(self) -> str:
        return f"ref:refs/remotes/origin/{self.base_branch}"

    def base_commit(self) -> str | None:
        """The base commit as recorded and accepted (`refs/remotes/origin/<base>`, else the local base branch):
        what attempts read the env list from, never the ref an agent could have moved since."""
        with self.lock:
            return self.baseline.get(self.base_name) or self.baseline.get(f"ref:refs/heads/{self.base_branch}")

    def _is_origin_tip(self) -> bool:
        """Under the lock: the remote-tracking base ref names origin's current tip (`git ls-remote`); then it is
        accepted."""
        from agent_factory.gitops import _run_git

        name = self.base_name.removeprefix("ref:")
        local = _run_git(self.root, ("rev-parse", "--verify", "--quiet", name), False, 60).stdout.strip()
        remote = _run_git(self.root, ("ls-remote", "origin", f"refs/heads/{self.base_branch}"), False, 120)
        tip = remote.stdout.split()[0] if remote.returncode == 0 and remote.stdout.split() else ""
        if not local or local != tip:
            return False
        self.baseline[self.base_name] = local
        self._save()
        return True

    def _save(self) -> None:
        """The record `forge doctor` compares against, with forge's own accepted moves (never values)."""
        with self.admin_lock:
            items = {**self.baseline, **self.admin}
        self._persist(BASELINE_FILE, {"recorded_at": time.time(), "items": items})

    def accept_base(self, sha: str | None) -> None:
        """After `fetch_base`, under the lock: the remote-tracking base ref is the commit that fetch reported. With
        nothing reported (already up to date) nothing is accepted, so any other move still shows as a change."""
        if sha:
            with self.lock:
                self.baseline[self.base_name] = sha
                self._save()

    def accept_admin(self, before: set[str]) -> None:
        """After forge's own worktree admin, under WORKTREE_LOCK: the admin directories it added or removed."""
        after = admin_names(self.common)
        touched = before ^ after
        if not touched or self.common is None:
            return
        items = _admin_items(self.common, touched)
        gone = {f"file:worktrees/{name}/{rel}": ABSENT for name in before - after for rel in ADMIN_FILES}
        with self.admin_lock:
            self.admin |= gone | items
        self._save()


_GUARDS: dict[Path, Guard] = {}
_REGISTRY = threading.Lock()
_FIRST_USE = threading.Lock()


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
    with _FIRST_USE:  # parallel seats asking at once share one baseline (and one record of forge's own admin)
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

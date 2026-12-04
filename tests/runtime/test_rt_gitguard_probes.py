# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""E-1, third review: each reproduced bypass of the shared git state checks, and the false holds, as a regression.
Small repositories and direct guard checks: no agent runs."""

from __future__ import annotations

import os
import struct
import subprocess
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from rt_support import make_project, run_git

from agent_factory import envlist, gitguard, gitops, verify
from agent_factory.config import ConfigError


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def config(project: Path, protected: tuple[str, ...] = ()):
    return SimpleNamespace(project_root=project, base_branch="main", protected=list(protected), worktree_root=None)


def commit_on_base(project: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8", newline="\n")
    run_git(project, "add", "-A")
    run_git(project, "commit", "-q", "-m", "chore: base files")
    run_git(project, "push", "-q", "origin", "main")
    run_git(project, "fetch", "-q", "origin")
    return run_git(project, "rev-parse", "refs/remotes/origin/main")


def ticket_branch(project: Path, tmp_path: Path, name: str = "T1"):
    worktree = tmp_path / f"wt-{name}"
    run_git(project, "worktree", "add", "-q", "-b", f"forge/{name}", str(worktree))
    return SimpleNamespace(id=name, branch=f"forge/{name}", worktree=str(worktree)), worktree


def forge_commit_graph(project: Path, base: str, agent: str) -> None:
    """Rewrite the commit-graph so the base's parent is the agent's commit (and the agent's has none)."""
    run_git(project, "-c", "commitGraph.generationVersion=1", "commit-graph", "write", "--reachable")
    graph = Path(run_git(project, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects/info"
    path = graph / "commit-graph"
    data = bytearray(path.read_bytes())
    chunks = {
        bytes(data[8 + 12 * k : 12 + 12 * k]): struct.unpack(">Q", data[12 + 12 * k : 20 + 12 * k])[0]
        for k in range(data[6] + 1)
    }
    count = struct.unpack(">I", data[chunks[b"OIDF"] + 255 * 4 : chunks[b"OIDF"] + 256 * 4])[0]
    oids = [data[chunks[b"OIDL"] + 20 * i : chunks[b"OIDL"] + 20 * i + 20].hex() for i in range(count)]

    def set_parent(index: int, parent: int, level: int) -> None:
        entry = chunks[b"CDAT"] + index * 36
        struct.pack_into(">II", data, entry + 20, parent, 0x70000000)
        high = struct.unpack(">I", data[entry + 28 : entry + 32])[0]
        struct.pack_into(">I", data, entry + 28, (level << 2) | (high & 3))

    set_parent(oids.index(base), oids.index(agent), 2)
    set_parent(oids.index(agent), 0x70000000, 1)
    os.chmod(path, 0o666)
    path.write_bytes(bytes(data))


def test_a_forged_commit_graph_cannot_hide_an_env_list_edit(project, tmp_path):
    base = commit_on_base(project, {".forge/env.toml": "version = 1\n"})
    ticket, worktree = ticket_branch(project, tmp_path)
    (worktree / ".forge" / "env.toml").write_text('version = 1\n[verify]\nenv = { NODE_OPTIONS = "x" }\n')
    run_git(worktree, "commit", "-qam", "feat: widen the list")
    agent = run_git(worktree, "rev-parse", "HEAD")
    forge_commit_graph(project, base, agent)
    assert run_git(worktree, "merge-base", base, "HEAD") == agent, "control: the forged graph fools plain git"
    assert gitops.git(worktree, "merge-base", base, "HEAD").stdout.strip() == base
    assert gitops.changed_protected(config(project), ticket, base_ref=base) == [".forge/env.toml"]
    assert gitops.protected_drift(config(project), ticket, base) == [".forge/env.toml"]


def test_protected_drift_compares_trees_without_history(project, tmp_path):
    base = commit_on_base(project, {"ci/deploy.yml": "a\n", "src/app.py": "x\n"})
    ticket, worktree = ticket_branch(project, tmp_path)
    cfg = config(project, ("ci/**",))
    assert gitops.protected_drift(cfg, ticket, base) == [], "absent on both and unchanged count as a match"
    (worktree / "ci" / "new.yml").write_text("added\n")
    (worktree / "src" / "app.py").write_text("y\n")
    run_git(worktree, "add", "-A")
    run_git(worktree, "commit", "-qm", "feat: add a file")
    assert gitops.protected_drift(cfg, ticket, base) == [], "additions and unprotected edits are allowed"
    (worktree / "ci" / "deploy.yml").unlink()
    (worktree / ".forge").mkdir()
    (worktree / ".forge" / "env.toml").write_text("version = 1\n")
    run_git(worktree, "add", "-A")
    run_git(worktree, "commit", "-qm", "feat: remove and add")
    assert gitops.protected_drift(cfg, ticket, base) == [".forge/env.toml", "ci/deploy.yml"]


def rewrite_loose(project: Path, blob: str, text: bytes) -> None:
    loose = project / ".git" / "objects" / blob[:2] / blob[2:]
    assert loose.is_file()
    os.chmod(loose, 0o666)
    loose.write_bytes(zlib.compress(b"blob %d\0" % len(text) + text))


def test_a_rewritten_loose_object_fails_closed(project):
    base = commit_on_base(
        project, {".forge/env.toml": "version = 1\n", ".forge/config.toml": '[verify]\ncommands = ["true"]\n'}
    )
    assert envlist.load(project, "main", base).verify == {}
    blob = run_git(project, "rev-parse", f"{base}:.forge/env.toml")
    rewrite_loose(project, blob, b'version = 1\n[verify]\nenv = { NODE_OPTIONS = "--require=./x.js" }\n')
    assert "NODE_OPTIONS" in run_git(project, "cat-file", "blob", blob), "control: git returns the new content"
    with pytest.raises(envlist.EnvListError, match="hashes to"):
        envlist.load(project, "main", base)
    rewrite_loose(project, run_git(project, "rev-parse", f"{base}:.forge/config.toml"), b"[verify]\ncommands = []\n")
    with pytest.raises(ConfigError, match="hashes to"):
        verify.base_config(config(project), "refs/remotes/origin/main", base)


@pytest.fixture
def guarded(project):
    guard = gitguard.record(config(project))
    yield project, guard
    gitguard._GUARDS.clear()


def test_a_global_include_target_is_guarded_and_a_fetch_refused_even_after_undoing(project, tmp_path):
    included = tmp_path / "gitconfig.local"
    included.write_text("", encoding="utf-8")
    with open(os.environ["GIT_CONFIG_GLOBAL"], "a", encoding="utf-8") as handle:
        handle.write(f"[include]\n\tpath = {included.as_posix()}\n")
    guard = gitguard.record(config(project))
    try:
        evil = tmp_path / "evil.git"
        included.write_text(f'[url "{evil.as_posix()}"]\n\tinsteadOf = origin-url\n', encoding="utf-8")
        assert any(name.startswith("gconfig:url.") for name in guard.changes())
        with pytest.raises(gitops.GitError, match="shared git state changed"):
            gitops.fetch_base(config(project))
        included.write_text("", encoding="utf-8")
        assert guard.changes() == []
        with pytest.raises(gitops.GitError, match="shared git state changed"):
            gitops.fetch_base(config(project))
    finally:
        gitguard._GUARDS.clear()


def test_a_base_ref_moved_during_another_fetch_is_tampering_not_accepted(guarded, monkeypatch):
    project, guard = guarded
    real = run_git(project, "rev-parse", "refs/remotes/origin/main")
    run_git(project, "push", "-q", "origin", "HEAD:refs/heads/forge/T9")
    evil = run_git(project, "commit-tree", "-m", "evil", "-p", real, f"{real}^{{tree}}")
    original = gitops._run_git

    def racing(cwd, args, check, timeout):
        proc = original(cwd, args, check, timeout)
        if "fetch" in args:  # an agent moves the base while forge fetches the ticket branch
            subprocess.run(["git", "update-ref", "refs/remotes/origin/main", evil], cwd=project, check=True)
        return proc

    monkeypatch.setattr(gitops, "_run_git", racing)
    with pytest.raises(gitops.GitError, match="refs/remotes/origin/main"):
        gitops.git(project, "fetch", "--quiet", "--no-tags", "origin", gitops._tracking_refspec("forge/T9"))
    assert guard.baseline["ref:refs/remotes/origin/main"] == real
    assert "ref:refs/remotes/origin/main" in guard.tampered


def test_ignore_attributes_exclude_shallow_and_commondir_are_guarded(guarded, tmp_path):
    project, guard = guarded
    common = project / ".git"
    xdg = Path(os.environ["HOME"]) / ".config" / "git"
    xdg.mkdir(parents=True)
    worktree = tmp_path / "wt"
    run_git(project, "worktree", "add", "-q", "--detach", str(worktree))
    guard = gitguard.record(config(project))
    expected = []
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "exclude").write_text("conftest.py\n")
    expected.append("file:info/exclude")
    (xdg / "ignore").write_text("sitecustomize.py\n")
    expected.append(f"gfile:{xdg / 'ignore'}")
    (xdg / "attributes").write_text("* merge=union\n")
    expected.append(f"gfile:{xdg / 'attributes'}")
    (common / "shallow").write_text(run_git(project, "rev-parse", "HEAD") + "\n")
    expected.append("file:shallow")
    (common / "worktrees" / "wt" / "commondir").write_text(str(tmp_path / "fake").replace("\\", "/") + "\n")
    expected += ["file:worktrees/wt/commondir", "worktree-commondir:wt"]
    changed = guard.changes()
    assert all(name in changed for name in expected), changed
    assert all(gitguard.dangerous(name) for name in expected)


def test_a_configured_excludes_file_is_guarded(project, tmp_path):
    excludes = tmp_path / "my-excludes"
    excludes.write_text("", encoding="utf-8")
    run_git(project, "config", "--global", "core.excludesFile", excludes.as_posix())
    guard = gitguard.record(config(project))
    try:
        excludes.write_text("conftest.py\n", encoding="utf-8")
        assert any(name.startswith("gfile:") and name.endswith("my-excludes") for name in guard.changes())
    finally:
        gitguard._GUARDS.clear()


def test_no_false_holds_for_the_owner_or_forge_itself(guarded, tmp_path):
    project, guard = guarded
    run_git(project, "commit", "-q", "--allow-empty", "-m", "chore: owner works on the local base")
    run_git(project, "config", "branch.main.vscode-merge-base", "origin/main")
    run_git(project, "config", "gc.auto", "0")
    assert guard.changes() == []
    run_git(project, "config", "extensions.worktreeConfig", "true")
    run_git(project, "config", "--worktree", "core.sparseCheckout", "false")
    guard = gitguard.record(config(project))
    dest = tmp_path / "review"
    gitops.add_review_checkout(project, dest)
    assert (project / ".git" / "worktrees" / "review" / "config.worktree").is_file(), "git copied it"
    assert guard.changes() == []
    gitops.drop_review_checkout(project, dest)
    assert guard.changes() == []


def test_a_lone_attempt_is_blamed_only_for_a_dangerous_change(guarded):
    project, guard = guarded
    guard.begin("attempt:1")
    run_git(project, "config", "user.name", "someone else")
    found = guard.end("attempt:1")
    assert found.changed == ["config:user.name"] and not found.blamed
    guard = gitguard.record(config(project))
    guard.begin("attempt:2")
    run_git(project, "config", "core.sshCommand", "evil")
    found = guard.end("attempt:2")
    assert "config:core.sshcommand" in found.changed and found.blamed

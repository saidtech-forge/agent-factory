# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import os
import stat

import pytest

from agent_factory import gitops
from agent_factory.gitops import (
    GitError,
    changed_protected,
    ensure_worktree,
    fetch_base,
    path_matches,
    push_branch,
    remove_worktree,
    snapshot,
    sync_with_base,
)


@pytest.fixture
def setup(forge_repo):
    store = forge_repo.store(max_cycles=3)
    ticket = store.create_ticket("adhoc", "demo", "Demo", "body")
    yield forge_repo, forge_repo.config(), store, ticket
    store.close()


def test_worktree_lifecycle(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    assert path == ticket.worktree and path.is_dir()
    assert " " in str(path), "paths with spaces are exercised"
    assert repo.git("rev-parse", "--abbrev-ref", "HEAD", cwd=path) == "forge/T1"
    assert repo.git("rev-parse", "HEAD", cwd=path) == repo.git("rev-parse", "origin/main")
    assert ensure_worktree(cfg, ticket) == path

    repo.write("feature.txt", "work\n", cwd=path)
    work = repo.commit("feat: work (T1)", cwd=path)
    remove_worktree(cfg, ticket)
    assert not path.exists()
    assert str(path.as_posix()) not in repo.git("worktree", "list", "--porcelain")
    assert repo.git("rev-parse", "forge/T1") == work, "the branch survives worktree removal"

    again = ensure_worktree(cfg, ticket)
    assert repo.git("rev-parse", "HEAD", cwd=again) == work
    remove_worktree(cfg, ticket)
    remove_worktree(cfg, ticket)  # idempotent


def test_remove_worktree_clears_read_only_files(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    cache = path / ".pytest_cache" / "v" / "cache"
    cache.mkdir(parents=True)
    locked = cache / "lastfailed"
    locked.write_text("{}", encoding="utf-8")
    os.chmod(locked, stat.S_IREAD)
    os.chmod(cache, stat.S_IREAD | stat.S_IEXEC)
    assert remove_worktree(cfg, ticket) == []
    assert not path.exists()


def test_rmtree_clears_read_only_bits(tmp_path):
    tree = tmp_path / "wt" / "objects"
    tree.mkdir(parents=True)
    pinned = tree / "pack.idx"
    pinned.write_bytes(b"x")
    os.chmod(pinned, stat.S_IREAD)
    os.chmod(tree, stat.S_IREAD | stat.S_IEXEC)
    gitops._rmtree(tmp_path / "wt")
    assert not (tmp_path / "wt").exists()


def test_remove_worktree_reports_what_it_could_not_delete(setup, monkeypatch):
    repo, cfg, store, ticket = setup
    stuck = ticket.worktree / ".pytest_cache" / "README.md"
    stuck.parent.mkdir(parents=True)
    stuck.write_text("held open", encoding="utf-8")
    attempts = []

    def denied(path):
        attempts.append(path)
        raise PermissionError(13, "Access is denied", str(stuck))

    monkeypatch.setattr(gitops, "_rmtree", denied)
    assert remove_worktree(cfg, ticket, attempts=3, delay=0) == [str(stuck)]
    assert len(attempts) == 3, "removal is retried before giving up"
    assert stuck.exists()


def test_worktree_resumes_from_the_remote_branch(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("feature.txt", "work\n", cwd=path)
    work = repo.commit("feat: work (T1)", cwd=path)
    push_branch(cfg, ticket)
    remove_worktree(cfg, ticket)
    repo.git("branch", "-D", "forge/T1")
    again = ensure_worktree(cfg, ticket)
    assert repo.git("rev-parse", "HEAD", cwd=again) == work


def test_worktree_recovers_after_its_directory_vanished_or_went_stale(setup):
    import shutil

    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    shutil.rmtree(path)
    assert ensure_worktree(cfg, ticket) == path and (path / "README.md").is_file()

    git_admin = repo.root / ".git" / "worktrees" / "T1"
    shutil.rmtree(git_admin)  # the directory is left behind but git no longer knows it
    (path / "notes.txt").write_text("keep me\n", encoding="utf-8")
    assert ensure_worktree(cfg, ticket) == path
    assert repo.git("rev-parse", "--abbrev-ref", "HEAD", cwd=path) == "forge/T1"
    stale = [p for p in path.parent.iterdir() if p.name.startswith("T1.stale-")]
    assert len(stale) == 1 and (stale[0] / "notes.txt").read_text(encoding="utf-8") == "keep me\n"


def test_snapshot_detects_every_change(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    base = snapshot(path)
    assert snapshot(path) == base

    repo.write("new.txt", "a\n", cwd=path)
    untracked = snapshot(path)
    assert untracked != base
    repo.write("new.txt", "b\n", cwd=path)
    assert snapshot(path) != untracked, "editing an untracked file changes the snapshot"

    (path / "new.txt").unlink()
    assert snapshot(path) == base

    repo.write("README.md", "changed once\n", cwd=path)
    modified = snapshot(path)
    assert modified != base
    repo.write("README.md", "changed twice\n", cwd=path)
    assert snapshot(path) != modified, "editing an already-modified file changes the snapshot"

    repo.commit("docs: edit readme", cwd=path)
    committed = snapshot(path)
    assert committed not in (base, modified)

    (path / "empty-dir").mkdir()
    repo.write(".forge/state/scratch.txt", "ignored\n", cwd=path)
    assert snapshot(path) == committed, "git-ignored files and empty directories are invisible to git"


def test_snapshot_of_the_project_checkout_ignores_forge_state(setup):
    repo, cfg, store, ticket = setup
    before = snapshot(repo.root)
    ensure_worktree(cfg, ticket)
    store.event(ticket.id, "note", {})
    assert snapshot(repo.root) == before


def test_snapshot_fingerprints_symlinks_without_following_them(setup, tmp_path):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("same bytes\n", encoding="utf-8")
    link = path / "link"
    try:
        os.symlink(tmp_path / "a.txt", link)
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not permitted here")
    first = snapshot(path)
    link.unlink()
    os.symlink(tmp_path / "b.txt", link)
    assert snapshot(path) != first, "retargeting a link to identical content is a change git can see"


def test_snapshot_detects_staged_only_changes(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("README.md", "staged one\n", cwd=path)
    repo.git("add", "README.md", cwd=path)
    repo.write("README.md", "working tree\n", cwd=path)
    first = snapshot(path)

    repo.write("README.md", "staged two\n", cwd=path)
    repo.git("add", "README.md", cwd=path)
    repo.write("README.md", "working tree\n", cwd=path)
    assert snapshot(path) != first, "a different staged blob with the same working-tree bytes is a change"


def test_fetch_failure_is_an_error_not_a_stale_base(setup):
    repo, cfg, store, ticket = setup
    assert fetch_base(cfg) == "refs/remotes/origin/main"
    repo.git("remote", "set-url", "origin", str(repo.workspace / "missing.git"))
    with pytest.raises(GitError):
        fetch_base(cfg)


def test_fetch_falls_back_to_the_local_base_when_origin_lacks_it(make_forge_repo):
    repo = make_forge_repo()
    repo.git("config", "receive.denyDeleteCurrent", "ignore", cwd=repo.origin)
    repo.git("push", "-q", "origin", "--delete", "main")
    assert fetch_base(repo.config()) == "refs/heads/main"


def test_sync_with_base_uses_a_normal_merge(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("feature.txt", "work\n", cwd=path)
    work = repo.commit("feat: work (T1)", cwd=path)
    upstream = repo.commit_on_origin("other.txt", "theirs\n", "feat: someone else")

    ok, output = sync_with_base(cfg, ticket)
    assert ok, output
    parents = repo.git("rev-list", "--parents", "-n", "1", "HEAD", cwd=path).split()[1:]
    assert parents == [work, upstream], "first parent is the ticket work, second is the base: no rebase"
    assert (path / "other.txt").read_text() == "theirs\n"

    ok, output = sync_with_base(cfg, ticket)
    assert ok and "Already up to date" in output


def test_sync_with_base_aborts_on_conflict(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("README.md", "ours\n", cwd=path)
    ours = repo.commit("docs: ours (T1)", cwd=path)
    repo.commit_on_origin("README.md", "theirs\n", "docs: theirs")

    ok, output = sync_with_base(cfg, ticket)
    assert not ok
    assert "CONFLICT" in output
    assert repo.git("rev-parse", "HEAD", cwd=path) == ours
    assert repo.git("status", "--porcelain", cwd=path) == ""
    assert not (repo.root / ".git" / "worktrees" / "T1" / "MERGE_HEAD").exists()
    assert (path / "README.md").read_text() == "ours\n"


def test_push_branch_never_forces(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("feature.txt", "work\n", cwd=path)
    work = repo.commit("feat: work (T1)", cwd=path)
    push_branch(cfg, ticket)
    assert repo.git("rev-parse", "refs/heads/forge/T1", cwd=repo.origin) == work

    other = repo.clone()
    repo.git("fetch", "-q", "origin", cwd=other)
    repo.git("checkout", "-q", "-b", "forge/T1", "origin/forge/T1", cwd=other)
    repo.write("intruder.txt", "x\n", cwd=other)
    theirs = repo.commit("feat: pushed elsewhere", cwd=other)
    repo.push(cwd=other, branch="forge/T1")

    repo.write("feature.txt", "more work\n", cwd=path)
    repo.commit("feat: more (T1)", cwd=path)
    with pytest.raises(GitError):
        push_branch(cfg, ticket)
    assert repo.git("rev-parse", "refs/heads/forge/T1", cwd=repo.origin) == theirs


def test_changed_protected_flags_modify_and_delete_but_not_add(forge_repo):
    forge_repo.write(".github/workflows/ci.yml", "name: ci\n")
    forge_repo.write(".github/workflows/lint.yml", "name: lint\n")
    forge_repo.commit("ci: add workflows")
    forge_repo.push()
    cfg = forge_repo.config()
    with forge_repo.store(max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "p", "Protected", "body")
        path = ensure_worktree(cfg, ticket)
        assert changed_protected(cfg, ticket) == []

        forge_repo.write("src/app.py", "print('hi')\n", cwd=path)
        forge_repo.write(".github/workflows/new.yml", "name: new\n", cwd=path)
        forge_repo.write(".forge/roles/planner.md", "custom\n", cwd=path)
        forge_repo.commit("feat: additions only", cwd=path)
        assert changed_protected(cfg, ticket) == [], "adding files, even under protected dirs, is allowed"

        forge_repo.write(".forge/config.toml", "[verify]\ncommands = []\n", cwd=path)
        (path / ".github" / "workflows" / "ci.yml").unlink()
        forge_repo.commit("chore: weaken checks", cwd=path)
        assert changed_protected(cfg, ticket) == [".forge/config.toml", ".github/workflows/ci.yml"]

        forge_repo.write(".github/workflows/lint.yml", "name: changed\n", cwd=path)
        assert ".github/workflows/lint.yml" in changed_protected(cfg, ticket), "uncommitted edits count too"


@pytest.mark.parametrize(
    ("path", "patterns", "expected"),
    [
        (".forge/config.toml", [".forge/**"], True),
        (".forge/roles/a/b.md", [".forge/**"], True),
        (".forgery/x", [".forge/**"], False),
        (".github/workflows/ci.yml", [".github/workflows/*.yml"], True),
        (".github/workflows/sub/ci.yml", [".github/workflows/*.yml"], False),
        ("src/pkg/settings.py", ["**/settings.py"], True),
        ("settings.py", ["**/settings.py"], True),
        ("docs/a.md", ["docs/"], True),
        ("Makefile", ["Makefile"], True),
        ("sub/Makefile", ["Makefile"], False),
        ("a.c", ["?.c"], True),
        ("ab.c", ["?.c"], False),
    ],
)
def test_path_matches(path, patterns, expected):
    assert path_matches(path, patterns) is expected


def test_worktree_resumes_the_remote_branch_from_a_single_branch_clone(setup):
    from agent_factory.config import load_config
    from agent_factory.state import Store

    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("feature.txt", "work\n", cwd=path)
    work = repo.commit("feat: work (T1)", cwd=path)
    push_branch(cfg, ticket)

    clone = repo.workspace / "single branch clone"
    repo.git("clone", "-q", "--single-branch", "--branch", "main", str(repo.origin), str(clone), cwd=repo.workspace)
    with Store(clone, max_cycles=3) as other:
        resumed = other.create_ticket("adhoc", "demo", "Demo", "body")
        again = ensure_worktree(load_config(clone), resumed)
        assert repo.git("rev-parse", "HEAD", cwd=again) == work, "the existing remote ticket branch is resumed"


@pytest.mark.skipif(os.name == "nt", reason="git ignores executable bits on Windows checkouts")
def test_snapshot_detects_executable_bit_changes(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    repo.write("README.md", "modified\n", cwd=path)
    first = snapshot(path)
    os.chmod(path / "README.md", 0o755)
    assert snapshot(path) != first


def test_snapshot_sees_edits_inside_an_already_modified_submodule(setup):
    repo, cfg, store, ticket = setup
    path = ensure_worktree(cfg, ticket)
    library = repo.workspace / "library repo"
    repo.git("init", "-q", "-b", "main", str(library), cwd=repo.workspace)
    repo.write("lib.txt", "v1\n", cwd=library)
    repo.commit("feat: library", cwd=library)
    repo.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "lib", cwd=path)
    repo.commit("chore: add submodule", cwd=path)
    repo.write("lib/lib.txt", "edited once\n", cwd=path)
    first = snapshot(path)
    repo.write("lib/lib.txt", "edited twice\n", cwd=path)
    assert snapshot(path) != first

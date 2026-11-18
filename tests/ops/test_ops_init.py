# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from ops_support import make_repo, run_cli, sh

from agent_factory import init as forge_init
from agent_factory.init import InitOptions, init_project
from agent_factory.opsutil import STATUS_LABELS

REPO_ROOT = Path(__file__).resolve().parents[2]
ALL_LABELS = {"forge", *STATUS_LABELS}


def label_names(fake_gh) -> set[str]:
    return {label["name"] for label in fake_gh.state["labels"]}


def test_init_creates_layout_labels_and_gitignore(repo: Path, fake_gh) -> None:
    assert init_project(repo, InitOptions()) == 0
    config = tomllib.loads((repo / ".forge" / "config.toml").read_text(encoding="utf-8"))
    assert config["project"]["base_branch"] == "main"
    assert config["sources"]["github"]["label"] == "forge"
    assert config["verify"]["protected"] == [".forge/**", ".github/workflows/**"]
    assert "roles" not in config  # role examples stay commented out
    assert (repo / ".forge" / "roles" / "README.md").is_file()
    assert ".forge/state/" in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert sh(repo, "git", "check-ignore", ".forge/state/forge.db").strip() == ".forge/state/forge.db"
    assert label_names(fake_gh) == ALL_LABELS
    assert not (repo / ".claude").exists() and not (repo / ".opencode").exists()


def test_init_is_idempotent(repo: Path, fake_gh, capsys: pytest.CaptureFixture[str]) -> None:
    assert init_project(repo, InitOptions(integrations=["claude"])) == 0
    snapshot = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    fake_gh.clear_calls()
    capsys.readouterr()
    assert init_project(repo, InitOptions(integrations=["claude"])) == 0
    out = capsys.readouterr().out
    assert "created" not in out and "replaced" not in out
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts} == snapshot
    assert not [c for c in fake_gh.calls if c[:2] == ["label", "create"]]


def test_init_keeps_customised_files_unless_forced(repo: Path, fake_gh) -> None:
    init_project(repo, InitOptions(offline=True))
    config = repo / ".forge" / "config.toml"
    custom = config.read_text(encoding="utf-8").replace("commands = []", 'commands = ["pytest -q"]')
    config.write_text(custom, encoding="utf-8")
    assert init_project(repo, InitOptions(offline=True)) == 0
    assert config.read_text(encoding="utf-8") == custom
    assert init_project(repo, InitOptions(offline=True, force=True)) == 0
    assert "commands = []" in config.read_text(encoding="utf-8")
    assert (repo / ".forge" / "config.toml.bak").read_text(encoding="utf-8") == custom


def test_init_treats_crlf_checkout_as_unchanged(repo: Path, fake_gh, capsys: pytest.CaptureFixture[str]) -> None:
    init_project(repo, InitOptions(offline=True))
    config = repo / ".forge" / "config.toml"
    config.write_bytes(config.read_bytes().replace(b"\n", b"\r\n"))
    capsys.readouterr()
    init_project(repo, InitOptions(offline=True))
    assert ".forge/config.toml: unchanged" in capsys.readouterr().out


def test_init_offline_makes_no_github_calls(repo: Path, fake_gh) -> None:
    assert init_project(repo, InitOptions(offline=True)) == 0
    assert fake_gh.calls == []


def test_init_keeps_existing_label_and_adds_missing(repo: Path, fake_gh) -> None:
    fake_gh.update(labels=[{"name": "forge", "color": "000000", "description": "mine"}])
    assert init_project(repo, InitOptions()) == 0
    forge_label = next(lbl for lbl in fake_gh.state["labels"] if lbl["name"] == "forge")
    assert forge_label["color"] == "000000"
    assert label_names(fake_gh) == ALL_LABELS


def test_init_reports_label_failure(repo: Path, fake_gh) -> None:
    fake_gh.update(fail=["label list"])
    assert init_project(repo, InitOptions()) == 1
    assert (repo / ".forge" / "config.toml").is_file()


def test_init_custom_label_and_base_branch(repo: Path, fake_gh) -> None:
    assert init_project(repo, InitOptions(label='queue "x"', base_branch="develop")) == 0
    config = tomllib.loads((repo / ".forge" / "config.toml").read_text(encoding="utf-8"))
    assert config["project"]["base_branch"] == "develop"
    assert config["sources"]["github"]["label"] == 'queue "x"'
    assert 'queue "x"' in label_names(fake_gh)


def test_init_detects_base_branch_from_origin_head(tmp_path: Path, fake_gh) -> None:
    base = tmp_path / "trunk project"
    base.mkdir()
    work = make_repo(base)
    sh(work, "git", "checkout", "-q", "-b", "trunk")
    sh(work, "git", "push", "-q", "origin", "trunk")
    sh(work, "git", "remote", "set-head", "origin", "trunk")
    sh(work, "git", "checkout", "-q", "-b", "feature")
    init_project(work, InitOptions(offline=True))
    assert (
        tomllib.loads((work / ".forge" / "config.toml").read_text(encoding="utf-8"))["project"]["base_branch"]
        == "trunk"
    )


def test_init_integrations_match_repository_copies(repo: Path, fake_gh) -> None:
    assert init_project(repo, InitOptions(offline=True, integrations=["claude", "opencode"])) == 0
    claude = (repo / ".claude" / "commands" / "forge.md").read_text(encoding="utf-8")
    opencode = (repo / ".opencode" / "commands" / "forge.md").read_text(encoding="utf-8")
    assert claude == (REPO_ROOT / "integrations" / "claude" / "forge.md").read_text(encoding="utf-8")
    assert opencode == (REPO_ROOT / "integrations" / "opencode" / "forge.md").read_text(encoding="utf-8")
    assert claude.startswith("---\n") and "$ARGUMENTS" in claude and "allowed-tools: Bash(forge:*)" in claude
    assert opencode.startswith("---\n") and "$ARGUMENTS" in opencode


def test_init_gitignore_appends_without_duplicates(repo: Path, fake_gh) -> None:
    (repo / ".gitignore").write_text("node_modules/", encoding="utf-8")
    init_project(repo, InitOptions(offline=True))
    init_project(repo, InitOptions(offline=True))
    lines = (repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "node_modules/" and lines.count(".forge/state/") == 1


def test_init_respects_existing_ignore_variant(repo: Path, fake_gh) -> None:
    (repo / ".gitignore").write_text("/.forge/state\n", encoding="utf-8")
    init_project(repo, InitOptions(offline=True))
    assert (repo / ".gitignore").read_text(encoding="utf-8") == "/.forge/state\n"


def test_init_outside_git_repo_fails(tmp_path: Path, fake_gh) -> None:
    plain = tmp_path / "not a repo"
    plain.mkdir()
    assert init_project(plain, InitOptions(offline=True)) == 2
    assert not (plain / ".forge").exists()


def test_init_from_subdirectory_targets_repo_root(repo: Path, fake_gh) -> None:
    sub = repo / "pkg" / "deep"
    sub.mkdir(parents=True)
    assert init_project(sub, InitOptions(offline=True)) == 0
    assert (repo / ".forge" / "config.toml").is_file() and not (sub / ".forge").exists()


def test_init_cli_flags(repo: Path, fake_gh) -> None:
    code, out, _ = run_cli([forge_init.register], ["--project", str(repo), "init", "--with", "claude", "--offline"])
    assert code == 0
    assert ".claude/commands/forge.md: created" in out and "labels: skipped (--offline)" in out
    with pytest.raises(SystemExit):
        run_cli([forge_init.register], ["init", "--with", "vim"])


def test_generated_config_loads_with_core_loader(repo: Path, fake_gh) -> None:
    config = pytest.importorskip("agent_factory.config", reason="[core] config module not merged yet")
    init_project(repo, InitOptions(offline=True))
    cfg = config.load_config(repo)
    assert cfg.base_branch == "main"
    assert cfg.max_cycles == 3 and cfg.land_auto is False

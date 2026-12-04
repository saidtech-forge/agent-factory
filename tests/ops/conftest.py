# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ops_support import HERE, FakeGh, install_tool, make_repo, write_script  # noqa: E402

FAKE_AGENT = """\
import sys
if "--version" in sys.argv:
    print("fakeagent 1.2.3")
"""

FAKE_CLAUDE = """\
import sys
if "--version" in sys.argv:
    print("2.1.336 (Claude Code)")
"""

FAKE_HERMES = """\
import os, sys
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("Hermes Agent v0.0.0-fake")
    sys.exit(0)
if args[:2] == ["profile", "show"]:
    sys.exit(0 if args[2] in os.environ.get("FAKE_HERMES_PROFILES", "").split(",") else 1)
sys.exit(2)
"""


@pytest.fixture(autouse=True)
def ops_git_env(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path_factory.mktemp("git home")
    gitconfig = home / ".gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = Ops Tester\n\temail = ops@example.invalid\n"
        "[core]\n\tautocrlf = false\n[init]\n\tdefaultBranch = main\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("FORGE_GH", raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    base = tmp_path / "ops project"
    base.mkdir()
    return make_repo(base)


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "fake bin"
    path.mkdir()
    monkeypatch.setenv("PATH", str(path) + os.pathsep + os.environ.get("PATH", ""))
    return path


@pytest.fixture
def fake_gh(tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    state = tmp_path / "gh-state.json"
    state.write_text(json.dumps({"labels": [], "issues": [], "calls": []}), encoding="utf-8")
    shim = install_tool(bin_dir, "gh", HERE / "fake_gh_ops.py")
    monkeypatch.setenv("FAKE_GH_STATE", str(state))
    monkeypatch.setenv("FORGE_GH", str(shim))
    return FakeGh(state, shim)


@pytest.fixture
def fake_agents(tmp_path: Path, bin_dir: Path) -> Path:
    scripts = tmp_path / "fake scripts"
    scripts.mkdir()
    install_tool(bin_dir, "fakeagent", write_script(scripts / "fakeagent.py", FAKE_AGENT))
    install_tool(bin_dir, "hermes", write_script(scripts / "hermes.py", FAKE_HERMES))
    install_tool(bin_dir, "fakeclaude", write_script(scripts / "fakeclaude.py", FAKE_CLAUDE))
    return bin_dir

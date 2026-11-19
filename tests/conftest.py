# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Makes the shared fixtures in tests/fixtures/ available to every test folder."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from forge_fixtures import (  # noqa: E402,F401
    fake_agent,
    fake_bin,
    fake_gh,
    forge_repo,
    isolated_git_env,
    make_forge_repo,
)


@pytest.fixture(autouse=True)
def isolated_skill_homes(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Skill search reads the user's skill folders (~/.claude/skills, Hermes home, ...): every test gets empty ones,
    so the developer's installed skills never reach a prompt under test."""
    home = tmp_path_factory.mktemp("skill home")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    return home

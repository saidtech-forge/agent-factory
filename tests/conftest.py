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


# The fake agent CLIs are the test runtimes: these variables are how a test drives them, so they are what such a
# runtime needs to start. Agents start from an empty environment (E-1); without this the fakes would not run.
FAKE_RUNTIME_ENV = (
    "FAKE_AGENT_DIR",
    "FAKE_AGENT_FLAVOR",
    "FAKE_AGENT_MODE",
    "FAKE_AGENT_REPLY",
    "FAKE_AGENT_STDERR",
    "FORGE_FAKE_SCENARIO",
    "FAKE_GH_STATE",  # the fake gh CLIs: forge's gh calls get the reduced env too
    "FAKE_GH_RT_STATE",
)


@pytest.fixture(autouse=True)
def fake_runtime_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_factory import envlist

    for name in FAKE_RUNTIME_ENV:
        monkeypatch.setitem(envlist.SYSTEM_ENV, name, "test: drives the fake agent CLI")

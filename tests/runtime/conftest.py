# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import json

import pytest
from rt_support import HERE, isolate_git, make_shim


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch, tmp_path):
    isolate_git(monkeypatch, tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no codex home"))  # the user's codex config must not leak in


@pytest.fixture(autouse=True)
def fake_gh_state(monkeypatch, tmp_path):
    """Every runtime test talks to the stateful fake gh through core's FORGE_GH override."""
    folder = tmp_path / "fake gh"
    folder.mkdir()
    state_file = folder / "state.json"
    state_file.write_text(json.dumps({}), encoding="utf-8")
    monkeypatch.setenv("FAKE_GH_RT_STATE", str(state_file))
    monkeypatch.setenv("FORGE_GH", str(make_shim(folder / "bin", "gh", HERE / "fake_gh_rt.py")))
    from rt_harness import Doctor

    Doctor.result = 0
    return state_file

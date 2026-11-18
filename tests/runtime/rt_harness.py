# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Builds an orchestrator wired to the test doubles and the role-scripted fake agent; also a child-process entry
point used by the crash/resume test: python rt_harness.py <project> <scenario.json>."""

from __future__ import annotations

import functools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import rt_doubles
from rt_support import FAKE_ROLE_AGENT

CHECK_SCRIPT = """import pathlib, sys
feature = pathlib.Path('feature.txt')
sys.exit(0 if feature.exists() and feature.read_text().strip() == 'good' else 1)
"""


def make_config(project: Path, scenario: dict, **overrides) -> rt_doubles.Config:
    state = project.parent / "fake-agent"
    state.mkdir(exist_ok=True)
    scenario_path = state / "scenario.json"
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    check = state / "check.py"
    check.write_text(CHECK_SCRIPT, encoding="utf-8")
    roles = {"defaults": {"runtime": "fake", "timeout_minutes": 2}, **overrides.pop("roles", {})}
    return rt_doubles.Config(
        project_root=project,
        verify_commands=[f'"{sys.executable}" "{check}"'],
        runtimes={"fake": {"argv": [sys.executable, str(FAKE_ROLE_AGENT), "{prompt_file}", "{cwd}"],
                           "env": {"FORGE_FAKE_SCENARIO": str(scenario_path)}}},
        roles=roles,
        **overrides,
    )


def make_deps(max_cycles: int = 3) -> SimpleNamespace:
    return SimpleNamespace(Store=functools.partial(rt_doubles.Store, max_cycles=max_cycles),
                           GitHub=rt_doubles.GitHub, gitops=rt_doubles.gitops, verify=rt_doubles.verify,
                           land=rt_doubles.land, doctor=rt_doubles.doctor, sources=rt_doubles.sources)


def agent_calls(project: Path) -> list[dict]:
    calls_dir = project.parent / "fake-agent" / "calls"
    if not calls_dir.is_dir():
        return []
    records = [json.loads(p.read_text(encoding="utf-8")) for p in calls_dir.glob("*.json")]
    return sorted(records, key=lambda r: r["start"])


if __name__ == "__main__":
    rt_doubles.install_gitops_if_missing()
    from agent_factory.orchestrator import Orchestrator

    project_dir = Path(sys.argv[1])
    scenario_data = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    config = make_config(project_dir, scenario_data)
    sys.exit(Orchestrator(config, make_deps(), 1, None).run(once=False))

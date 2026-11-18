# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Wiring for runtime tests on the real core: Config, Store, gitops, verify, land and GitHub (with the stateful
fake `gh` from fake_gh_rt.py on FORGE_GH). Only `doctor` is replaced, because the real preflight needs a GitHub
login; the Orchestrator takes its collaborators as `deps` for exactly this reason.

Also a child-process entry point used by the crash/resume test: python rt_harness.py <project> <scenario.json>.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from rt_support import FAKE_ROLE_AGENT

from agent_factory import gitops, land, sources, state, verify
from agent_factory.config import BUILTIN_ROLES, parse_config
from agent_factory.github import GitHub

CHECK_SCRIPT = """import pathlib, sys
feature = pathlib.Path('feature.txt')
sys.exit(0 if feature.exists() and feature.read_text().strip() == 'good' else 1)
"""


def core_config(
    project: Path,
    *,
    runtime: str = "claude",
    model: str | None = None,
    timeout_minutes: float = 30,
    roles: dict | None = None,
    **fields: Any,
) -> Any:
    """A real core Config: every role on `runtime`, with per-role overrides merged and other fields replaced."""
    base = parse_config(Path(project), "")
    entries = {
        role: {"runtime": runtime, "model": model, "profile": None, "timeout_minutes": timeout_minutes}
        for role in BUILTIN_ROLES
    }
    for role, extra in (roles or {}).items():
        entries[role] = {**entries[role], **extra}
    return dataclasses.replace(base, roles=entries, **fields)


def make_config(project: Path, scenario: dict, **overrides: Any) -> Any:
    state_dir = project.parent / "fake-agent"
    state_dir.mkdir(exist_ok=True)
    scenario_path = state_dir / "scenario.json"
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    check = state_dir / "check.py"
    check.write_text(CHECK_SCRIPT, encoding="utf-8")
    runtimes = {
        "fake": {
            "argv": [sys.executable, str(FAKE_ROLE_AGENT), "{prompt_file}", "{cwd}"],
            "env": {"FORGE_FAKE_SCENARIO": str(scenario_path)},
        }
    }
    fields: dict[str, Any] = {
        "verify_commands": [f'"{sys.executable}" "{check}"'],
        "runtimes": runtimes,
        "land_auto": True,
        "required_checks": "all",
    }
    fields.update(overrides)
    return core_config(project, runtime="fake", timeout_minutes=2, **fields)


class Doctor:
    result = 0

    @staticmethod
    def doctor(cfg: Any, run_checks: bool = False) -> int:
        return Doctor.result


def make_deps(max_cycles: int = 3) -> SimpleNamespace:
    return SimpleNamespace(
        Store=functools.partial(state.Store, max_cycles=max_cycles),
        GitHub=GitHub,
        gitops=gitops,
        verify=verify,
        land=land,
        doctor=Doctor,
        sources=sources,
    )


def agent_calls(project: Path) -> list[dict]:
    calls_dir = project.parent / "fake-agent" / "calls"
    if not calls_dir.is_dir():
        return []
    records = [json.loads(p.read_text(encoding="utf-8")) for p in calls_dir.glob("*.json")]
    return sorted(records, key=lambda r: r["start"])


def gh_calls(state_file: Path, *prefix: str) -> list[dict]:
    folder = state_file.parent / "gh-calls"
    if not folder.is_dir():
        return []
    calls = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]
    return [c for c in calls if c["argv"][: len(prefix)] == list(prefix)]


def moves(store: Any, ticket_id: str) -> list[str]:
    return [e["data"]["to"] for e in store.events(ticket_id, "move")]


def kinds(store: Any, ticket_id: str) -> list[str]:
    return [e["kind"] for e in store.events(ticket_id)]


if __name__ == "__main__":
    from agent_factory.orchestrator import Orchestrator

    project_dir = Path(sys.argv[1])
    scenario_data = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    config = make_config(project_dir, scenario_data)
    sys.exit(Orchestrator(config, make_deps(), 1, None).run(once=False))

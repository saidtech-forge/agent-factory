# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Shared helpers of the JEV runtime tests: a complete config file on the scripted fake agent, and one run."""

from __future__ import annotations

from pathlib import Path

from rt_harness import make_config, make_deps

from agent_factory.config import parse_config
from agent_factory.orchestrator import Orchestrator
from agent_factory.state import Store

GOOD = {"commit": {"path": "feature.txt", "content": "good"}}
BODY = "Please make feature.txt say good, and change nothing else."  # long enough to proceed (ask-or-proceed)


def lit(text: str) -> str:
    return "'" + text + "'"


def config_text(project: Path, scenario: dict, extra: str) -> str:
    """A complete config file: every role on the scripted fake agent, real verify and landing, plus `extra`."""
    base = make_config(project, scenario)
    fake = base.runtimes["fake"]
    argv = ", ".join(lit(a) for a in fake["argv"])
    return (
        '[defaults]\nruntime = "fake"\ntimeout_minutes = 2\nmax_cycles = 3\n'
        f"[verify]\ncommands = [{lit(base.verify_commands[0])}]\n"
        '[land]\nauto = true\nrequired_checks = "all"\n'
        f"[runtimes.fake]\nargv = [{argv}]\n"
        f"env = {{ FORGE_FAKE_SCENARIO = {lit(fake['env']['FORGE_FAKE_SCENARIO'])} }}\n" + extra
    )


def run(project: Path, scenario: dict, extra: str, *, title="docs: update the guide", write=False, store=None):
    text = config_text(project, scenario, extra)
    if write:
        (project / ".forge").mkdir(exist_ok=True)
        (project / ".forge" / "config.toml").write_text(text, encoding="utf-8", newline="\n")
    cfg = parse_config(project, text)
    deps = make_deps(3)
    store = store or deps.Store(project)
    ticket = store.create_ticket("adhoc", "1", title, BODY)
    code = Orchestrator(cfg, deps, 1, None).run(once=False)
    return code, store, store.get(ticket.id), cfg


def selected(store: Store, ticket_id: str) -> list[tuple[str, str, str]]:
    return [
        (e["data"]["role"], e["data"]["weight"], e["data"]["member"]) for e in store.events(ticket_id, "group.selected")
    ]

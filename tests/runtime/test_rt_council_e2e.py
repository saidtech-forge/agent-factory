# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""P4.9: a high-risk ticket end to end with fake agent CLIs and an all-one-provider council (CI runs it on Windows,
macOS and Linux): it lands on the council's approval, and a crash between the ballots and the tally resumes the same
sitting without a second ballot or a changed roster."""

from __future__ import annotations

from pathlib import Path

import pytest
from jev_support import BODY, GOOD
from rt_harness import agent_calls, make_deps
from rt_support import make_project
from test_rt_council import COUNCIL, HIGH_DATA, config_text

from agent_factory.config import parse_config
from agent_factory.ext import council
from agent_factory.orchestrator import EXIT_DONE, EXIT_ERROR, Orchestrator
from agent_factory.state import Store

TWO_MEMBERS = (
    '  { name = "c-one", runtime = "seat", provider = "acme", tier = "heavy" },\n'
    '  { name = "c-two", runtime = "fake", model = "other", provider = "acme", tier = "heavy" },\n'
)


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def seats(project: Path) -> list[str]:
    return sorted(c["seat"] for c in agent_calls(project) if c["role"] == "council")


def test_a_high_risk_ticket_lands_on_an_all_one_provider_council_and_resumes_after_a_crash(project, monkeypatch):
    text = config_text(project, {"triager": [HIGH_DATA], "implementer": [GOOD]}, COUNCIL).replace(
        '  { name = "c-one", runtime = "seat", provider = "acme", tier = "heavy" },\n', TWO_MEMBERS
    )
    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "config.toml").write_text(text, encoding="utf-8", newline="\n")
    cfg = parse_config(project, text)
    providers = {m.provider for m in cfg.groups["council"].members}
    assert providers == {"acme"} and cfg.council.require_distinct_providers is False

    real = council.tally
    crashes = []

    def crash(ballots, rule):
        crashes.append(len(ballots))
        raise RuntimeError("power cut between the ballots and the tally")

    monkeypatch.setattr(council, "tally", crash)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "feat: add a column", BODY)
    assert Orchestrator(cfg, make_deps(3), 1, None).run(once=False) == EXIT_ERROR
    assert crashes == [4] and store.get(ticket.id).phase == "signoff"
    first_seats = seats(project)
    rows = store.council_seats(ticket.id)
    rosters = store.events(ticket.id, "council.roster")
    assert len(rows) == 4 and len(rosters) == 1 and not store.events(ticket.id, "council.result")

    monkeypatch.setattr(council, "tally", real)
    assert Orchestrator(cfg, make_deps(3), 1, None).run(once=False) == EXIT_DONE
    final = store.get(ticket.id)
    assert final.phase == "landed"
    assert seats(project) == first_seats  # no seat was asked a second time
    assert [r["id"] for r in store.council_seats(ticket.id)] == [r["id"] for r in rows]
    assert store.events(ticket.id, "council.roster") == rosters  # the roster was not recomputed
    (result,) = [e["data"] for e in store.events(ticket.id, "council.result")]
    assert result["outcome"] == "APPROVE" and result["request"]["spec_floor"] is True
    # the decisive db-engineer seat skipped the implementer's identity (`fake`, model `other` differs, so c-two may
    # sit) and the SPEC section 5 floor holds: at least one APPROVE from a runtime or model other than the implementer
    assert any(row["independent"] and row["verdict"] == "APPROVE" for row in store.council_seats(ticket.id))
    assert "signer" not in [c["role"] for c in agent_calls(project)]
    store.close()

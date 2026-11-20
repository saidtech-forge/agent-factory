# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""W9 through the orchestrator with the scripted fake agent and a real SQLite store: a low-risk ticket signs off on
the cheapest signer, medium / high / security / labelled tickets keep the route weight, a light signer that escalates
or answers invalidly is checked once at the route weight, replay reproduces the decision, the owner's table override
works, and `forge budget` shows signer cost by risk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jev_support import BODY, GOOD, config_text, selected
from rt_harness import agent_calls, make_deps
from rt_support import make_project

from agent_factory import cli
from agent_factory.config import ConfigError, parse_config
from agent_factory.ext import engine, signoff
from agent_factory.orchestrator import EXIT_DONE, Orchestrator
from agent_factory.state import Store

SIGNERS = """
[groups.signers]
members = [
  { name = "s-strong", runtime = "fake", model = "m-strong", tier = "heavy", cost_rank = 9 },
  { name = "s-cheap", runtime = "fake", model = "m-cheap", tier = "light", cost_rank = 1 },
]
[roles.signer]
group = "signers"
"""
JEV = SIGNERS + "[jev]\n"
ESCALATE = "VERDICT: ESCALATE\n\nReason: the change does not match the plan."
APPROVE = "VERDICT: APPROVE\n\nAll criteria proven."


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def go(project: Path, scenario: dict, extra: str, *, labels=(), write=False, title="Add feature"):
    text = config_text(project, scenario, extra)
    if write:
        (project / ".forge").mkdir(exist_ok=True)
        (project / ".forge" / "config.toml").write_text(text, encoding="utf-8", newline="\n")
    cfg = parse_config(project, text)
    deps = make_deps(3)
    store = deps.Store(project)
    ticket = store.create_ticket("adhoc", "1", title, BODY)
    if labels:
        store.event(ticket.id, "source.labels", {"labels": list(labels)})
    code = Orchestrator(cfg, deps, 1, None).run(once=False)
    return code, store, store.get(ticket.id), cfg


def signers(store: Store, ticket_id: str) -> list[tuple[str, str]]:
    return [(weight, member) for role, weight, member in selected(store, ticket_id) if role == "signer"]


def weight_decisions(store: Store, ticket_id: str) -> list[tuple[str, str]]:
    return [(d["value"], d["rule_id"]) for d in store.decisions(ticket_id, "signoff-weight")]


def signer_calls(project: Path) -> int:
    return sum(1 for call in agent_calls(project) if call["role"] == "signer")


# ---------------------------------------------------------------- low risk: light, recorded, replayable


def test_a_low_risk_ticket_signs_off_on_the_cheapest_signer_and_replays(project, capsys):
    code, store, ticket, _ = go(project, {"implementer": [GOOD]}, JEV, write=True)
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.risk == "low"
    assert signers(store, ticket.id) == [("light", "s-cheap")]
    assert weight_decisions(store, ticket.id) == [("light", "signoff.low-risk")]
    [decision] = store.decisions(ticket.id, "signoff-weight")
    assert decision["decided_by"] == "rule" and decision["rules_sha256"] == ticket.route["rules_sha256"]
    assert decision["inputs"]["route_weight"] == "heavy" and decision["inputs"]["signoff"] == "signer"
    event = store.last_event(ticket.id, "signoff.weight")["data"]
    assert event == {"weight": "light", "route_weight": "heavy", "lightened": True, "risk": "low", "mode": "signer"}
    # telemetry: the attempt events carry the weight and the member
    ok = store.last_event(ticket.id, "attempt.ok")["data"]
    assert (ok["role"], ok["weight"], ok["member"]) == ("signer", "light", "s-cheap")
    [attempt] = [a for a in store.attempts(ticket.id) if a["role"] == "signer"]
    start = [e["data"] for e in store.events(ticket.id, "attempt-start") if e["data"]["attempt"] == attempt["id"]]
    assert start[0]["weight"] == "light" and start[0]["member"] == "s-cheap"
    assert signer_calls(project) == 1 and store.events(ticket.id, "signoff.escalated") == []
    line = "- signoff-weight = light (rule signoff.low-risk, by rule"
    assert line in (Path(store.artifact_dir(ticket.id)) / "decisions.md").read_text(encoding="utf-8")
    store.close()
    assert cli.main(["--project", str(project), "jev", "replay", ticket.id]) == 0
    out = capsys.readouterr().out
    assert "same          signoff-weight   light (rule)" in out and "0 differences" in out
    # forge budget: signer cost by risk and weight
    assert cli.main(["--project", str(project), "budget", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["signer_by_risk"]
    assert rows == [{"risk": "low", "weight": "light", "attempts": 1, "usd": 0.0}]
    assert cli.main(["--project", str(project), "budget"]) == 0
    assert "signer cost by risk:" in capsys.readouterr().out


# ---------------------------------------------------------------- medium, high, security, labels, council: unchanged


def test_a_medium_risk_ticket_keeps_the_route_weight(project):
    medium = {"triager": ["VERDICT: ACCEPT risk=medium surfaces=none\n\nOk."], "implementer": [GOOD]}
    code, store, ticket, _ = go(project, medium, JEV)
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert signers(store, ticket.id) == [("heavy", "s-strong")]
    assert weight_decisions(store, ticket.id) == [("route", "signoff.risk")]
    assert store.last_event(ticket.id, "signoff.weight")["data"]["lightened"] is False
    assert signer_calls(project) == 1


def choose(project: Path, extra: str = "", *, risk="low", surfaces=(), labels=(), mode="signer", facts=None):
    """`signoff.choose` on a real store and config, without running agents: (weight, its decision row)."""
    cfg = parse_config(project, "[jev]\n" + extra)
    with Store(project) as store:
        ticket = store.create_ticket("adhoc", str(len(store.list()) + 1), "Add feature", BODY)
        store.update(ticket.id, risk=risk, surfaces=list(surfaces))
        if facts is not None:
            store.update(ticket.id, route={"template": "standard", "facts": facts})
        if labels:
            store.event(ticket.id, "source.labels", {"labels": list(labels)})
        weight = signoff.choose(cfg, store, store.get(ticket.id), mode, "heavy")
        return weight, store.decisions(ticket.id, "signoff-weight")[-1]


@pytest.mark.parametrize(
    ("kwargs", "rule"),
    [
        ({}, "signoff.low-risk"),
        ({"risk": "medium"}, "signoff.risk"),
        ({"risk": "high"}, "signoff.floor"),
        ({"surfaces": ("security",)}, "signoff.floor"),
        ({"facts": {"risk": "high", "surfaces": []}}, "signoff.floor"),  # routed high: the template was floored
        ({"labels": ("security",)}, "signoff.labelled"),
        ({"labels": ("safety",)}, "signoff.labelled"),
        ({"mode": "council"}, "signoff.council"),
        ({"mode": "signer+council"}, "signoff.council"),
    ],
)
def test_only_a_plain_low_risk_ticket_gets_the_light_signer(project, kwargs, rule):
    weight, row = choose(project, **kwargs)
    assert (weight, row["value"], row["rule_id"]) == (
        ("light", "light", rule) if rule == "signoff.low-risk" else ("heavy", "route", rule)
    )


def test_a_signer_before_a_council_keeps_the_route_weight(project):
    extra = JEV + '[council]\nmode = "in-addition"\ntriggers = []\n'
    migration = {"path": "db/migrations/0001.sql", "content": "x"}
    step = {"edit": migration, "commit": {"path": "feature.txt", "content": "good"}}
    code, store, ticket, _ = go(project, {"implementer": [step]}, extra)
    assert ticket.phase == "landed" and ticket.risk == "low"
    assert weight_decisions(store, ticket.id) == [("route", "signoff.council")]
    assert signers(store, ticket.id) == [("heavy", "s-strong")]
    assert store.events(ticket.id, "council.result")  # the council sat after the signer, at its own weight


# ---------------------------------------------------------------- the escalation guard


def test_a_light_signer_that_escalates_is_checked_once_at_the_route_weight(project, capsys):
    scenario = {"implementer": [GOOD], "signer": [ESCALATE, APPROVE]}
    code, store, ticket, _ = go(project, scenario, JEV, write=True)
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert signers(store, ticket.id) == [("light", "s-cheap"), ("heavy", "s-strong")]
    assert weight_decisions(store, ticket.id) == [("light", "signoff.low-risk"), ("route", "signoff.escalate.verdict")]
    [escalated] = [e["data"] for e in store.events(ticket.id, "signoff.escalated")]
    assert (escalated["reason"], escalated["member"], escalated["from"], escalated["to"]) == (
        "ESCALATE",
        "s-cheap",
        "light",
        "heavy",
    )
    folder = Path(store.artifact_dir(ticket.id))
    assert (folder / signoff.LIGHT_ARTIFACT).read_text(encoding="utf-8").startswith("VERDICT: ESCALATE")
    assert (folder / "signoff.md").read_text(encoding="utf-8").startswith("VERDICT: APPROVE")
    assert signer_calls(project) == 2
    store.close()
    assert cli.main(["--project", str(project), "jev", "replay", ticket.id]) == 0
    assert "0 differences" in capsys.readouterr().out
    assert cli.main(["--project", str(project), "budget", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["signer_by_risk"]
    assert [(r["risk"], r["weight"], r["attempts"]) for r in rows] == [("low", "light", 1), ("low", "heavy", 1)]


def test_the_route_weight_signer_has_the_last_word_and_runs_only_once(project):
    code, store, ticket, _ = go(project, {"implementer": [GOOD], "signer": [ESCALATE]}, JEV)
    assert ticket.phase == "needs-owner" and "signer escalated" in ticket.note
    assert signers(store, ticket.id) == [("light", "s-cheap"), ("heavy", "s-strong")]
    assert signer_calls(project) == 2 and len(store.events(ticket.id, "signoff.escalated")) == 1


def test_an_invalid_light_answer_escalates_to_the_route_weight(project):
    scenario = {"implementer": [GOOD], "signer": ["no verdict", "still none", APPROVE]}
    code, store, ticket, _ = go(project, scenario, JEV)
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert signers(store, ticket.id) == [("light", "s-cheap"), ("heavy", "s-strong")]
    assert [a["outcome"] for a in store.attempts(ticket.id) if a["role"] == "signer"] == ["invalid", "invalid", "ok"]
    assert weight_decisions(store, ticket.id)[-1] == ("route", "signoff.escalate.invalid")
    assert store.last_event(ticket.id, "signoff.escalated")["data"]["reason"] == "invalid"


def test_a_light_escalate_recorded_before_a_crash_still_gets_its_escalation(project):
    store = Store(project)
    ticket = store.create_ticket("adhoc", "1", "Add feature", BODY)
    store.event(ticket.id, "move", {"from": "review", "to": "signoff", "note": ""})
    store.event(ticket.id, "signoff.weight", {"weight": "light", "route_weight": "heavy", "lightened": True})
    store.event(ticket.id, "attempt.ok", {"role": "signer", "detail": "ESCALATE", "weight": "light"})
    assert signoff.state(store, ticket.id) == signoff.State("ESCALATE", False, "ESCALATE")
    store.event(ticket.id, "signoff.escalated", {"reason": "ESCALATE"})
    assert signoff.state(store, ticket.id) == signoff.State(None, True, None)
    store.event(ticket.id, "attempt.ok", {"role": "signer", "detail": "APPROVE", "weight": "heavy"})
    assert signoff.state(store, ticket.id) == signoff.State("APPROVE", True, None)
    # a new entry into signoff starts over
    store.event(ticket.id, "move", {"from": "needs-owner", "to": "signoff", "note": ""})
    assert signoff.state(store, ticket.id) == signoff.State()
    # a light step that timed out owes its escalation too; a violation never does
    store.event(ticket.id, "signoff.weight", {"weight": "light", "route_weight": "heavy", "lightened": True})
    store.event(ticket.id, "role.failed", {"role": "signer", "outcome": "violation"})
    assert signoff.state(store, ticket.id).trigger is None
    store.event(ticket.id, "role.failed", {"role": "signer", "outcome": "timeout"})
    assert signoff.state(store, ticket.id) == signoff.State(None, False, "timeout")
    store.close()


@pytest.mark.parametrize(
    ("outcome", "verdict", "expected"),
    [
        ("ok", "APPROVE", None),
        ("ok", "ESCALATE", "ESCALATE"),
        ("invalid", "no verdict line", "invalid"),
        ("timeout", "no result", "timeout"),
        ("violation", "read-only role changed x", None),
        ("wait", "2026-11-20T03:00:00Z", None),
        ("budget", "budget exhausted", None),
        ("no-member", "none", None),
    ],
)
def test_only_an_escalate_an_invalid_or_a_timed_out_light_signer_is_re_run(outcome, verdict, expected):
    assert signoff.trigger(outcome, verdict) == expected


# ---------------------------------------------------------------- the owner's override


OFF = """
[jev.decisions.signoff-weight]
semantics = "first-match"
values = ["light", "route"]
default = "route"
[[jev.decisions.signoff-weight.rules]]
id = "signoff.always-full"
when = {}
then = "route"
"""
EVERYWHERE = OFF.replace('"signoff.always-full"', '"signoff.always-light"').replace('then = "route"', 'then = "light"')


def test_the_owner_can_turn_light_signoff_off_per_project(project):
    code, store, ticket, _ = go(project, {"implementer": [GOOD]}, JEV + OFF)
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert signers(store, ticket.id) == [("heavy", "s-strong")]
    assert weight_decisions(store, ticket.id) == [("route", "signoff.always-full")]


def test_the_owner_can_widen_it_but_never_below_the_high_risk_floor(project):
    weight, row = choose(project, EVERYWHERE, risk="medium")
    assert (weight, row["value"], row["rule_id"]) == ("light", "light", "signoff.always-light")
    weight, row = choose(project, EVERYWHERE, risk="high")
    assert (weight, row["value"], row["rule_id"], row["inputs"]["floor"]) == (
        "heavy",
        "route",
        "signoff.floor",
        "ticket risk high",
    )
    weight, row = choose(project, EVERYWHERE, surfaces=("security",))
    assert (weight, row["rule_id"], row["inputs"]["floor"]) == ("heavy", "signoff.floor", "ticket security surface")


def test_an_owner_override_decision_replays_from_its_kept_rules(project):
    choose(project, EVERYWHERE, risk="medium")
    cfg = parse_config(project, "[jev]\n")  # the config changed since: replay still uses the rules it decided with
    with Store(project) as store:
        result = engine.replay(cfg, store, store.list()[0].id)
    [row] = [r for r in result["decisions"] if r["decision"] == "signoff-weight"]
    assert (row["status"], row["replayed"]) == ("same", "light") and result["differences"] == 0
    assert result["rules_changed"]  # and it says the rules differ from the current config


@pytest.mark.parametrize(
    "bad",
    [
        OFF.replace('values = ["light", "route"]', 'values = ["light", "standard"]')
        .replace('default = "route"', 'default = "standard"')
        .replace('then = "route"', 'then = "standard"'),
        OFF.replace('semantics = "first-match"', 'semantics = "strictest"'),
    ],
)
def test_an_override_must_keep_the_values_and_first_match(project, bad):
    with pytest.raises(ConfigError, match="signoff-weight must keep"):
        parse_config(project, "[jev]\n" + bad)

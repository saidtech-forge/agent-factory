# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Phase 0 runtime hooks: P0.2 (panel/alternate keys), P0.4 (ext/protocols.py, run_role member/skills) and P0.5
(read-only roles `council`, `router`, `skill-ranker` with their verdict grammar)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from rt_harness import core_config
from rt_support import make_project, make_shim

from agent_factory import agent, gitops, roles
from agent_factory.config import parse_config
from agent_factory.ext import protocols
from agent_factory.ext.settings import Member
from agent_factory.runtimes import READ_ONLY
from agent_factory.state import Store

DESIGN = Path(__file__).resolve().parents[2] / "docs" / "design" / "council-skills-groups-jev.md"


class T:
    def __init__(self, risk=None, surfaces=()):
        self.risk, self.surfaces = risk, list(surfaces)


# ---------------------------------------------------------------- P0.2


def test_panel_override_and_signer_alternate_from_the_file_drive_panel_and_signer(tmp_path):
    cfg = parse_config(
        tmp_path,
        '[roles.panel]\nlow = ["reviewer-tests"]\nsecurity = ["reviewer-security", "reviewer-tests"]\n'
        '[roles.implementer]\nruntime = "codex"\nmodel = "m"\n'
        '[roles.signer]\nruntime = "codex"\nmodel = "m"\n'
        '[roles.signer.alternate]\nruntime = "claude"\nmodel = "opus"\n',
    )
    assert roles.panel_for(cfg, T("low", ["security"])) == ["reviewer-tests", "reviewer-security"]
    assert roles.signer_settings(cfg, T("low")).runtime == "codex"
    independent = roles.signer_settings(cfg, T("high"))
    assert (independent.runtime, independent.model) == ("claude", "opus")


# ---------------------------------------------------------------- P0.4 protocols


def test_builtins_implement_every_protocol_and_answer_none(tmp_path):
    cfg = parse_config(tmp_path, '[groups.g]\nmembers = [{ name = "m", runtime = "codex", tier = "heavy" }]\n')
    points = protocols.builtin_extension_points(cfg)
    assert isinstance(points.router, protocols.Router)
    assert isinstance(points.members, protocols.MemberDirectory)
    assert isinstance(points.budget, protocols.BudgetLedger)
    assert isinstance(points.mirror, protocols.Mirror)
    assert points.skill_sources == ()
    assert points.router.route(protocols.TicketFacts(risk="low"), list(cfg.jev.templates.values())) is None
    assert [m.name for m in points.members.members("g")] == ["m"] and points.members.members("ghost") is None
    assert points.mirror.escalation(object(), "why") is None and points.mirror.decision("x") is None
    reservation = points.budget.reserve("T1", 0.25)
    assert reservation and points.budget.reservations == {reservation: ("T1", 0.25)}
    points.budget.release(reservation)
    assert points.budget.reservations == {}


def test_a_connector_shaped_object_satisfies_the_protocols():
    class Skills:
        name = "mahmoud-os"

        def list_skills(self):
            return [protocols.SkillRecord("tdd", "mahmoud-os", "test first", "0" * 64)]

    assert isinstance(Skills(), protocols.SkillSource)
    assert not isinstance(object(), protocols.Router)


# ---------------------------------------------------------------- P0.4 run_role(member=, skills=)


@pytest.fixture
def claude_project(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "claude")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nLooks right.")
    shim = make_shim(tmp_path / "bin", "claude")
    cfg = core_config(project, runtime="claude", model="sonnet", runtimes={"claude": {"binary": str(shim)}})
    store = Store(project)
    ticket = store.create_ticket("adhoc", "1", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)

    def calls():
        path = tmp_path / "rec" / "calls.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    return cfg, store, ticket, calls


def _without_nonce(text: str) -> str:
    return re.sub(r"-[0-9a-f]{12}\b", "-NONCE", text)


def test_run_role_records_identical_argv_with_and_without_the_new_parameters(claude_project):
    cfg, store, ticket, calls = claude_project
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1, member=None, skills=None) == ("ok", "PASS")
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1, skills=[]) == ("ok", "PASS")
    first, *others = calls()
    for other in others:
        # each step gets its own throwaway review checkout (E-2), in the same place
        assert other["argv"] == first["argv"] and Path(other["cwd"]).parent == Path(first["cwd"]).parent
        assert _without_nonce(other["stdin"]) == _without_nonce(first["stdin"])
    assert all(a["member"] is None and a["group_name"] is None for a in store.attempts(ticket.id))


def test_run_role_on_a_member_uses_its_runtime_model_and_records_it(claude_project):
    cfg, store, ticket, calls = claude_project
    member = Member(name="claude-opus", runtime="claude", group="coders", model="opus", provider="anthropic")
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1, member=member) == ("ok", "PASS")
    argv = calls()[0]["argv"]
    assert argv[argv.index("--model") + 1] == "opus"
    (attempt,) = store.attempts(ticket.id)
    assert (attempt["member"], attempt["group_name"], attempt["model"]) == ("claude-opus", "coders", "opus")
    assert store.last_event(ticket.id, "attempt.ok")["data"]["member"] == "claude-opus"


def test_run_role_delivers_given_skill_records_and_records_them(claude_project):
    cfg, store, ticket, calls = claude_project
    skill = protocols.SkillRecord(
        "tdd", "claude", "test first", "0" * 64, body="Red, green, refactor.", trust="instructions"
    )
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1, skills=[skill]) == ("ok", "PASS")
    assert "### Skill: tdd (source claude; instructions)\nRed, green, refactor." in calls()[0]["stdin"]
    (row,) = store.attempt_skills(ticket.id)
    assert (row["name"], row["delivery"], row["sha256"]) == ("tdd", "prompt", "0" * 64)


# ---------------------------------------------------------------- P0.5 roles


@pytest.mark.parametrize("role", ["council", "router", "skill-ranker"])
def test_extension_roles_are_read_only_built_ins(role, tmp_path):
    assert role in roles.ROLES and role not in roles.WRITE_ROLES
    assert role in parse_config(tmp_path, "").roles
    template = roles.role_template(core_config(Path("/nonexistent")), role)
    assert "## Handling untrusted input" in template and "## Output format (strict)" in template


def test_router_runs_read_only_through_run_role(claude_project, monkeypatch):
    cfg, store, ticket, calls = claude_project
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: DECIDE value=ask\n\nThe request names no acceptance criteria.")
    assert agent.run_role(cfg, store, ticket, "router", 1) == ("ok", "DECIDE")
    read_only_args = agent.get_runtime(cfg, "claude").capability_args(READ_ONLY)
    assert all(arg in calls()[0]["argv"] for arg in read_only_args)
    assert (Path(store.artifact_dir(ticket.id)) / "router-1.md").is_file()
    prompt = calls()[0]["stdin"]
    assert "FORGE-ROLE: router" in prompt
    assert "ROUTE carries `template=`, ROSTER `picks=`, DECIDE `value=`" in prompt


@pytest.mark.parametrize("seat", ["db-engineer", "advisory1-db-engineer"])
def test_a_council_seat_runs_through_run_role_and_writes_its_ballot(claude_project, monkeypatch, seat):
    cfg, store, ticket, calls = claude_project
    ballot = "VERDICT: ESCALATE persona=db-engineer scope=data\n\nReason: the migration locks every row."
    monkeypatch.setenv("FAKE_AGENT_REPLY", ballot)
    assert agent.run_role(cfg, store, ticket, "council", 1, seat=seat) == ("ok", "ESCALATE")
    assert (Path(store.artifact_dir(ticket.id)) / f"council-1-{seat}.md").read_text(encoding="utf-8").startswith(ballot)
    read_only_args = agent.get_runtime(cfg, "claude").capability_args(READ_ONLY)
    assert all(arg in calls()[0]["argv"] for arg in read_only_args)


def test_a_council_ballot_for_another_persona_is_invalid(claude_project, monkeypatch):
    cfg, store, ticket, _ = claude_project
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: APPROVE persona=qa-lead\n\nFine.")
    outcome, reason = agent.run_role(cfg, store, ticket, "council", 1, seat="db-engineer")
    assert outcome == "invalid" and "not this seat's persona db-engineer" in reason
    assert not (Path(store.artifact_dir(ticket.id)) / "council-1-db-engineer.md").exists()


def test_a_council_role_without_a_seat_is_refused_before_any_attempt(claude_project):
    cfg, store, ticket, _ = claude_project
    with pytest.raises(ValueError, match="seat"):
        agent.run_role(cfg, store, ticket, "council", 1)
    assert store.attempts(ticket.id) == []


def _design_ballots() -> list[str]:
    blocks = re.findall(r"```\n(VERDICT: [A-Z]+ persona=.*?)```", DESIGN.read_text(encoding="utf-8"), re.S)
    assert len(blocks) == 3
    return blocks


def test_every_persona_ballot_of_the_design_is_valid():
    for ballot in _design_ballots():
        persona = re.search(r"persona=(\S+)", ballot).group(1)
        assert roles.validate_artifact("council", ballot, {"persona": persona})[0], ballot
        assert roles.validate_artifact("council", ballot)[0]


ROUTER_EXAMPLES = [
    ("VERDICT: ROUTE template=critical", {"templates": ["standard", "critical"]}),
    ("VERDICT: ABSTAIN", {}),
    ("VERDICT: DECIDE value=ask", {"allowed": ["proceed", "ask"]}),
    (
        "VERDICT: ROSTER picks=product-owner,business-analyst",
        {"personas": ["product-owner", "business-analyst", "project-manager"], "picks": 2},
    ),
    ("VERDICT: DECIDE value=reviewer-experience,reviewer-security", {"set_valued": True}),
    ("VERDICT: DECIDE value=none", {"set_valued": True}),
]


@pytest.mark.parametrize(("line", "context"), ROUTER_EXAMPLES)
def test_router_examples_are_valid(line, context):
    assert line in DESIGN.read_text(encoding="utf-8") or "set_valued" in context
    assert roles.validate_artifact("router", f"{line}\n\nBecause.", context) == (True, line.split()[1])


@pytest.mark.parametrize(
    "line", ["VERDICT: SKILLS picks=security-review,test-driven-development", "VERDICT: SKILLS picks=none"]
)
def test_skill_ranker_examples_are_valid(line):
    assert line in DESIGN.read_text(encoding="utf-8")
    context = {"skills": ["security-review", "test-driven-development", "humanizer"]}
    assert roles.validate_artifact("skill-ranker", f"{line}\n\nBoth apply.", context) == (True, "SKILLS")


@pytest.mark.parametrize(
    ("role", "text", "context", "reason"),
    [
        ("council", "VERDICT: PASS persona=qa-lead\n\nok", {}, "not one of"),
        ("council", "VERDICT: VETO persona=qa-lead\n\nok", {}, "not one of"),
        ("council", "VERDICT: APPROVE persona=qa-lead mood=happy\n\nok", {}, "takes exactly"),
        ("council", "VERDICT: APPROVE\n\nok", {}, "takes exactly"),
        ("council", "VERDICT: APPROVE persona=qa-lead scope=tests\n\nok", {}, "takes exactly"),
        ("council", "VERDICT: APPROVE persona=qa-lead\n\nok", {"persona": "db-engineer"}, "not this seat's persona"),
        ("council", "VERDICT: APPROVE persona=pa\n\nok", {"persona": "product-owner"}, "not this seat's persona"),
        ("council", "VERDICT: CHANGES persona=qa-lead\n\n- a.py: missing test", {}, "takes exactly"),
        ("council", "VERDICT: ESCALATE persona=qa-lead\n\nReason: x", {}, "takes exactly"),
        ("council", "VERDICT: CHANGES persona=qa-lead scope=vibes\n\n- a.py: x", {}, "scope must be"),
        ("council", "VERDICT: CHANGES persona=qa-lead scope=tests,tests\n\n- a.py: x", {}, "scope must be"),
        ("council", "VERDICT: CHANGES persona=qa-lead scope=tests\n\nplease add tests", {}, "finding"),
        ("council", "VERDICT: ESCALATE persona=qa-lead scope=tests\n\nowner must decide", {}, "Reason:"),
        ("council", "VERDICT: APPROVE persona=qa-lead", {}, "summary"),
        ("council", "VERDICT: CHANGES persona=qa-lead scope=cost\n\n- x", {"scopes": ["tests"]}, "scope must be"),
        ("router", "VERDICT: ROUTE\n\nx", {}, "takes exactly"),
        ("router", "VERDICT: ROUTE template=lean\n\nx", {"templates": ["standard", "critical"]}, "candidate"),
        ("router", "VERDICT: ROUTE template=lean source=rules\n\nx", {}, "takes exactly"),
        ("router", "VERDICT: DECIDE value=maybe\n\nx", {"allowed": ["proceed", "ask"]}, "not one of"),
        ("router", "VERDICT: DECIDE value=ask,proceed\n\nx", {"allowed": ["proceed", "ask"]}, "single"),
        ("router", "VERDICT: DECIDE value=none\n\nx", {"allowed": ["proceed", "ask"]}, "single"),
        ("router", "VERDICT: ROSTER picks=qa-lead\n\nx", {"personas": ["product-owner"]}, "outside the candidates"),
        (
            "router",
            "VERDICT: ROSTER picks=product-owner\n\nx",
            {"personas": ["product-owner"], "picks": 2},
            "exactly 2",
        ),
        ("router", "VERDICT: ROSTER picks=none\n\nx", {}, "comma list"),
        ("router", "VERDICT: ABSTAIN reason=unsure\n\nx", {}, "takes exactly"),
        ("router", "VERDICT: APPROVE\n\nx", {}, "not one of"),
        ("skill-ranker", "VERDICT: SKILLS picks=ghost\n\nx", {"skills": ["tdd"]}, "outside the candidates"),
        ("skill-ranker", "VERDICT: SKILLS picks=tdd,tdd\n\nx", {}, "comma list"),
        ("skill-ranker", "VERDICT: SKILLS\n\nx", {}, "takes exactly"),
        ("skill-ranker", "VERDICT: ABSTAIN\n\nx", {}, "not one of"),
    ],
)
def test_malformed_extension_verdicts_are_rejected(role, text, context, reason):
    ok, why = roles.validate_artifact(role, text, context)
    assert not ok and reason in why, why

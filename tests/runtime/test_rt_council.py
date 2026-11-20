# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""P4.5-P4.8 on the real core with the scripted fake agent: when the council sits (modes, appeal, split panel at the
cycle limit, `signer+council` templates), what its ballots do (scoped veto, quorum, violation, round 2), what it may
cost, and `forge council`, the board card and the doctor checks."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from jev_support import BODY, GOOD
from rt_harness import agent_calls, make_config, make_deps
from rt_support import FAKE_ROLE_AGENT, make_project

from agent_factory import cli, doctor, state
from agent_factory.board import snapshot
from agent_factory.config import parse_config
from agent_factory.ext import council_run
from agent_factory.orchestrator import EXIT_DONE, EXIT_WAITING, Orchestrator
from agent_factory.state import Store

HIGH_DATA = "VERDICT: ACCEPT risk=high surfaces=data\n\nA new column on runs."
LOW = "VERDICT: ACCEPT risk=low surfaces=none\n\nSmall change."
ESCALATE = "VERDICT: ESCALATE\n\nReason: unsure whether the scope is right."
DATA_SEATS = {"security-engineer", "solution-architect", "db-engineer", "qa-lead"}
GENERAL_SEATS = {"solution-architect", "qa-lead", "product-owner"}


def lit(text: str) -> str:
    return "'" + text + "'"


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def config_text(project: Path, scenario: dict, extra: str, *, max_cycles: int = 3) -> str:
    """Every role on the fake agent `fake`; the signer and the council seats on the same fake agent under another
    runtime name (`seat`), so they are independent of the implementer (SPEC section 5) while sharing one provider."""
    base = make_config(project, scenario)
    fake = base.runtimes["fake"]
    argv = ", ".join(lit(a) for a in fake["argv"])
    env = f"env = {{ FORGE_FAKE_SCENARIO = {lit(fake['env']['FORGE_FAKE_SCENARIO'])} }}\n"
    return (
        f'[defaults]\nruntime = "fake"\ntimeout_minutes = 2\nmax_cycles = {max_cycles}\n'
        f"[verify]\ncommands = [{lit(base.verify_commands[0])}]\n"
        '[land]\nauto = true\nrequired_checks = "all"\n'
        f"[runtimes.fake]\nargv = [{argv}]\n{env}"
        f"[runtimes.seat]\nargv = [{argv}]\n{env}"
        '[roles.signer]\nruntime = "seat"\n'
        "[groups.council]\nmembers = [\n"
        '  { name = "c-one", runtime = "seat", provider = "acme", tier = "heavy" },\n'
        "]\n" + extra
    )


COUNCIL = '[jev]\n[council]\ngroup = "council"\n'
BOTH = '[jev]\ndefault_template = "both"\n[jev.templates.both]\norder = 1\nsignoff = "signer+council"\n' + COUNCIL[6:]
FIXED = {"commit": {"path": "fix.txt", "content": "fixed"}}


def run(project: Path, scenario: dict, extra: str = COUNCIL, *, title="feat: add a field", max_cycles=3, once=False):
    text = config_text(project, scenario, extra, max_cycles=max_cycles)
    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "config.toml").write_text(text, encoding="utf-8", newline="\n")
    cfg = parse_config(project, text)
    deps = make_deps(max_cycles)
    store = deps.Store(project)
    ticket = store.get(store.create_ticket("adhoc", "1", title, BODY).id) if not store.list() else store.list()[0]
    code = Orchestrator(cfg, deps, 1, None).run(once=once)
    return code, store, store.get(ticket.id), cfg


def seats_called(project: Path) -> list[str]:
    return [c["seat"] for c in agent_calls(project) if c["role"] == "council"]


def roles_called(project: Path) -> list[str]:
    return [c["role"] for c in agent_calls(project)]


def results(store: Store, ticket_id: str) -> list[dict]:
    return [e["data"] for e in store.events(ticket_id, "council.result")]


# ---------------------------------------------------------------- P4.5: triggers and modes


def test_a_high_risk_ticket_is_signed_by_a_persona_council_instead_of_the_signer(project):
    code, store, ticket, _ = run(project, {"triager": [HIGH_DATA], "implementer": [GOOD]})
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert "signer" not in roles_called(project)
    assert set(seats_called(project)) == DATA_SEATS
    (result,) = results(store, ticket.id)
    assert result["outcome"] == "APPROVE" and result["request"]["spec_floor"] is True
    assert result["tally_line"].startswith("VERDICT: APPROVE approve=4 changes=0")
    rows = store.council_seats(ticket.id)
    assert {row["persona"] for row in rows} == DATA_SEATS and all(row["independent"] for row in rows)
    assert {row["member"] for row in rows} == {"c-one"}  # one member, one provider, every seat
    folder = Path(store.artifact_dir(ticket.id))
    assert (
        (folder / "council-1-roster.md")
        .read_text(encoding="utf-8")
        .startswith("VERDICT: ROSTER rosters=sensitive,api-schema seats=4 decisive=db-engineer source=rules")
    )
    assert all((folder / f"council-1-{persona}.md").is_file() for persona in DATA_SEATS)
    assert (folder / "council-1.md").read_text(encoding="utf-8").startswith("VERDICT: APPROVE")
    roster = store.decisions(ticket.id, "council-roster")[-1]  # J9: the roster is a recorded JEV decision
    assert roster["decided_by"] == "rule" and roster["rule_id"] == "council-roster.rules"
    assert set(roster["value"].split(",")) == DATA_SEATS


def test_the_transition_table_has_no_council_phase_or_move():
    assert set(state.TRANSITIONS) == set(state.ALL_STATES)
    assert state.TRANSITIONS["signoff"] == frozenset({"needs-owner", "declined", "land", "implement"})
    assert state.TRANSITIONS["review"] == frozenset({"needs-owner", "declined", "signoff", "implement"})


def test_a_signer_escalate_is_appealed_and_the_council_can_land_it(project):
    scenario = {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE]}
    code, store, ticket, _ = run(project, scenario)
    assert ticket.phase == "landed" and set(seats_called(project)) == GENERAL_SEATS
    (result,) = results(store, ticket.id)
    assert result["trigger"] == "appeal" and result["outcome"] == "APPROVE"
    assert store.decisions(ticket.id, "council-needed")[-1]["rule_id"] == "council.appeal"


def test_a_council_escalate_after_an_appeal_goes_to_the_owner_with_both_reasons(project):
    veto = "VERDICT: ESCALATE persona=product-owner scope=scope\n\nReason: the request asked for less than this."
    scenario = {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE], "council:product-owner": [veto]}
    code, store, ticket, _ = run(project, scenario)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert "signer ESCALATE (Reason: unsure whether the scope is right.)" in ticket.note
    assert "council ESCALATE: in-scope ESCALATE veto" in ticket.note and "VERDICT: ESCALATE" in ticket.note
    assert roles_called(project).count("signer") == 1  # never appealed again, signer not re-run


def test_without_appeal_a_signer_escalate_goes_straight_to_the_owner(project):
    scenario = {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE]}
    code, store, ticket, _ = run(project, scenario, COUNCIL + "appeal = false\n")
    assert ticket.phase == "needs-owner" and ticket.note.startswith("signer escalated: Reason: unsure")
    assert seats_called(project) == []


def test_in_addition_a_triggered_tickets_signer_escalate_goes_to_the_owner(project):
    scenario = {"triager": [HIGH_DATA], "implementer": [GOOD], "signer": [ESCALATE]}
    code, store, ticket, _ = run(project, scenario, COUNCIL + 'mode = "in-addition"\n')
    assert ticket.phase == "needs-owner" and "signer escalated" in ticket.note and seats_called(project) == []


def test_in_addition_both_the_signer_and_the_council_must_approve(project):
    code, store, ticket, _ = run(
        project, {"triager": [HIGH_DATA], "implementer": [GOOD]}, COUNCIL + 'mode = "in-addition"\n'
    )
    assert ticket.phase == "landed" and roles_called(project).count("signer") == 1
    assert results(store, ticket.id)[0]["request"]["spec_floor"] is False  # the signer carries SPEC section 5


def test_after_signer_runs_the_council_only_when_the_signer_escalates(project):
    extra = COUNCIL + 'mode = "after-signer"\n'
    code, store, ticket, _ = run(project, {"triager": [HIGH_DATA], "implementer": [GOOD]}, extra)
    assert ticket.phase == "landed" and seats_called(project) == []


def test_an_appeal_changes_at_the_cycle_limit_goes_to_the_owner(project):
    changes = "VERDICT: CHANGES persona=qa-lead scope=tests\n\n- tests/test_feature.py: no test for the new path."
    scenario = {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE], "council:qa-lead": [changes]}
    code, store, ticket, _ = run(project, scenario, max_cycles=1)
    assert ticket.phase == "needs-owner" and "cycle limit reached" in ticket.note
    assert "council CHANGES: in-scope CHANGES veto" in ticket.note


def test_an_appeal_that_cannot_be_convened_names_why(project):
    scenario = {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE]}
    code, store, ticket, _ = run(project, scenario, COUNCIL + "max_usd = 0.10\n")
    assert ticket.phase == "needs-owner" and "appeal not convened: council estimate $0.50" in ticket.note
    assert seats_called(project) == []


@pytest.mark.parametrize("risk", ["low", "high"])
def test_a_signer_plus_council_template_needs_both_approvals_in_replace_signer_mode(project, risk):
    triage = f"VERDICT: ACCEPT risk={risk} surfaces=none\n\nok"
    code, store, ticket, _ = run(project, {"triager": [triage], "implementer": [GOOD]}, BOTH)
    assert ticket.phase == "landed" and roles_called(project).count("signer") == 1 and seats_called(project)
    assert results(store, ticket.id)[0]["mode"] == "in-addition"


def test_a_signer_plus_council_signer_escalate_is_never_appealed(project):
    code, store, ticket, _ = run(project, {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE]}, BOTH)
    assert ticket.phase == "needs-owner" and "signer escalated" in ticket.note and seats_called(project) == []


def test_a_split_panel_at_the_cycle_limit_is_decided_by_the_council(project):
    scenario = {
        "triager": ["VERDICT: ACCEPT risk=medium surfaces=none\n\nok"],
        "implementer": [GOOD],
        "reviewer-tests": ["VERDICT: CHANGES\n\n- tests: a nit about naming."],
    }
    code, store, ticket, _ = run(project, scenario, max_cycles=1)
    assert ticket.phase == "landed" and "signer" not in roles_called(project)
    (result,) = results(store, ticket.id)
    assert result["trigger"] == "split-at-limit"
    moves = [e["data"] for e in store.events(ticket.id, "move")]
    assert {"from": "review", "to": "signoff"} == {k: moves[-3][k] for k in ("from", "to")}
    prompt = next(Path(store.artifact_dir(ticket.id), "logs").glob("council-c1-*.prompt.md")).read_text("utf-8")
    assert "The review panel split at the cycle limit" in prompt


def test_without_a_council_table_a_council_rule_still_fails_closed(project):
    step = {
        "edit": {"path": "db/migrations/0001.sql", "content": "x"},
        "commit": {"path": "feature.txt", "content": "good"},
    }
    text = config_text(project, {"implementer": [step]}, "[jev]\n")
    code, store, ticket, _ = run(project, {"implementer": [step]}, "[jev]\n")
    assert ticket.phase == "needs-owner" and "no [council] table is configured" in ticket.note
    assert text


# ---------------------------------------------------------------- P4.6: ballots


def test_an_in_scope_security_changes_sends_the_ticket_back_and_out_of_scope_only_dissents(project, tmp_path):
    finding = "VERDICT: CHANGES persona={persona} scope=security\n\n- services/api.py: no tenant filter."
    approve = "VERDICT: APPROVE persona={persona}\n\nfixed"
    scenario = {
        "triager": [HIGH_DATA],
        "implementer": [GOOD, FIXED],
        "council:security-engineer": [finding, approve],
    }
    code, store, ticket, _ = run(project, scenario)
    first = results(store, ticket.id)[0]
    assert first["outcome"] == "CHANGES" and first["tally"]["vetoes"] == 1 and ticket.phase == "landed"
    assert [e["data"]["to"] for e in store.events(ticket.id, "move")].count("implement") == 2
    # the implementer of the next cycle sees the council's tally and the seat ballots it has to fix
    logs = Path(store.artifact_dir(ticket.id), "logs")
    prompt = next(logs.glob("implementer-c2-*.prompt.md")).read_text(encoding="utf-8")
    assert "council-1.md" in prompt and "council-1-security-engineer.md" in prompt
    assert "no tenant filter" in prompt and "council-1-roster.md" not in prompt


def test_the_same_objection_from_qa_lead_lands_with_dissent(project):
    finding = "VERDICT: CHANGES persona={persona} scope=security\n\n- services/api.py: no tenant filter."
    scenario = {"triager": [HIGH_DATA], "implementer": [GOOD], "council:qa-lead": [finding]}
    code, store, ticket, _ = run(project, scenario)
    (result,) = results(store, ticket.id)
    assert result["outcome"] == "APPROVE" and result["dissent"] == ["qa-lead"] and ticket.phase == "landed"
    assert result["tally"]["outofscope"] == 1
    tally = (Path(store.artifact_dir(ticket.id)) / "council-1.md").read_text(encoding="utf-8")
    assert "- qa-lead (c-one, seat/-/-): CHANGES scope=security [out-of-scope]: - services/api.py" in tally


def test_one_valid_ballot_is_no_quorum(project):
    junk = "I think it is fine."
    scenario = {
        "triager": [LOW],
        "implementer": [GOOD],
        "signer": [ESCALATE],
        "council:qa-lead": [junk],
        "council:solution-architect": [junk],
    }
    code, store, ticket, _ = run(project, scenario)
    assert ticket.phase == "needs-owner" and "council NOQUORUM" in ticket.note
    rows = {row["persona"]: row for row in store.council_seats(ticket.id)}
    assert rows["qa-lead"]["verdict"] == "absent" and rows["qa-lead"]["outcome"] == "invalid"


def test_a_seat_that_modifies_the_worktree_is_a_violation(project):
    scenario = {
        "triager": [LOW],
        "implementer": [GOOD],
        "signer": [ESCALATE],
        "council:qa-lead": [{"write": "oops.txt", "text": "VERDICT: APPROVE persona=qa-lead\n\nok"}],
    }
    code, store, ticket, _ = run(project, scenario)
    assert ticket.phase == "needs-owner" and "council seat attempt failed (violation)" in ticket.note
    assert results(store, ticket.id)[0]["status"] == "violation"


def test_round_two_and_advisory_seats_write_distinct_paths(project):
    extra = (
        '[jev]\n[council]\ngroup = "council"\nrounds = 2\nadvisory_seats = 2\nmax_usd = 4.0\n'
        'default_roster = "core"\n[council.rosters.core]\norder = 1\nlead = "solution-architect"\n'
        'required = ["solution-architect", "qa-lead", "db-engineer"]\n'
    )
    text_members = '  { name = "c-free", runtime = "seat", provider = "acme", tier = "light", cost_rank = 0 },\n'
    scenario = {"triager": [HIGH_DATA], "implementer": [GOOD]}
    base = config_text(project, scenario, extra).replace(
        '  { name = "c-one", runtime = "seat", provider = "acme", tier = "heavy" },\n',
        '  { name = "c-one", runtime = "seat", provider = "acme", tier = "heavy" },\n' + text_members,
    )
    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "config.toml").write_text(base, encoding="utf-8")
    cfg = parse_config(project, base)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "feat: add a field", BODY)
    Orchestrator(cfg, make_deps(3), 1, None).run(once=False)
    folder = Path(store.artifact_dir(ticket.id))
    names = sorted(p.name for p in folder.glob("council-1-*.md"))
    advisory = [n for n in names if "advisory" in n]
    # both advisory seats take the decisive persona: no optional persona is left unseated
    assert advisory == [
        "council-1-advisory1-db-engineer.md",
        "council-1-advisory2-db-engineer.md",
        "council-1-r2-advisory1-db-engineer.md",
        "council-1-r2-advisory2-db-engineer.md",
    ]
    assert "council-1-r2-db-engineer.md" in names and "council-1-db-engineer.md" in names
    rows = store.council_seats(ticket.id)
    assert {row["round"] for row in rows} == {1, 2} and len(rows) == 10
    round2 = next(Path(store.artifact_dir(ticket.id), "logs").glob("council-c1-*.prompt.md"))
    assert round2  # every seat has its own prompt log
    prompts = [p.read_text("utf-8") for p in Path(store.artifact_dir(ticket.id), "logs").glob("council-c1-*.prompt.md")]
    second = [p for p in prompts if "Round-1 ballots" in p]
    assert len(second) == 5 and all("c-one" not in p and "c-free" not in p for p in second)
    assert store.get(ticket.id).phase == "landed"


@pytest.mark.parametrize("layout", ["persona-first", "shared-prefix"])
def test_every_runtime_gets_its_persona_in_layout_order_and_hermes_runs_the_profile(
    tmp_path, monkeypatch, isolated_skill_homes, layout
):
    from rt_support import FAKE_CLI, make_shim

    from agent_factory import gitops

    project = make_project(tmp_path)
    skill = isolated_skill_homes / ".claude" / "skills" / "security-review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: security-review\ndescription: Review code for security\n---\n\nCheck authz.\n")
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    tables = ""
    personas = {
        "claude": "qa-lead",
        "codex": "solution-architect",
        "hermes": "security-engineer",
        "opencode": "product-owner",
    }
    for flavor, persona in personas.items():
        shim = make_shim(tmp_path / "bin", flavor, FAKE_CLI)
        reply = f"VERDICT: APPROVE persona={persona}\\n\\nok"
        env = f'FAKE_AGENT_FLAVOR = {lit(flavor)}, FAKE_AGENT_REPLY = "{reply}"'
        tables += f"[runtimes.{flavor}]\nbinary = {lit(str(shim))}\nenv = {{ {env} }}\n"
    text = (
        tables + "[groups.council]\nmembers = [\n"
        '  { name = "h-sec", runtime = "hermes", profile = "security-engineer", provider = "acme" },\n'
        '  { name = "c-claude", runtime = "claude", model = "opus", provider = "acme" },\n'
        '  { name = "c-codex", runtime = "codex", model = "gpt", provider = "acme" },\n'
        '  { name = "c-oc", runtime = "opencode", model = "free", provider = "acme", tier = "light", cost_rank = 0 },\n'
        "]\n"
        '[council]\ngroup = "council"\nadvisory_seats = 1\n'
        '[council.assign]\nsecurity-engineer = ["h-sec"]\nsolution-architect = ["c-codex"]\nqa-lead = ["c-claude"]\n'
        f'[prompts]\nlayout = "{layout}"\n'
    )
    cfg = parse_config(project, text)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "fix: check tenant", BODY)
    gitops.ensure_worktree(cfg, ticket)
    ticket = store.update(ticket.id, risk="medium", surfaces=["security"], head_sha="0" * 40)
    request = council_run.Request("risk:security", "replace-signer", spec_floor=False)
    result = council_run.convene(cfg, lambda: store, ticket, request, [])
    assert result.status == "decided"
    calls = [json.loads(line) for line in (tmp_path / "rec" / "calls.jsonl").read_text("utf-8").splitlines()]
    # Hermes takes the prompt in a file (`chat --query-file`, Windows shims) or in argv (`--usage-file ... -z`)
    hermes = [c["argv"] for c in calls if "--query-file" in c["argv"] or "--usage-file" in c["argv"]]
    assert hermes and all(argv[:2] == ["-p", "security-engineer"] for argv in hermes)
    logs = Path(store.artifact_dir(ticket.id), "logs")
    prompts = {p.name.split("-")[0]: p.read_text("utf-8") for p in logs.glob("*.prompt.md")}
    assert len(list(logs.glob("council-*.prompt.md"))) == 4  # three deciding seats and the advisory one
    seat_prompts = [p.read_text("utf-8") for p in logs.glob("council-*.prompt.md")]
    for prompt in seat_prompts:
        persona = prompt.index("## Persona: ")
        if layout == "persona-first":
            assert prompt.index("# Role: council seat") < persona < prompt.index("<<<BEGIN UNTRUSTED-REQUEST")
            if "## Persona: security-engineer" in prompt:
                assert persona < prompt.index("### Skill: security-review") < prompt.index("<<<BEGIN")
        else:  # owner decision W8: the shared ticket pack first, then the role, persona and skills
            request_end = prompt.index("<<<END UNTRUSTED-REQUEST-")
            assert request_end < prompt.index("FORGE-ROLE: council") < prompt.index("# Role: council seat") < persona
            if "## Persona: security-engineer" in prompt:
                assert persona < prompt.index("### Skill: security-review")
    if layout == "shared-prefix":  # four runtimes, one byte-identical pack
        assert len({p[: p.index("\nFORGE-ROLE: ")] for p in seat_prompts}) == 1
    runtimes = {row["seat"]: row["runtime"] for row in store.council_seats(ticket.id)}
    assert runtimes == {
        "security-engineer": "hermes",
        "solution-architect": "codex",
        "qa-lead": "claude",
        "advisory1-product-owner": "opencode",
    }
    assert prompts
    store.close()


# ---------------------------------------------------------------- P4.7: cost


def test_the_council_is_trimmed_to_its_cost_cap(project):
    extra = COUNCIL + "max_usd = 0.80\n[budget]\nreserve_per_attempt_usd = 0.25\n"
    scenario = {"triager": [HIGH_DATA], "implementer": [GOOD]}
    text = config_text(project, scenario, extra)
    assert text
    code, store, ticket, _ = run(project, scenario, extra)
    # four required seats cost $1.00 > $0.80: required seats never drop -> not convened, nothing spent
    assert ticket.phase == "needs-owner" and "council not convened: council estimate $1.00" in ticket.note
    assert seats_called(project) == []


def test_unaffordable_falls_back_to_the_independent_signer_when_allowed(project):
    extra = COUNCIL + 'max_usd = 0.10\non_unaffordable = "signer"\n'
    code, store, ticket, _ = run(project, {"triager": [HIGH_DATA], "implementer": [GOOD]}, extra)
    assert ticket.phase == "landed" and roles_called(project).count("signer") == 1 and seats_called(project) == []
    assert results(store, ticket.id)[0]["status"] == "unaffordable"


def test_an_unaffordable_appeal_never_falls_back_to_the_signer(project):
    extra = COUNCIL + 'max_usd = 0.10\non_unaffordable = "signer"\n'
    scenario = {"triager": [LOW], "implementer": [GOOD], "signer": [ESCALATE]}
    code, store, ticket, _ = run(project, scenario, extra)
    assert ticket.phase == "needs-owner" and "appeal not convened" in ticket.note
    assert roles_called(project).count("signer") == 1


# ---------------------------------------------------------------- P4.8: CLI, board, doctor


def test_a_seat_is_independent_only_by_the_model_it_reported(project):
    from agent_factory.ext.council import Ident, Seat
    from agent_factory.ext.settings import Member

    cfg = parse_config(project, config_text(project, {}, COUNCIL))
    with Store(project, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "feat: x", BODY)
        member = Member(name="c-one", runtime="seat", provider="acme", tier="heavy")
        attempt = store.start_attempt(ticket.id, "council", "seat", None, member="c-one", group_name="council")
        store.finish_attempt(attempt, 0, "ok", {"model": "same-model"})
        library = council_run.council.load_library(cfg, resolve_base=False)
        persona = library.personas["qa-lead"]
        seat = Seat("qa-lead", "qa-lead", "required", False, member)
        sitting = council_run.Sitting(1, 1)
        same = Ident("seat", "same-model", "", "acme")
        row = council_run.ballot_row(
            cfg, store, ticket, sitting, seat, persona, 1, "invalid", {"attempt_id": attempt}, same
        )
        assert (row["model"], row["independent"]) == ("same-model", False)
        other = Ident("seat", "other-model", "", "acme")
        row = council_run.ballot_row(
            cfg, store, ticket, sitting, seat, persona, 1, "invalid", {"attempt_id": attempt}, other
        )
        assert row["independent"] is True


def test_an_ungrouped_implementer_is_identified_by_the_model_it_reported(project):
    cfg = parse_config(project, config_text(project, {}, COUNCIL))
    with Store(project, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "feat: x", BODY)
        attempt = store.start_attempt(ticket.id, "implementer", "fake", None)
        store.finish_attempt(attempt, 0, "ok", {"model": "same-model"})
        assert council_run.implementer_ident(cfg, store, store.get(ticket.id)).model == "same-model"


def test_a_reroute_that_reopens_the_gates_voids_the_cycles_council(project):
    from agent_factory import gitops
    from agent_factory.ext import jev

    cfg = parse_config(project, config_text(project, {}, COUNCIL))
    with Store(project, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "feat: x", BODY)
        gitops.ensure_worktree(cfg, ticket)
        ticket = store.update(ticket.id, risk="medium", surfaces=["data"], head_sha="0" * 40)
        for phase in ("plan", "implement", "verify", "review", "signoff"):
            ticket = store.move(ticket.id, phase, "test")
        request = council_run.Request("rule", "replace-signer", spec_floor=False)
        first = council_run.convene(cfg, lambda: store, ticket, request, [])
        assert first.fresh and first.outcome == "APPROVE"
        asked = len(seats_called(project))
        assert council_run.convene(cfg, lambda: store, store.get(ticket.id), request, []).fresh is False
        jev._reopen_gates(store, store.get(ticket.id), "strict", {"signoff": "council"}, {"signoff": "signer+council"})
        assert council_run.sitting_request(store, ticket.id, 1) is None
        for phase in ("signoff",):
            store.move(ticket.id, phase, "test")
        again = council_run.convene(cfg, lambda: store, store.get(ticket.id), request, [])
        assert again.fresh and len(seats_called(project)) == 2 * asked  # every seat is asked again
        assert [r["sitting"] for r in results(store, ticket.id)] == [1, 2]
        assert any(row["seat"].startswith("s2-") for row in store.council_seats(ticket.id))


def test_an_answered_owner_sitting_replays_its_result_after_a_crash(project):
    veto = "VERDICT: ESCALATE persona=product-owner scope=scope\n\nReason: ask the owner."
    approve = "VERDICT: APPROVE persona={persona}\n\nok"
    scenario = {
        "triager": [LOW],
        "implementer": [GOOD],
        "signer": [ESCALATE],
        "council:product-owner": [veto, approve, veto],
    }
    code, store, ticket, cfg = run(project, scenario)
    store.close()
    assert cli.main(["--project", str(project), "council", ticket.id]) == 0
    with Store(project) as again:
        fresh = again.get(ticket.id)
        request = council_run.Request("owner", cfg.council.mode, spec_floor=False)
        first = council_run.convene(cfg, lambda: again, fresh, request, [])
        assert first.fresh and first.outcome == "APPROVE"
        calls = len(seats_called(project))
        # a crash before the move: the next signoff step re-reads sitting 2 instead of opening sitting 3
        replayed = council_run.convene(cfg, lambda: again, again.get(ticket.id), request, [])
        assert (replayed.fresh, replayed.outcome) == (False, "APPROVE") and len(seats_called(project)) == calls
        assert [r["sitting"] for r in results(again, ticket.id)] == [1, 2]


def test_forge_council_from_needs_owner_convenes_a_new_sitting(project):
    veto = "VERDICT: ESCALATE persona=product-owner scope=scope\n\nReason: ask the owner."
    scenario = {
        "triager": [LOW],
        "implementer": [GOOD],
        "signer": [ESCALATE],
        "council:product-owner": [veto, "VERDICT: APPROVE persona={persona}\n\nok"],
    }
    code, store, ticket, cfg = run(project, scenario)
    assert ticket.phase == "needs-owner"
    store.close()
    assert cli.main(["--project", str(project), "council", ticket.id]) == 0
    with Store(project) as again:
        assert again.get(ticket.id).phase == "signoff"
        assert Orchestrator(cfg, make_deps(3), 1, None).run(once=False) == EXIT_DONE
        assert again.get(ticket.id).phase == "landed"
        assert [r["sitting"] for r in results(again, ticket.id)] == [1, 2]
        assert {row["seat"] for row in again.council_seats(ticket.id)} >= {"s2-product-owner", "product-owner"}
        assert (Path(again.artifact_dir(ticket.id)) / "council-1-s2.md").is_file()


def test_forge_council_roster_is_a_dry_run_and_show_replays(project, capsys):
    code, store, ticket, cfg = run(project, {"triager": [HIGH_DATA], "implementer": [GOOD]})
    calls = len(agent_calls(project))
    events = len(store.events(ticket.id))
    store.close()
    capsys.readouterr()
    assert cli.main(["--project", str(project), "council", "roster", ticket.id, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report["roster"]["required"]) == DATA_SEATS and report["cost"]["affordable"] is True
    assert cli.main(["--project", str(project), "council", ticket.id, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["replay"] == [{"cycle": 1, "sitting": 1, "recorded": "APPROVE", "replayed": "APPROVE", "same": True}]
    assert cli.main(["--project", str(project), "council", "replay", ticket.id]) == 0
    assert cli.main(["--project", str(project), "council", "personas"]) == 0
    assert "security-engineer: Security engineer [builtin" in capsys.readouterr().out
    assert len(agent_calls(project)) == calls
    with Store(project) as again:
        assert len(again.events(ticket.id)) == events


def test_the_board_card_shows_roster_seats_veto_and_dissent(project):
    finding = "VERDICT: CHANGES persona={persona} scope=security\n\n- services/api.py: no tenant filter."
    code, store, ticket, _ = run(project, {"triager": [HIGH_DATA], "implementer": [GOOD], "council:qa-lead": [finding]})
    cards = [c for phase in snapshot(project)["phases"] for c in phase["tickets"]]
    card = cards[0]["council"]
    assert card["rosters"] == ["sensitive", "api-schema"] and card["outcome"] == "APPROVE"
    assert card["dissent"] == ["qa-lead"] and card["fired"]["api-schema"] == ["surfaces"]
    qa = next(seat for seat in card["seats"] if seat["persona"] == "qa-lead")
    assert (qa["verdict"], qa["veto"], qa["member"], qa["required"]) == ("CHANGES", "out-of-scope", "c-one", True)
    assert card["estimate_usd"] == 1.0


def test_doctor_warns_when_a_decisive_persona_has_no_guard_passing_member(project):
    text = config_text(project, {}, '[council]\n[roles.council]\nruntime = "fake"\n')
    cfg = parse_config(project, text)
    checks = {c.name: c for c in doctor.collect(project, cfg)}
    assert (
        checks["council personas"].status == "PASS"
        and "security-engineer (builtin" in checks["council personas"].detail
    )
    assert checks["council guard"].status == "WARN" and "db-engineer" in checks["council guard"].detail
    good = parse_config(project, config_text(project, {}, COUNCIL))
    assert "council guard" not in {c.name for c in doctor.collect(project, good)}
    assert FAKE_ROLE_AGENT.is_file() and sys.executable

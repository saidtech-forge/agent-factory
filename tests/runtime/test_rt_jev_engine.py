# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""J9-J12 through the orchestrator with fake agent CLIs that count their invocations: the zero-LLM guarantee, safety
decisions that never reach a model, every wired decision point, the constrained fallback, replay, report, board."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import pytest
from jev_support import GOOD, config_text, run
from rt_harness import agent_calls, make_deps
from rt_support import make_project

from agent_factory import cli
from agent_factory.board import snapshot
from agent_factory.config import parse_config
from agent_factory.ext import engine
from agent_factory.orchestrator import EXIT_DONE, Orchestrator
from agent_factory.state import Store

LIFECYCLE_ROLES = {"triager", "planner", "implementer", "signer"}
MODEL_DECISION_ROLES = {"router", "skill-ranker"}
DOCS_XS = "VERDICT: ACCEPT risk=low surfaces=none type=docs size=xs\n\nA docs fix."
TEMPLATES = """
[jev.templates.lean]
order = 20
trust_labels = true
match = { risk = ["low"], size = ["xs", "s"], type = ["docs"], surfaces = [] }
weight = { implementer = "light" }
budget = { usd = 2.00, attempts = 20 }
upgrade_if = { lines_changed = 300 }
upgrade_to = "standard"
[jev.templates.standard]
order = 10
match = { risk = ["low", "medium"] }
"""


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def roles_called(project: Path) -> list[str]:
    return [call["role"] for call in agent_calls(project)]


# ---------------------------------------------------------------- J11 the zero-LLM guarantee


def test_a_jev_run_makes_zero_model_calls_for_decisions_covered_by_rules(project, capsys):
    code, store, ticket, cfg = run(project, {"triager": [DOCS_XS], "implementer": [GOOD]}, TEMPLATES, write=True)
    assert code == EXIT_DONE and ticket.phase == "landed"
    called = roles_called(project)
    # only lifecycle role invocations: one triager, planner, implementer, reviewer and signer each
    assert sorted(called) == sorted(["triager", "planner", "implementer", "reviewer-correctness", "signer"])
    assert not set(called) & MODEL_DECISION_ROLES  # the router and skill-ranker CLIs are never invoked
    assert all(a["role"] not in MODEL_DECISION_ROLES for a in store.attempts(ticket.id))
    decisions = store.decisions(ticket.id)
    assert {d["decided_by"] for d in decisions} == {"rule"}
    made = {d["decision"] for d in decisions}
    assert {
        "ask-or-proceed",
        "ticket-type",
        "ticket-size",
        "route-template",
        "role-tier",
        "budget",
        "risk-bump",
        "upgrade",
        "review-panel",
        "council-needed",
    } <= made
    by_id = {d["decision"]: d for d in decisions}
    assert by_id["route-template"]["value"] == "lean" and by_id["council-needed"]["rule_id"] == "council.none"
    assert by_id["ask-or-proceed"]["rule_id"] == "ask.proceed"
    lines = (Path(store.artifact_dir(ticket.id)) / "decisions.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(decisions) and all(" by rule" in line for line in lines)
    # J11: replay reproduces every rule decision
    store.close()
    assert cli.main(["--project", str(project), "jev", "replay", ticket.id]) == 0
    out = capsys.readouterr().out
    assert f"{ticket.id}: {len(decisions)} decisions, 0 differences" in out and "differs" not in out


def test_a_safety_decision_without_a_matching_rule_goes_to_needs_owner_never_to_a_model(project):
    # the project's failure-action table keeps the mandatory violation rule but has no catch-all
    table = (
        "[jev]\n[jev.decisions.failure-action]\n"
        'semantics = "first-match"\nvalues = ["retry", "next-member", "wait", "needs-owner"]\n'
        'default = "needs-owner"\nfallback = "needs-owner"\n'
        '[[jev.decisions.failure-action.rules]]\nid = "failure.violation"\n'
        'when = { outcome = ["violation"] }\nthen = "needs-owner"\n'
    )
    code, store, ticket, _ = run(project, {"implementer": ["no verdict here"]}, table, title="Add feature")
    assert ticket.phase == "needs-owner"
    assert "JEV decision failure-action needs the owner" in ticket.note and '"outcome": "invalid"' in ticket.note
    assert not set(roles_called(project)) & MODEL_DECISION_ROLES
    [failure] = store.decisions(ticket.id, "failure-action")
    assert (failure["decided_by"], failure["value"], failure["rule_id"]) == ("owner", "needs-owner", None)
    assert len([a for a in store.attempts(ticket.id) if a["role"] == "implementer"]) == 1  # no retry


def test_a_strict_default_safety_gap_is_settled_without_a_model(project):
    table = (
        "[jev]\n[jev.decisions.failure-action]\n"
        'semantics = "first-match"\nvalues = ["retry", "needs-owner"]\ndefault = "needs-owner"\n'
        '[[jev.decisions.failure-action.rules]]\nid = "failure.violation"\n'
        'when = { outcome = ["violation"] }\nthen = "needs-owner"\n'
    )
    code, store, ticket, _ = run(project, {"implementer": ["no verdict here"]}, table, title="Add feature")
    [failure] = store.decisions(ticket.id, "failure-action")
    assert (failure["decided_by"], failure["value"]) == ("default", "needs-owner")
    assert ticket.phase == "needs-owner" and "implementer attempt failed (invalid)" in ticket.note
    assert not set(roles_called(project)) & MODEL_DECISION_ROLES


# ---------------------------------------------------------------- J9 decision points in the lifecycle


def test_an_empty_body_moves_triage_to_needs_input_without_any_runtime_call(project):
    text = config_text(project, {}, "[jev]\n")
    cfg = parse_config(project, text)
    store = make_deps(3).Store(project)
    ticket = store.create_ticket("adhoc", "1", "Fix it", "")
    Orchestrator(cfg, make_deps(3), 1, None).run(once=True)
    current = store.get(ticket.id)
    assert current.phase == "needs-input" and agent_calls(project) == [] and store.attempts(ticket.id) == []
    triage = (Path(store.artifact_dir(ticket.id)) / "triage.md").read_text(encoding="utf-8")
    assert triage.startswith("VERDICT: ASK\n") and "JEV rule ask.short-body" in triage
    # an answer that completes the request lets the triager run
    store.close()
    assert (
        cli.main(["--project", str(project), "answer", ticket.id, "Make feature.txt say good; the check proves it."])
        == 0
    )
    with Store(project) as again:
        Orchestrator(cfg, make_deps(3), 1, None).run(once=True)
        assert again.get(ticket.id).phase == "plan" and roles_called(project) == ["triager"]


@pytest.mark.parametrize(
    ("path", "rule"),
    [("db/migrations/0001_init.sql", "council.migration"), ("src/billing/charge.py", "council.money")],
)
def test_risky_paths_make_council_needed_and_skip_the_signer(project, path, rule):
    step = {"edit": {"path": path, "content": "x"}, "commit": {"path": "feature.txt", "content": "good"}}
    code, store, ticket, _ = run(project, {"implementer": [step]}, "[jev]\n", title="Add feature")
    council = store.decisions(ticket.id, "council-needed")[-1]
    assert (council["value"], council["rule_id"]) == ("council", rule)
    assert ticket.phase == "needs-owner" and f"JEV rule {rule} requires council signoff" in ticket.note
    assert "signer" not in roles_called(project)
    if rule == "council.migration":  # the migration path also bumped the ticket's data surface
        assert "data" in ticket.surfaces


def test_a_github_path_bumps_risk_and_needs_a_council(project):
    step = {"edit": {"path": ".github/ci.yml", "content": "x"}, "commit": {"path": "feature.txt", "content": "good"}}
    code, store, ticket, _ = run(project, {"implementer": [step]}, "[jev]\n", title="Add feature")
    assert (ticket.risk, ticket.surfaces) == ("medium", ["infra"])
    assert store.decisions(ticket.id, "risk-bump")[-1]["rule_id"] == "risk.infra"
    assert store.decisions(ticket.id, "council-needed")[-1]["rule_id"] == "council.protected"


def test_a_signer_escalate_is_appealed_by_rule(project):
    scenario = {"implementer": [GOOD], "signer": ["VERDICT: ESCALATE\n\nReason: unsure about scope."]}
    code, store, ticket, _ = run(project, scenario, "[jev]\n[council]\ntriggers = []\n", title="Add feature")
    appeal = store.decisions(ticket.id, "council-needed")[-1]
    assert (appeal["value"], appeal["rule_id"]) == ("council", "council.appeal")
    (result,) = [e["data"] for e in store.events(ticket.id, "council.result")]  # P4.5: the appeal convenes
    assert result["trigger"] == "appeal" and result["outcome"] == "APPROVE" and ticket.phase == "landed"


def test_failure_action_retries_once_then_forge_retry_retries_again(project):
    scenario = {"implementer": ["junk", "junk", GOOD]}
    code, store, ticket, cfg = run(project, scenario, "[jev]\n", title="Add feature", write=True)
    assert ticket.phase == "needs-owner"
    assert [d["value"] for d in store.decisions(ticket.id, "failure-action")] == ["retry", "needs-owner"]
    store.close()
    assert cli.main(["--project", str(project), "retry", ticket.id]) == 0
    with Store(project) as again:
        assert Orchestrator(cfg, make_deps(3), 1, None).run(once=False) == EXIT_DONE
        assert again.get(ticket.id).phase == "landed"


def test_a_violation_is_never_retried(project):
    scenario = {"implementer": [GOOD], "reviewer-correctness": [{"write": "oops.txt", "text": "VERDICT: PASS\n\nok"}]}
    code, store, ticket, _ = run(project, scenario, "[jev]\n", title="Add feature")
    reviews = [a for a in store.attempts(ticket.id) if a["role"] == "reviewer-correctness"]
    assert [a["outcome"] for a in reviews] == ["violation"]
    assert store.decisions(ticket.id, "failure-action")[-1]["rule_id"] == "failure.violation"
    assert ticket.phase == "needs-owner"


def test_a_violation_ends_the_step_even_if_the_failure_action_says_retry(project, monkeypatch):
    from dataclasses import replace

    decide = engine.decide

    def retry_always(cfg, store, ticket, decision, inputs, **kwargs):
        out = decide(cfg, store, ticket, decision, inputs, **kwargs)
        return replace(out, value="retry") if decision == "failure-action" else out

    monkeypatch.setattr(engine, "decide", retry_always)
    write = {"write": "oops.txt", "text": "VERDICT: PASS\n\nok"}
    scenario = {"implementer": [GOOD], "reviewer-correctness": [write, write]}
    code, store, ticket, _ = run(project, scenario, "[jev]\n", title="Add feature")
    reviews = [a for a in store.attempts(ticket.id) if a["role"] == "reviewer-correctness"]
    assert [a["outcome"] for a in reviews] == ["violation"] and ticket.phase == "needs-owner"


def test_a_group_rate_limit_backs_off_by_rule_and_falls_back_by_rule(project, monkeypatch):
    from rt_support import FAKE_CLI

    exe, fake_cli = sys.executable.replace("\\", "/"), str(FAKE_CLI).replace("\\", "/")
    monkeypatch.setenv("FAKE_AGENT_DIR", str(project.parent / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")
    extra = (
        f"[runtimes.flaky]\nargv = ['{exe}', '{fake_cli}', '{{prompt_file}}']\n"
        'env = { FAKE_AGENT_MODE = "fail", FAKE_AGENT_STDERR = "Error: 429 Too Many Requests" }\n'
        "[groups.coders]\nmembers = [{ name = 'a', runtime = 'flaky' }, { name = 'b', runtime = 'fake' }]\n"
        "[roles.implementer]\ngroup = 'coders'\n[jev]\n"
    )
    code, store, ticket, _ = run(project, {"implementer": [GOOD]}, extra, title="Add feature")
    assert code == EXIT_DONE and ticket.phase == "landed"
    wait = store.decisions(ticket.id, "wait-backoff")[-1]
    assert (wait["value"], wait["rule_id"]) == ("backoff", "wait.rate-limit")
    action = store.decisions(ticket.id, "failure-action")[-1]
    assert (action["value"], action["rule_id"]) == ("next-member", "failure.infra")
    members = [d["value"] for d in store.decisions(ticket.id, "member")]
    assert members == ["a", "b"]
    health = store.member_health()["a"]
    started = store.attempts(ticket.id)[2]["ended_at"]
    from agent_factory.state import from_iso

    assert (from_iso(health["until"]) - from_iso(started)).total_seconds() >= 3599  # 60 min x 2^0


# ---------------------------------------------------------------- J10 constrained fallback

ASK_GAP = """
[jev.decisions.ask-or-proceed]
semantics = "first-match"
values = ["proceed", "ask"]
default = "ask"
fallback = "llm"
[[jev.decisions.ask-or-proceed.rules]]
id = "ask.short-body"
when = { body_chars = { lt = 40 } }
then = "ask"
[groups.routers]
members = [
  { name = "r-strong", runtime = "fake", tier = "heavy", cost_rank = 9 },
  { name = "r-cheap", runtime = "fake", tier = "light", cost_rank = 1 },
]
[roles.router]
group = "routers"
"""


def test_a_table_without_a_catch_all_asks_the_router_once_on_the_cheapest_member(project):
    scenario = {"router": ["VERDICT: DECIDE value=proceed\n\nThe request is complete."], "implementer": [GOOD]}
    code, store, ticket, _ = run(project, scenario, ASK_GAP, title="Add feature")
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert roles_called(project).count("router") == 1
    [router] = [a for a in store.attempts(ticket.id) if a["role"] == "router"]
    assert router["member"] == "r-cheap"
    [asked] = store.decisions(ticket.id, "ask-or-proceed")
    assert (asked["decided_by"], asked["value"], asked["attempt_id"]) == ("fallback", "proceed", router["id"])
    assert len(asked["prompt_sha256"]) == 64 and asked["cost_usd"] == 0.0
    prompt = next((Path(store.artifact_dir(ticket.id)) / "logs").glob("router-*.prompt.md")).read_text("utf-8")
    assert "## Decision: ask-or-proceed" in prompt and "- `proceed`" in prompt and "- `ask`" in prompt


@pytest.mark.parametrize("answer", ["VERDICT: DECIDE value=maybe\n\nhm", "VERDICT: ABSTAIN\n\nno idea"])
def test_an_unusable_router_answer_gives_the_strict_default_with_no_second_call(project, answer):
    code, store, ticket, _ = run(project, {"router": [answer]}, ASK_GAP, title="Add feature")
    assert roles_called(project) == ["router"]  # one call, never retried, and the triager never ran
    [asked] = store.decisions(ticket.id, "ask-or-proceed")
    assert (asked["decided_by"], asked["value"]) == ("default", "ask") and ticket.phase == "needs-input"


def test_needs_owner_mode_names_the_decision_and_its_inputs(project):
    gap = ASK_GAP.replace('fallback = "llm"', 'fallback = "needs-owner"')
    code, store, ticket, _ = run(project, {}, gap, title="Add feature")
    assert ticket.phase == "needs-owner" and roles_called(project) == []
    assert "JEV decision ask-or-proceed needs the owner" in ticket.note and '"body_chars": 58' in ticket.note


# ---------------------------------------------------------------- J11 replay, J12 report / explain / board


def test_replay_flags_changed_rules_and_report_and_explain_never_write_config(project, capsys):
    code, store, ticket, _ = run(
        project, {"router": ["VERDICT: ABSTAIN\n\nx"]}, ASK_GAP, title="Add feature", write=True
    )
    store.close()
    capsys.readouterr()  # drop the run's own output
    config = project / ".forge" / "config.toml"
    before = config.read_bytes()
    assert cli.main(["--project", str(project), "jev", "report", "--since", "30d"]) == 0
    report = capsys.readouterr().out
    pasted = tomllib.loads(report)["jev"]["decisions"]["ask-or-proceed"]
    assert pasted["rules"][-1]["id"].startswith("proposed.ask-or-proceed.") and pasted["rules"][-1]["then"] == "ask"
    assert cli.main(["--project", str(project), "jev", "explain", ticket.id, "--json"]) == 0
    explained = json.loads(capsys.readouterr().out)
    assert explained[0]["decision"] == "ask-or-proceed" and explained[0]["decided_by"] == "default"
    assert config.read_bytes() == before  # read-only
    # paste the proposal over the project's table: the same inputs are now decided by a rule
    start = report.index("[jev.decisions.ask-or-proceed]")
    end = report.index("[groups.routers]") if "[groups.routers]" in report else len(report)
    old_table = ASK_GAP[: ASK_GAP.index("[groups.routers]")]
    assert old_table in before.decode("utf-8")
    new_text = before.decode("utf-8").replace(old_table, "\n" + report[start:end])
    config.write_text(new_text, encoding="utf-8", newline="\n")
    assert cli.main(["--project", str(project), "jev", "replay", ticket.id]) == 0
    assert "differ from the current config" in capsys.readouterr().out  # the changed rules hash is flagged
    cfg = parse_config(project, new_text)
    with Store(project) as again:
        row = again.decisions(ticket.id, "ask-or-proceed")[0]
        assert engine.evaluate(engine.resolve(cfg)["ask-or-proceed"], row["inputs"]).decided_by == "rule"


def test_board_shows_route_budget_and_the_jev_panel(project):
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [GOOD]}, TEMPLATES)
    store.close()
    data = snapshot(project)
    card = next(t for lane in data["phases"] for t in lane["tickets"] if t["id"] == ticket.id)
    assert card["route"]["template"] == "lean" and card["route"]["upgraded"] is False
    assert card["budget"]["usd_limit"] == 2.0 and card["budget"]["attempts_limit"] == 20
    assert card["budget"]["attempts"] == 5 and card["budget"]["unpriced_attempts"] == 5
    assert all(d["by"] == "rule" for d in card["decisions"])
    rows = {row["decision"]: row for row in data["jev"]["windows"]["7d"]["decisions"]}
    assert rows["council-needed"]["rule_share"] == 1.0 and data["jev"]["windows"]["30d"]["needs_owner"] == 0

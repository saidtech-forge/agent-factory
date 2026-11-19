# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""J1-J6 through the orchestrator on the real core: a routed ticket runs with its route's groups, weights, panel and
signoff; the diffstat upgrade; budget meters and caps; the router classifier; `forge route`, `reroute`, `budget`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rt_harness import agent_calls, make_config, make_deps, moves
from rt_support import make_project

from agent_factory import cli, sources
from agent_factory.config import parse_config
from agent_factory.ext import jev
from agent_factory.orchestrator import EXIT_DONE, EXIT_WAITING, Orchestrator
from agent_factory.state import Store

GOOD = {"commit": {"path": "feature.txt", "content": "good"}}
DOCS_XS = "VERDICT: ACCEPT risk=low surfaces=none type=docs size=xs\n\nA docs fix."
GROUPS = """
[groups.coders]
members = [
  { name = "c-strong", runtime = "fake", tier = "heavy", cost_rank = 9 },
  { name = "c-cheap", runtime = "fake", tier = "light", cost_rank = 1 },
]
[groups.thinkers]
members = [
  { name = "t-cheap", runtime = "fake", tier = "light", cost_rank = 1 },
  { name = "t-strong", runtime = "fake", tier = "heavy", cost_rank = 9 },
]
[roles.triager]
group = "thinkers"
[council]
"""
TEMPLATES = """
[jev.templates.lean]
order = 20
trust_labels = true
match = { risk = ["low"], size = ["xs", "s"], type = ["docs", "chore"], surfaces = [] }
groups = { implementer = "coders", planner = "thinkers", signer = "thinkers", "reviewer-*" = "coders" }
weight = { implementer = "light", "reviewer-*" = "light" }
max_cycles = 2
budget = { usd = 1.00, attempts = 12 }
upgrade_if = { lines_changed = 300 }
upgrade_to = "standard"

[jev.templates.standard]
order = 10
match = { risk = ["low", "medium"] }
groups = { implementer = "coders", "reviewer-*" = "coders" }
panel_extra = ["reviewer-tests"]
budget = { usd = 2.00, attempts = 30 }
upgrade_if = { lines_changed = 800 }
upgrade_to = "critical"

[jev.templates.critical]
order = 0
match = { risk = ["high"] }
groups = { implementer = "coders", "reviewer-*" = "coders" }
panel_extra = ["reviewer-security", "reviewer-tests"]
signoff = "council"
weight = { implementer = "heavy", "reviewer-*" = "heavy" }
max_cycles = 3
budget = { usd = 3.00, attempts = 60 }
"""


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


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
        (project / ".forge" / "config.toml").write_text(text, encoding="utf-8")
    cfg = parse_config(project, text)
    deps = make_deps(3)
    store = store or deps.Store(project)
    ticket = store.create_ticket("adhoc", "1", title, "Please make feature.txt say good.")
    code = Orchestrator(cfg, deps, 1, None).run(once=False)
    return code, store, store.get(ticket.id), cfg


def selected(store: Store, ticket_id: str) -> list[tuple[str, str, str]]:
    return [
        (e["data"]["role"], e["data"]["weight"], e["data"]["member"]) for e in store.events(ticket_id, "group.selected")
    ]


# ---------------------------------------------------------------- J2/J3: a lean ticket end to end


def test_a_lean_ticket_runs_light_roles_on_the_cheapest_member_and_heavy_ones_on_the_strongest(project):
    scenario = {"triager": [DOCS_XS], "implementer": [GOOD]}
    code, store, ticket, _ = run(project, scenario, GROUPS + TEMPLATES)
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert selected(store, ticket.id) == [
        ("triager", "light", "t-cheap"),
        ("planner", "heavy", "t-strong"),
        ("implementer", "light", "c-cheap"),
        ("reviewer-correctness", "light", "c-cheap"),
        ("signer", "heavy", "t-strong"),
    ]
    route = store.last_event(ticket.id, "route.decided")["data"]
    assert (route["template"], route["source"]) == ("lean", "rules-specific")
    assert ticket.route["template"] == "lean" and ticket.max_cycles == 2
    assert ticket.budget == {"usd": 1.0, "attempts": 12}
    text = (Path(store.artifact_dir(ticket.id)) / "route.md").read_text(encoding="utf-8")
    assert text.startswith("VERDICT: ROUTE template=lean source=rules-specific\n")
    assert "Upgrade chain: lean -> standard -> critical" in text
    # recorded before use: the route exists before the ticket moves to plan
    kinds = [e["kind"] for e in store.events(ticket.id)]
    assert kinds.index("route.decided") < [i for i, e in enumerate(store.events(ticket.id)) if e["kind"] == "move"][0]


def test_without_a_jev_table_nothing_is_routed(project):
    code, store, ticket, _ = run(project, {"implementer": [GOOD]}, "")
    assert code == EXIT_DONE and ticket.phase == "landed" and ticket.route is None and ticket.budget is None
    assert store.events(ticket.id, "route.decided") == []


# ---------------------------------------------------------------- J4: upgrade at verify -> review


def big(lines: int) -> dict:
    content = "\n".join(f"line {n}" for n in range(lines - 1))
    return {"edit": {"path": "big.txt", "content": content}, "commit": {"path": "feature.txt", "content": "good"}}


def test_a_400_line_lean_ticket_gets_the_standard_panel(project):
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [big(400)]}, GROUPS + TEMPLATES)
    assert code == EXIT_DONE and ticket.phase == "landed"
    hops = [e["data"] for e in store.events(ticket.id, "route.upgraded")]
    assert [(h["from"], h["to"], h["threshold"]) for h in hops] == [("lean", "standard", "lines_changed")]
    panel = store.last_event(ticket.id, "review.panel")["data"]["results"]
    assert [row[0] for row in panel] == ["reviewer-correctness", "reviewer-tests"]
    assert ticket.budget == {"usd": 2.0, "attempts": 30} and ticket.max_cycles == 3


def test_a_900_line_lean_ticket_ends_on_critical_with_council_signoff(project):
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [big(900)]}, GROUPS + TEMPLATES)
    hops = [e["data"] for e in store.events(ticket.id, "route.upgraded")]
    assert [(h["from"], h["to"]) for h in hops] == [("lean", "standard"), ("standard", "critical")]
    assert all(h["value"] > 800 for h in hops)
    assert ticket.route["template"] == "critical" and ticket.route["effective"]["signoff"] == "council"
    assert ticket.budget == {"usd": 3.0, "attempts": 60} and ticket.max_cycles == 3
    panel = [row[0] for row in store.last_event(ticket.id, "review.panel")["data"]["results"]]
    assert panel == ["reviewer-correctness", "reviewer-tests", "reviewer-security"]  # joined along the hops
    reviewers = [s for s in selected(store, ticket.id) if s[0].startswith("reviewer-")]
    assert {(weight, member) for _, weight, member in reviewers} == {("heavy", "c-strong")}
    # the council is not built yet (P4.5-P4.6): council signoff fails closed toward the owner
    assert code == EXIT_WAITING and ticket.phase == "needs-owner" and "requires council signoff" in ticket.note
    assert not [c for c in agent_calls(project) if c["role"] == "signer"]


# ---------------------------------------------------------------- J5: budgets


def test_an_unpriced_ticket_stops_at_its_attempt_limit(project):
    extra = GROUPS + TEMPLATES.replace(
        "budget = { usd = 1.00, attempts = 12 }", "budget = { usd = 1.00, attempts = 3 }"
    )
    scenario = {"triager": [DOCS_XS], "implementer": ["not a verdict"]}
    code, store, ticket, _ = run(project, scenario, extra)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert ticket.note == "implementer: budget exhausted: 3 of 3 attempts"
    assert [a["cost_source"] for a in store.attempts(ticket.id)] == ["unpriced"] * 3  # no built-in guess
    blocked = store.last_event(ticket.id, "budget.blocked")["data"]
    assert blocked == {"role": "implementer", "scope": "ticket", "reason": "budget exhausted: 3 of 3 attempts"}


def test_the_ticket_usd_cap_sends_it_to_the_owner_with_the_spend(project):
    extra = "[jev]\n[budget]\nticket_usd = 2.5\nunknown_attempt_usd = 1.0\n"
    code, store, ticket, _ = run(project, {"implementer": [GOOD]}, extra, title="Add feature")
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert ticket.note == "reviewer-correctness: budget exhausted: $3.00 of $2.50"
    assert {a["cost_source"] for a in store.attempts(ticket.id)} == {"estimated"}


def test_forge_budget_add_then_retry_resumes(project, capsys):
    extra = "[jev]\n[budget]\nticket_usd = 2.5\nunknown_attempt_usd = 1.0\n"
    code, store, ticket, cfg = run(project, {"implementer": [GOOD]}, extra, title="Add feature", write=True)
    store.close()
    assert cli.main(["--project", str(project), "budget", ticket.id, "--add", "5"]) == 0
    assert "budget raised by $5.00 to $7.50" in capsys.readouterr().out
    assert cli.main(["--project", str(project), "budget", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["enforced"] is True and report["tickets"][0]["usd"] == 3.0
    assert cli.main(["--project", str(project), "retry", ticket.id]) == 0
    with Store(project) as again:
        assert again.last_event(ticket.id, "budget.raised")["data"]["added_usd"] == 5
        code = Orchestrator(cfg, make_deps(3), 1, None).run(once=False)
        assert code == EXIT_DONE and again.get(ticket.id).phase == "landed"


def test_a_run_cap_holds_every_ticket_where_it_is(project):
    extra = "[jev]\n[budget]\nrun_usd = 1.5\nunknown_attempt_usd = 1.0\n"
    code, store, ticket, _ = run(project, {"implementer": [GOOD]}, extra, title="Add feature")
    assert code == EXIT_WAITING and ticket.phase == "implement"
    assert "needs-owner" not in moves(store, ticket.id)
    assert store.last_event(ticket.id, "budget.blocked")["data"]["scope"] == "run"


def test_a_budget_hold_ends_a_waiting_run_instead_of_spinning(project):
    import threading

    cfg = parse_config(project, config_text(project, {}, "[jev]\n"))
    store = make_deps(3).Store(project)
    due = store.create_ticket("adhoc", "1", "Landing", "x")
    store.update(due.id, next_check_at="2000-01-01T00:00:00+00:00")  # due long ago: would wake at once
    runner = Orchestrator(cfg, make_deps(3), 1, None, wait_land=True)
    runner.held = "run budget exhausted: $25.00 of $25.00 this run"
    result: list[int] = []
    worker = threading.Thread(target=lambda: result.append(runner.run(once=False)), daemon=True)
    worker.start()
    worker.join(20)
    assert result == [EXIT_WAITING] and store.attempts(due.id) == []


def test_parallel_reviewers_are_admitted_one_at_a_time_against_the_attempt_limit(project):
    extra = GROUPS.replace("[council]\n", "") + (
        "[jev]\ndefault_template = 'wide'\n[jev.templates.wide]\norder = 1\n"
        "panel_extra = ['reviewer-tests', 'reviewer-security', 'reviewer-experience']\n"
        "budget = { attempts = 4 }\n"
    )
    code, store, ticket, _ = run(project, {"implementer": [GOOD]}, extra, title="Add feature")
    assert ticket.phase == "needs-owner" and "budget exhausted: 4 of 4 attempts" in ticket.note
    assert len(store.attempts(ticket.id)) == 4  # triage, plan, implement and exactly one of four reviewers
    blocked = [e["data"]["role"] for e in store.events(ticket.id, "budget.blocked")]
    assert len(blocked) == 3


def test_a_reviewer_violation_outranks_a_budget_hold(project):
    reviewers = ("reviewer-correctness", "reviewer-tests", "reviewer-security")
    scenario = {"implementer": [GOOD], **{r: [{"write": f"{r}.txt", "text": "VERDICT: PASS\n\nok"}] for r in reviewers}}
    extra = (
        "[budget]\nticket_usd = 10.0\nrun_usd = 3.3\nunknown_attempt_usd = 1.0\n"
        "[jev]\ndefault_template = 'wide'\n[jev.templates.wide]\norder = 1\n"
        "panel_extra = ['reviewer-tests', 'reviewer-security']\n"
    )
    code, store, ticket, _ = run(project, scenario, extra, title="Add feature")
    reviews = [a for a in store.attempts(ticket.id) if a["role"].startswith("reviewer-")]
    assert len(reviews) == 1 and reviews[0]["outcome"] == "violation"
    assert ticket.phase == "needs-owner" and "violation" in ticket.note
    assert code == EXIT_WAITING and store.events(ticket.id, "budget.blocked")


def test_reviews_passed_before_a_budget_hold_are_not_run_again(project):
    extra = GROUPS.replace("[council]\n", "") + (
        "[jev]\ndefault_template = 'wide'\n[jev.templates.wide]\norder = 1\n"
        "panel_extra = ['reviewer-tests', 'reviewer-security']\n"
        "[budget]\nrun_usd = 1.25\nunknown_attempt_usd = 0.25\nreserve_per_attempt_usd = 0.25\n"
    )
    code, store, ticket, cfg = run(project, {"implementer": [GOOD]}, extra, title="Add feature")
    assert code == EXIT_WAITING and ticket.phase == "review"  # two reviewers passed, the third was held
    first = [a["role"] for a in store.attempts(ticket.id) if a["role"].startswith("reviewer-")]
    assert len(first) == 2
    assert Orchestrator(cfg, make_deps(3), 1, None).run(once=False) == EXIT_DONE
    reviews = [a["role"] for a in store.attempts(ticket.id) if a["role"].startswith("reviewer-")]
    assert sorted(reviews) == ["reviewer-correctness", "reviewer-security", "reviewer-tests"]  # each exactly once
    assert store.get(ticket.id).phase == "landed"


WIDE_HELD = (
    "[jev]\ndefault_template = 'wide'\n[jev.templates.wide]\norder = 1\n"
    "panel_extra = ['reviewer-tests', 'reviewer-security']\n"
    "[jev.templates.strict]\norder = 0\npanel_extra = ['reviewer-tests', 'reviewer-security']\n"
    "[budget]\nrun_usd = 1.25\nunknown_attempt_usd = 0.25\nreserve_per_attempt_usd = 0.25\n"
)


def test_a_reroute_during_review_asks_every_reviewer_again(project):
    extra = GROUPS.replace("[council]\n", "") + WIDE_HELD
    code, store, ticket, cfg = run(project, {"implementer": [GOOD]}, extra, title="Add feature", write=True)
    assert ticket.phase == "review"  # two reviewers passed under `wide`, the third was held
    store.close()
    assert cli.main(["--project", str(project), "reroute", ticket.id, "--template", "strict"]) == 0
    roomy = parse_config(project, config_text(project, {}, extra.replace("run_usd = 1.25", "run_usd = 5")))
    with Store(project) as again:
        code = Orchestrator(roomy, make_deps(3), 1, None).run(once=False)
        current = again.get(ticket.id)
        assert code == EXIT_DONE, (current.phase, current.note)
        reviews = [a["role"] for a in again.attempts(ticket.id) if a["role"].startswith("reviewer-")]
        assert len(reviews) == 5  # the approvals given under `wide` are asked again under `strict`


def test_requested_changes_are_honoured_before_a_budget_hold(project, monkeypatch):
    cfg = parse_config(project, config_text(project, {}, "[jev]\n"))
    runner = Orchestrator(cfg, make_deps(3), 1, None)
    store = make_deps(3).Store(project)
    ticket = store.create_ticket("adhoc", "1", "Add feature", "Please make feature.txt say good.")
    for phase in ("plan", "implement", "verify", "review"):
        ticket = store.move(ticket.id, phase)
    verdicts = {"reviewer-correctness": ("ok", "CHANGES"), "reviewer-tests": ("budget-hold", "run budget exhausted")}
    monkeypatch.setattr(jev, "panel_for", lambda cfg, t: list(verdicts))
    monkeypatch.setattr(runner, "_review_one", lambda ticket_id, role, cycle: (role, *verdicts[role]))
    runner.step_review(store, ticket)
    current = store.get(ticket.id)
    assert current.phase == "implement" and "requested changes: reviewer-correctness" in current.note
    assert runner.held == "run budget exhausted"  # the hold still stops new attempts this run


def test_a_router_violation_is_not_swallowed(project):
    text = config_text(project, {"router": [{"write": "router-was-here.txt", "text": "VERDICT: ABSTAIN\n\nx"}]}, TIED)
    cfg = parse_config(project, text)
    deps = make_deps(3)
    store = deps.Store(project)
    ticket = store.create_ticket("adhoc", "1", "Something", "body")
    (project.parent / "fake-agent" / "scenario.json").write_text(
        json.dumps({"triager": [LOW], "router": [{"write": "router-was-here.txt", "text": "VERDICT: ABSTAIN\n\nx"}]}),
        encoding="utf-8",
    )
    Orchestrator(cfg, deps, 1, None).run(once=True)
    current = store.get(ticket.id)
    assert current.phase == "needs-owner" and current.route is None
    assert "router attempt failed (violation)" in current.note


def test_a_daily_cap_counts_earlier_runs(project):
    extra = "[jev]\n[budget]\ndaily_usd = 2.0\nunknown_attempt_usd = 1.0\n"
    store = make_deps(3).Store(project)
    earlier = store.create_ticket("adhoc", "0", "earlier", "x")
    attempt = store.start_attempt(earlier.id, "triager", "fake", None)
    store.finish_attempt(attempt, 0, "ok", None, cost_usd=1.9, cost_source="reported")
    code, store, ticket, _ = run(project, {"implementer": [GOOD]}, extra, title="Add feature", store=store)
    assert code == EXIT_WAITING and ticket.phase == "triage" and store.attempts(ticket.id) == []
    assert store.last_event(ticket.id, "budget.blocked")["data"]["reason"].startswith("daily budget exhausted: $1.90")


def test_interrupted_and_crashed_attempts_are_priced_like_attempts_without_usage(project, monkeypatch):
    from agent_factory import agent
    from agent_factory.ext import budget
    from agent_factory.runtimes.command import CommandRuntime

    extra = "[budget]\nticket_usd = 0.5\nunknown_attempt_usd = 0.5\nreserve_per_attempt_usd = 0.01\n"
    cfg = parse_config(project, config_text(project, {}, extra))
    with Store(project) as store:
        died, crashed = (store.create_ticket("adhoc", str(n), "t", "b") for n in (1, 2))
        store.start_attempt(died.id, "triager", "fake", None)  # left open by a runner that died
        orch = Orchestrator(cfg, make_deps(3), 1, None)
        orch.main_store = store
        orch.recover_interrupted()

        def crash(self, *args, **kwargs):
            raise OSError(32, "capture file still locked")

        monkeypatch.setattr(CommandRuntime, "run", crash)
        with pytest.raises(OSError):
            agent.run_role(cfg, store, crashed, "triager", 0)
        for ticket, outcome in ((died, "interrupted"), (crashed, "error")):
            (attempt,) = store.attempts(ticket.id)
            assert (attempt["outcome"], attempt["cost_usd"], attempt["cost_source"]) == (outcome, 0.5, "estimated")
            assert budget.preflight(cfg, store, ticket).reason == "budget exhausted: $0.50 of $0.50"


# ---------------------------------------------------------------- J6: classifier, forge route / reroute

TIED = """
[jev]
default_template = "a"
on_ambiguous = "classifier"
classifier = true
[jev.templates.a]
order = 10
match = { risk = ["low"] }
[jev.templates.b]
order = 20
match = { size = ["m"] }
"""
LOW = "VERDICT: ACCEPT risk=low surfaces=none\n\nOk."


def route_one(project: Path, router: str) -> tuple[Store, dict]:
    cfg = parse_config(project, config_text(project, {"router": [router]}, TIED))
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "Something", "body")
    return store, jev.decide_route(cfg, store, ticket, LOW)


def test_a_classifier_pick_inside_the_tie_is_used(project):
    store, route = route_one(project, "VERDICT: ROUTE template=b\n\nb fits better.")
    assert (route["template"], route["source"], route["tied"]) == ("b", "classifier", ["a", "b"])
    calls = [c["role"] for c in agent_calls(project)]
    assert calls == ["router"]


@pytest.mark.parametrize("answer", ["VERDICT: ROUTE template=zzz\n\nmine.", "VERDICT: ABSTAIN\n\nno idea.", "garbage"])
def test_a_classifier_pick_outside_the_tie_is_ignored(project, answer):
    store, route = route_one(project, answer)
    assert (route["template"], route["source"]) == ("a", "rules-strictest")
    assert [c["role"] for c in agent_calls(project)] == ["router"]  # one call, no retry
    assert store.last_event("T1", "route.classifier-ignored") is not None


def test_forge_route_and_reroute(project, capsys):
    scenario = {"triager": [DOCS_XS], "implementer": [GOOD]}
    code, store, ticket, cfg = run(project, scenario, GROUPS + TEMPLATES, write=True)
    waiting = store.create_ticket("adhoc", "2", "Another", "b")  # a ticket still in flight on the same route
    jev.save_route(cfg, store, waiting, ticket.route)
    store.close()
    assert cli.main(["--project", str(project), "route", ticket.id, "--explain"]) == 0
    out = capsys.readouterr().out
    assert "VERDICT: ROUTE template=lean source=rules-specific" in out and "lean" in out and "match" in out
    assert cli.main(["--project", str(project), "reroute", ticket.id, "--template", "critical"]) == 1
    assert "landed; a finished ticket cannot be rerouted" in capsys.readouterr().err
    ticket = waiting
    assert cli.main(["--project", str(project), "reroute", ticket.id, "--template", "critical"]) == 0
    assert "routed to critical (joined)" in capsys.readouterr().out
    # a looser template is refused without --force (exit 1), accepted with it
    assert cli.main(["--project", str(project), "reroute", ticket.id, "--template", "standard"]) == 1
    assert "refused: standard" in capsys.readouterr().err
    assert cli.main(["--project", str(project), "reroute", ticket.id, "--template", "standard", "--force"]) == 0
    with Store(project) as again:
        assert again.get(ticket.id).route["template"] == "standard"


def test_github_labels_are_recorded_and_feed_the_facts(project):
    class Feed:
        def open_issues(self, label):
            return [{"number": 4, "title": "Typo", "body": "b", "labels": [{"name": "size/XS"}, {"name": "docs"}]}]

    cfg = parse_config(project, '[sources.github]\nlabel = "forge"\n[jev.labels]\n"size/XS" = { size = "xs" }\n')
    with Store(project, max_cycles=3) as store:
        [ticket] = sources.sync_github(cfg, store, Feed())
        assert jev.source_labels(store, ticket.id) == ("docs", "size/XS")
        facts = jev.derive_facts(cfg, ticket, LOW, jev.source_labels(store, ticket.id))
        assert (facts.size, facts.sources["size"], facts.trusted_size) == ("xs", "label:size/XS", "m")

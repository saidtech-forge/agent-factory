# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""J8-J12 on a real Store without agents: the four semantics and tie rules, table validation and merging, decision
records, every decision point of the 6.9.1 inventory with its default rule, the report, explain and replay."""

from __future__ import annotations

import sqlite3
import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_factory.config import ConfigError, parse_config
from agent_factory.ext import engine, jev
from agent_factory.ext.engine import Outcome, evaluate
from agent_factory.ext.groups import Failure
from agent_factory.ext.settings import DecisionRule, DecisionTable, GroupPolicy
from agent_factory.state import Store


def table(semantics: str, rules: list[tuple[str, dict, object]], values=("a", "b", "c"), tie="strictest"):
    built = tuple(DecisionRule(rid, when, then) for rid, when, then in rules)
    default = () if semantics == "union" else values[-1]
    return DecisionTable("ask-or-proceed", "low", semantics, tuple(values), default, "llm", tie, False, built)


# ---------------------------------------------------------------- J8 semantics


def test_first_match_takes_the_first_rule_in_file_order():
    t = table("first-match", [("one", {"risk": ("low",)}, "c"), ("two", {}, "a")])
    assert evaluate(t, {"risk": "low"}) == Outcome("c", "one", "rule")
    assert evaluate(t, {"risk": "high"}) == Outcome("a", "two", "rule")
    assert evaluate(table("first-match", [("one", {"risk": ("low",)}, "c")]), {"risk": "high"}) is None


@pytest.mark.parametrize(
    ("tie", "expected"),
    [("strictest", Outcome("c", "y", "rule")), ("first", Outcome("b", "x", "rule")), ("fallback", None)],
)
def test_most_specific_and_its_tie_rules(tie, expected):
    rules = [("x", {"risk": ("low",), "size": ("xs",)}, "b"), ("y", {"risk": ("low",), "type": ("docs",)}, "c")]
    rules.append(("broad", {"risk": ("low",)}, "a"))
    t = table("most-specific", rules, tie=tie)
    assert evaluate(t, {"risk": "low", "size": "xs", "type": "docs"}) == expected
    assert evaluate(t, {"risk": "low", "size": "m", "type": "docs"}) == Outcome("c", "y", "rule")


def test_strictest_is_order_independent_and_reports_the_first_rule_with_that_value():
    rules = [("weak", {}, "a"), ("strict-1", {"risk": ("high",)}, "c"), ("strict-2", {"surfaces": ("data",)}, "c")]
    t = table("strictest", rules)
    assert evaluate(t, {"risk": "high", "surfaces": ["data"]}) == Outcome("c", "strict-1", "rule")
    reordered = table("strictest", list(reversed(rules)))
    assert evaluate(reordered, {"risk": "high", "surfaces": ["data"]}).value == "c"
    assert evaluate(t, {"risk": "low", "surfaces": []}) == Outcome("a", "weak", "rule")


def test_union_adds_every_matching_rule_and_none_adds_nothing():
    t = table("union", [("p", {"paths": ("**/*.sql",)}, ("b",)), ("q", {"paths": ("deploy/**",)}, ("a", "c"))])
    assert evaluate(t, {"paths": ["deploy/x.yml", "db/m.sql"]}) == Outcome(("a", "b", "c"), "p,q", "rule")
    assert evaluate(t, {"paths": ["README.md"]}) == Outcome((), "ask-or-proceed.none", "rule")


def test_numbers_globs_headings_and_missing_inputs():
    assert engine.holds({"body_chars": {"lt": 40}}, {"body_chars": 39})
    assert not engine.holds({"body_chars": {"lt": 40}}, {"body_chars": 40})
    assert engine.holds({"budget_used": {"ge": 0.5, "lt": 0.8}}, {"budget_used": 0.7})
    assert engine.holds({"paths": ("**/auth/**",)}, {"paths": ["src/app/auth/login.py"]})
    assert not engine.holds({"paths": ("**/auth/**",)}, {"paths": ["src/author.py"]})
    assert engine.holds({"template_missing": ("Acceptance criteria",)}, {"template_missing": ["acceptance CRITERIA"]})
    assert not engine.holds({"risk": ("low",)}, {})  # a missing input never holds
    assert engine.holds({}, {})


def test_text_rules_are_capped_per_decision():
    rules = [("t1", {"text_any": ("payments",)}, "c"), ("t2", {"text_any": ("invoice",)}, "b"), ("all", {}, "a")]
    t = table("strictest", rules)
    tokens = {"text_any": engine.tokens("Payments and INVOICE fixes")}
    assert evaluate(t, tokens, text_rules_max=1) == Outcome("c", "t1", "rule")
    assert evaluate(table("strictest", rules[1:]), tokens, text_rules_max=0).value == "a"


# ---------------------------------------------------------------- J8 tables, validation and merge


def test_builtin_tables_validate_and_end_in_catch_alls():
    tables = engine.builtin_tables()
    assert set(tables) == set(engine.TABLE_DRIVEN)
    for name, t in tables.items():
        if t.semantics != "union":
            assert any(not rule.when for rule in t.rules), name
    assert tables["failure-action"].rules[0].id == "failure.violation"
    assert all(t.fallback != "llm" for t in tables.values() if t.impact == "safety")


def test_short_forms_compile_into_tables(tmp_path):
    cfg = parse_config(tmp_path, '[jev.labels]\n"bug" = { type = "fix" }\n"tiny" = { size = "xs" }\n[council]\n')
    tables = engine.resolve(cfg)
    assert tables["ticket-type"].rules[0] == DecisionRule("type.label.bug", {"labels": ("bug",)}, "fix")
    assert tables["ticket-size"].rules[0].id == "size.label.tiny"
    ids = [rule.id for rule in tables["council-needed"].rules]
    assert {"council.trigger.risk-high", "council.trigger.surface-security", "council.trigger.split-at-limit"} <= set(
        ids
    )
    assert "council.appeal" in ids
    no_council = engine.resolve(parse_config(tmp_path, "[jev]\n"))
    assert "council.appeal" not in [rule.id for rule in no_council["council-needed"].rules]


SAFETY_ADD = """
[jev.decisions.council-needed]
semantics = "strictest"
values = ["signer", "council", "signer+council"]
default = "council"
fallback = "needs-owner"
[[jev.decisions.council-needed.rules]]
id = "council.vendor"
when = { paths = ["vendor/**"] }
then = "council"
"""


def test_project_rules_add_to_safety_tables_and_replace_low_impact_ones(tmp_path):
    cfg = parse_config(tmp_path, SAFETY_ADD)
    council = engine.resolve(cfg)["council-needed"]
    ids = [rule.id for rule in council.rules]
    assert ids[0] == "council.template-both" and ids[-1] == "council.vendor" and "council.none" in ids
    assert council.fallback == "needs-owner"
    low = parse_config(
        tmp_path,
        '[jev.decisions.ask-or-proceed]\nsemantics = "first-match"\nvalues = ["proceed", "ask"]\ndefault = "ask"\n'
        '[[jev.decisions.ask-or-proceed.rules]]\nid = "mine"\nwhen = {}\nthen = "proceed"\n',
    )
    assert [rule.id for rule in engine.resolve(low)["ask-or-proceed"].rules] == ["mine"]


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        (
            SAFETY_ADD.replace('id = "council.vendor"', 'id = "council.migration"'),
            "rule council.migration would change a built-in safety rule",
        ),
        (SAFETY_ADD.replace('semantics = "strictest"', 'semantics = "first-match"'), "semantics must stay strictest"),
        (
            '[jev.decisions.role-tier]\nsemantics = "first-match"\nvalues = ["light", "heavy"]\ndefault = "heavy"\n',
            "configured through [jev.weight]",
        ),
        (
            '[jev.decisions.failure-action]\nsemantics = "first-match"\nvalues = ["retry", "needs-owner"]\n'
            'default = "needs-owner"\n[[jev.decisions.failure-action.rules]]\nid = "r"\nwhen = {}\nthen = "retry"\n',
            "must start with a rule sending",
        ),
    ],
)
def test_inconsistent_tables_are_config_errors(tmp_path, text, fragment):
    with pytest.raises(ConfigError) as caught:
        parse_config(tmp_path, text)
    assert fragment in caught.value.message


def test_rules_sha_follows_the_rules(tmp_path):
    one = engine.snapshot_rules(parse_config(tmp_path, "[jev]\n"))[1]
    assert one == engine.snapshot_rules(parse_config(tmp_path, "[jev]\n"))[1]
    assert one != engine.snapshot_rules(parse_config(tmp_path, SAFETY_ADD))[1]
    rules, _ = engine.snapshot_rules(parse_config(tmp_path, SAFETY_ADD))
    assert engine.tables_json(engine.tables_from_json(rules)) == rules  # round-trips for replay


# ---------------------------------------------------------------- J9 the decision points


@pytest.fixture
def env(tmp_path):
    cfg = parse_config(tmp_path, "[jev]\n[sources.adhoc]\nrequired_headings = ['Acceptance criteria']\n")
    store = Store(tmp_path, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "Add a page", "x" * 50)
    yield cfg, store, ticket
    store.close()


def decide(env, decision, inputs):
    cfg, store, ticket = env
    return engine.decide(cfg, store, ticket, decision, inputs)


def test_every_decision_is_recorded_with_event_and_artifact_line(env):
    cfg, store, ticket = env
    out = decide(env, "ask-or-proceed", {"body_chars": 10, "template_missing": [], "labels": []})
    assert (out.value, out.rule_id, out.decided_by) == ("ask", "ask.short-body", "rule")
    [row] = store.decisions(ticket.id)
    assert (row["decision"], row["value"], row["rule_id"], row["decided_by"]) == (
        "ask-or-proceed",
        "ask",
        "ask.short-body",
        "rule",
    )
    assert row["rules_sha256"] == engine.snapshot_rules(cfg)[1] and row["inputs"]["body_chars"] == 10
    assert store.last_event(ticket.id, "jev.decided")["data"]["rule_id"] == "ask.short-body"
    line = (Path(store.artifact_dir(ticket.id)) / "decisions.md").read_text(encoding="utf-8").strip()
    assert line == f"- ask-or-proceed = ask (rule ask.short-body, by rule, rules {row['rules_sha256'][:8]})"


def test_ask_or_proceed_rows(env):
    cfg, store, ticket = env
    assert decide(env, "ask-or-proceed", {"body_chars": 39}).rule_id == "ask.short-body"
    inputs = engine.ask_inputs(cfg, store, ticket)
    assert inputs["template_missing"] == ["Acceptance criteria"]
    assert decide(env, "ask-or-proceed", inputs).rule_id == "ask.missing-ac"
    assert decide(env, "ask-or-proceed", {"body_chars": 80, "template_missing": []}).rule_id == "ask.proceed"
    answered = store.create_ticket("adhoc", "2", "t", "Body long enough to pass.\n\n## Acceptance criteria\n- it works")
    assert engine.ask_inputs(cfg, store, answered)["template_missing"] == []


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        ({"labels": ["bug"], "type": "docs"}, ("fix", "type.label.bug")),
        ({"labels": [], "type": "docs"}, ("docs", "type.docs")),
        ({"labels": [], "type": None}, ("feature", "type.default")),
    ],
)
def test_ticket_type_rows(tmp_path, inputs, expected):
    cfg = parse_config(tmp_path, '[jev.labels]\n"bug" = { type = "fix" }\n')
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        out = engine.decide(cfg, store, ticket, "ticket-type", inputs)
        assert (out.value, out.rule_id) == expected


def test_ticket_size_rows(env):
    assert decide(env, "ticket-size", {"labels": [], "size": "xl"}).value == "xl"
    assert decide(env, "ticket-size", {"labels": [], "size": None}).rule_id == "size.default"


def test_risk_bump_only_adds(env):
    cfg, store, ticket = env
    store.update(ticket.id, risk="low", surfaces=["ui"])
    out = decide(env, "risk-bump", {"paths": [".github/workflows/ci.yml", "db/migrations/001.sql"]})
    assert out.value == ("infra", "data", "risk-medium") and out.rule_id == "risk.infra,risk.data"
    bumped = engine.apply_risk_bump(store, ticket, out.value)
    assert (bumped.risk, bumped.surfaces) == ("medium", ["data", "infra", "ui"])
    later = decide(env, "risk-bump", {"paths": ["README.md"]})
    assert later.value == ("infra", "data", "risk-medium")  # monotone: a later cycle cannot drop a bump
    assert engine.apply_risk_bump(store, ticket, ()).risk == "medium"
    none = engine.evaluate(engine.resolve(cfg)["risk-bump"], {"paths": ["README.md"]})
    assert none.rule_id == "risk-bump.none" and none.value == ()


def test_review_panel_is_baseline_plus_extra_plus_path_rules(env):
    cfg, store, ticket = env
    store.update(ticket.id, risk="medium", surfaces=[])
    panel = engine.review_panel(cfg, store, ticket, ["web/App.tsx"])
    assert panel == ["reviewer-correctness", "reviewer-tests", "reviewer-experience"]
    assert engine.review_panel(cfg, store, ticket, ["README.md"]) == panel  # a reviewer once added stays


@pytest.mark.parametrize(
    ("paths", "rule"),
    [
        (["db/migrations/0002_users.py"], "council.migration"),
        (["src/billing/charge.py"], "council.money"),
        ([".github/workflows/ci.yml"], "council.protected"),
    ],
)
def test_council_needed_paths(env, paths, rule):
    cfg, store, ticket = env
    out = engine.council_needed(cfg, store, ticket, paths)
    assert (out.value, out.rule_id) == ("council", rule)


def test_council_needed_catch_all_template_appeal_and_monotone(tmp_path):
    cfg = parse_config(tmp_path, "[jev]\n[council]\n")
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.update(ticket.id, risk="low", surfaces=[])
        assert engine.council_needed(cfg, store, ticket, ["a.py"]).rule_id == "council.none"
        appeal = engine.council_needed(cfg, store, ticket, ["a.py"], signer_verdict="ESCALATE")
        assert (appeal.value, appeal.rule_id) == ("council", "council.appeal")
        again = engine.council_needed(cfg, store, ticket, ["a.py"])
        assert again.value == "council" and again.rule_id.startswith("previous:")  # never decreases
        other = store.create_ticket("adhoc", "2", "t", "b")
        store.update(other.id, route={"template": "x", "effective": {"signoff": "signer+council"}})
        assert engine.council_needed(cfg, store, other, []).rule_id == "council.template-both"


def test_text_any_rules_see_the_request_keywords(tmp_path):
    text_rule = '[[jev.decisions.council-needed.rules]]\nid = "council.payments"\nwhen = { text_any = ["payments"] }\n'
    cfg = parse_config(tmp_path, "[jev]\n[council]\n" + SAFETY_ADD + text_rule + 'then = "council"\n')
    with Store(tmp_path, max_cycles=3) as store:
        hit = store.create_ticket("adhoc", "1", "Fix rounding", "Refunds in the Payments module are off by a cent.")
        miss = store.create_ticket("adhoc", "2", "Fix rounding", "Refunds are off by a cent.")
        for ticket in (hit, miss):
            store.update(ticket.id, risk="low", surfaces=[])
        out = engine.council_needed(cfg, store, hit, ["a.py"])
        assert (out.value, out.rule_id) == ("council", "council.payments")
        assert "payments" in store.decisions(hit.id, "council-needed")[-1]["inputs"]["text_any"]  # replayable
        assert engine.council_needed(cfg, store, miss, ["a.py"]).rule_id == "council.none"
        assert engine.replay(cfg, store, hit.id)["differences"] == 0


def test_text_rules_max_is_frozen_for_replay(tmp_path):
    rules = "".join(
        f'[[jev.decisions.council-needed.rules]]\nid = "council.{word}"\nwhen = {{ text_any = ["{word}"] }}\n'
        f'then = "{then}"\n'
        for word, then in (("payments", "council"), ("refunds", "signer+council"))
    )
    text = "[jev]\n[council]\n" + SAFETY_ADD + rules
    cfg = parse_config(tmp_path, text)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Fix rounding", "Payments refunds are off by a cent.")
        store.update(ticket.id, risk="low", surfaces=[])
        assert engine.council_needed(cfg, store, ticket, ["a.py"]).value == "council"  # one keyword rule at most
        assert store.decisions(ticket.id, "council-needed")[-1]["inputs"]["text_rules_max"] == 1
        wider = parse_config(tmp_path, text.replace("[jev]\n", "[jev]\n[jev.engine]\ntext_rules_max = 2\n"))
        assert engine.replay(wider, store, ticket.id)["differences"] == 0  # replayed with the recorded limit


def test_risk_bump_rules_see_the_source_labels(tmp_path):
    label_rule = (
        '[jev.decisions.risk-bump]\nsemantics = "union"\nvalues = ["infra", "security", "data", "risk-medium",'
        ' "risk-high"]\ndefault = []\ntrust_labels = true\n[[jev.decisions.risk-bump.rules]]\n'
        'id = "risk.sensitive-label"\nwhen = { labels = ["sensitive"] }\nthen = ["security", "risk-high"]\n'
    )
    cfg = parse_config(tmp_path, "[jev]\n" + label_rule)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Tweak", "x")
        store.event(ticket.id, "source.labels", {"labels": ["sensitive"]})
        out = engine.decide(cfg, store, ticket, "risk-bump", {"paths": ["README.md"], "phase": "plan"})
        assert out.value == ("security", "risk-high") and "risk.sensitive-label" in out.rule_id
        assert store.decisions(ticket.id, "risk-bump")[-1]["inputs"]["labels"] == ["sensitive"]


def test_plan_paths_keep_leading_dots_and_feed_the_infra_bump(env):
    cfg, store, ticket = env
    plan = "Edit `.github/workflows/ci.yml` and ./src/app.py, then .forge/config.toml."
    paths = engine.plan_paths(plan)
    assert paths == [".forge/config.toml", ".github/workflows/ci.yml", "src/app.py"]
    out = decide(env, "risk-bump", {"paths": paths, "phase": "plan"})
    assert "risk.infra" in out.rule_id and "infra" in out.value


def test_any_missing_required_heading_asks(tmp_path):
    cfg = parse_config(tmp_path, "[jev]\n[sources.adhoc]\nrequired_headings = ['Expected behavior']\n")
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Fix the crash", "The app crashes when I open the settings page.")
        inputs = engine.ask_inputs(cfg, store, ticket)
        assert inputs["template_missing"] == ["Expected behavior"] and inputs["body_chars"] >= 40
        out = engine.decide(cfg, store, ticket, "ask-or-proceed", inputs)
        assert (out.value, out.rule_id) == ("ask", "ask.missing-heading")
    assert not engine.holds({"template_missing": ("*",)}, {"template_missing": []})


SIZE_S = """
[jev.decisions.ticket-size]
semantics = "first-match"
values = ["xs", "s", "m", "l", "xl"]
default = "l"
fallback = "strict-default"
[[jev.decisions.ticket-size.rules]]
id = "size.always-s"
when = {}
then = "s"
"""
XS_LABEL = '[jev.labels]\n"size/XS" = { size = "xs" }\n'


@pytest.mark.parametrize(
    ("config", "labels", "size", "trusted"),
    [
        (SIZE_S, [], "s", "s"),  # a project rule decides the trusted size too, not the triager's raw field
        (XS_LABEL, ["size/XS"], "xs", "m"),  # a label decides `size` only for trust_labels templates
    ],
)
def test_trusted_facts_follow_the_decision_tables_but_not_labels(tmp_path, config, labels, size, trusted):
    cfg = parse_config(tmp_path, "[jev]\n" + config)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Add a page", "x" * 50)
        if labels:
            store.event(ticket.id, "source.labels", {"labels": labels})
        facts = jev.decide_facts(cfg, store, ticket, "VERDICT: ACCEPT risk=low surfaces=none size=m\n\nok")
    assert (facts.size, facts.trusted_size) == (size, trusted)


def test_a_risk_bump_after_routing_reapplies_the_weight_floor(tmp_path):
    cfg = parse_config(tmp_path, "[jev]\n")
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "docs: x", "x")
        weights = {"implementer": "light", "signer": "light", "planner": "standard", "triager": "light"}
        store.update(ticket.id, risk="low", surfaces=[], route={"template": "lean", "effective": {"weights": weights}})
        low = store.get(ticket.id)
        assert [jev.task_weight(cfg, role, low) for role in weights] == ["light", "light", "standard", "light"]
        bumped = engine.apply_risk_bump(store, low, ("security", "risk-high"))
        assert [jev.task_weight(cfg, role, bumped) for role in weights] == ["standard", "heavy", "heavy", "light"]


@pytest.mark.parametrize(
    ("outcome", "failure_class", "attempt", "healthy", "used", "expected"),
    [
        ("violation", None, 1, 0, 0.0, ("needs-owner", "failure.violation")),
        ("infra", "rate_limit", 0, 1, 0.0, ("next-member", "failure.infra")),
        ("infra", "rate_limit", 0, 0, 0.0, ("wait", "failure.infra-wait")),
        ("infra", "auth", 0, 0, 0.0, ("needs-owner", "failure.escalate")),
        ("invalid", None, 1, 0, 0.0, ("retry", "failure.retry-once")),
        ("timeout", None, 1, 0, 0.0, ("retry", "failure.retry-once")),
        ("invalid", None, 2, 0, 0.0, ("needs-owner", "failure.escalate")),
        ("invalid", None, 1, 0, 0.85, ("needs-owner", "failure.escalate")),
    ],
)
def test_failure_action_rows(env, outcome, failure_class, attempt, healthy, used, expected):
    inputs = {"outcome": outcome, "attempt": attempt, "healthy_members": healthy, "budget_used": used}
    if failure_class:
        inputs["failure_class"] = failure_class
    out = decide(env, "failure-action", inputs)
    assert (out.value, out.rule_id) == expected


def test_failure_action_is_evaluated_afresh_after_a_wait(env):
    infra = {"outcome": "infra", "failure_class": "rate_limit", "attempt": 0, "budget_used": 0.0}
    assert decide(env, "failure-action", {**infra, "healthy_members": 0}).value == "wait"
    assert decide(env, "failure-action", {**infra, "healthy_members": 1}).value == "next-member"


def test_wait_backoff_doubles_and_caps(env):
    now = datetime(2026, 11, 19, tzinfo=UTC)
    policy = GroupPolicy(rate_limit_minutes=60, credit_hours=12)
    assert decide(env, "wait-backoff", {"failure_class": "rate_limit"}).value == "backoff"
    minutes = [
        (engine.backoff_until("backoff", Failure("rate_limit"), now, policy, n) - now) / timedelta(minutes=1)
        for n in (1, 2, 3, 4)
    ]
    assert minutes == [60, 120, 240, 240]
    parsed = engine.backoff_until("backoff", Failure("rate_limit", timedelta(minutes=7)), now, policy, 3)
    assert parsed - now == timedelta(minutes=7)
    assert decide(env, "wait-backoff", {"failure_class": "credit"}).value == "credit"
    assert engine.backoff_until("credit", Failure("credit"), now, policy, 1) - now == timedelta(hours=12)
    assert decide(env, "wait-backoff", {"failure_class": "unavailable"}).rule_id == "wait.default"
    assert engine.backoff_until("fixed", Failure("unavailable"), now, policy, 1) - now == timedelta(minutes=15)


# ---------------------------------------------------------------- J10 fallback modes without a model

NO_CATCH_ALL = """
[jev.decisions.ask-or-proceed]
semantics = "first-match"
values = ["proceed", "ask"]
default = "ask"
fallback = "{mode}"
[[jev.decisions.ask-or-proceed.rules]]
id = "ask.short-body"
when = {{ body_chars = {{ lt = 40 }} }}
then = "ask"
"""


def test_strict_default_and_needs_owner_modes(tmp_path):
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        strict = parse_config(tmp_path, NO_CATCH_ALL.format(mode="strict-default"))
        out = engine.decide(strict, store, ticket, "ask-or-proceed", {"body_chars": 99})
        assert (out.value, out.decided_by, out.rule_id) == ("ask", "default", None)
        owner = parse_config(tmp_path, NO_CATCH_ALL.format(mode="needs-owner"))
        with pytest.raises(engine.NeedsOwner) as caught:
            engine.decide(owner, store, ticket, "ask-or-proceed", {"body_chars": 99})
        assert "ask-or-proceed" in str(caught.value) and '"body_chars": 99' in str(caught.value)
        assert "allowed proceed, ask" in str(caught.value)
        assert store.decisions(ticket.id)[-1]["decided_by"] == "owner"


@pytest.mark.parametrize("decided_by", ["fallback", "default"])  # an unusable answer was paid for too
def test_llm_fallback_refused_over_the_cap_makes_no_call(tmp_path, monkeypatch, decided_by):
    from agent_factory import agent

    cfg = parse_config(tmp_path, NO_CATCH_ALL.format(mode="llm"))
    calls: list = []
    monkeypatch.setattr(agent, "run_role", lambda *a, **k: calls.append(a) or ("ok", "DECIDE"))
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.record_decision(
            ticket.id,
            cycle=0,
            phase="triage",
            decision="ask-or-proceed",
            value="proceed",
            rule_id=None,
            decided_by=decided_by,
            rules_sha256=None,
            inputs={},
            cost_usd=0.10,
        )
        out = engine.decide(cfg, store, ticket, "ask-or-proceed", {"body_chars": 99})
        assert (out.value, out.decided_by) == ("ask", "default") and "over the cap" in out.reason
        assert calls == []


def test_concurrent_fallbacks_are_admitted_one_at_a_time_under_the_daily_cap(tmp_path, monkeypatch):
    import threading
    import time

    from agent_factory import agent

    text = NO_CATCH_ALL.format(mode="llm") + "[jev.engine]\nfallback_daily_usd = 0.025\n"
    cfg = parse_config(tmp_path, text)
    calls: list[str] = []

    def router(cfg, store, ticket, role, step, **kwargs):
        calls.append(ticket.id)
        attempt = store.start_attempt(ticket.id, "router", "fake", None)
        time.sleep(0.3)  # both workers are inside their decision now
        store.finish_attempt(attempt, 0, "invalid", None, cost_usd=0.01, cost_source="reported")
        return "invalid", "no usable answer"

    monkeypatch.setattr(agent, "run_role", router)
    with Store(tmp_path, max_cycles=3) as store:
        tickets = [store.create_ticket("adhoc", str(n), "t", "b") for n in (1, 2, 3)]
        store.record_decision(
            tickets[0].id,
            cycle=0,
            phase="triage",
            decision="ask-or-proceed",
            value="ask",
            rule_id=None,
            decided_by="default",
            rules_sha256=None,
            inputs={},
            cost_usd=0.01,
        )
    start = threading.Barrier(2)
    reasons: list[str] = []

    def worker(ticket):
        with Store(tmp_path, max_cycles=3) as own:
            start.wait()
            reasons.append(engine.decide(cfg, own, ticket, "ask-or-proceed", {"body_chars": 99}).reason or "")

    threads = [threading.Thread(target=worker, args=(t,)) for t in tickets[1:]]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 1  # $0.01 spent + $0.01 estimate fits $0.025 once; the second sees the first's cost
    assert sum("over the cap" in reason for reason in reasons) == 1


@pytest.mark.parametrize("trust_labels", [False, True])
def test_ticket_level_inputs_are_filled_for_the_keys_a_table_tests(tmp_path, trust_labels):
    cfg = parse_config(tmp_path, "[jev]\n[budget]\nticket_usd = 2.0\n")
    rules = [("r", {"type": ("docs",), "risk": ("low",), "budget_used": {"ge": 0.5}, "cycle": {"ge": 0}}, "c")]
    t = replace(table("strictest", rules), trust_labels=trust_labels)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "docs: x", "x")
        facts = {"type": "docs", "trusted_type": "feature", "size": "s", "trusted_size": "m"}
        store.update(ticket.id, risk="low", surfaces=[], route={"template": "lean", "facts": facts})
        attempt = store.start_attempt(ticket.id, "implementer", "fake", None)
        store.finish_attempt(attempt, 0, "ok", None, cost_usd=1.0, cost_source="reported")
        inputs = engine.with_context(cfg, store, ticket, t, {"risk": "high"})
    assert inputs == {
        "risk": "high",  # a caller's value wins
        "type": "docs" if trust_labels else "feature",  # label/title-derived only where labels are trusted
        "budget_used": 0.5,
        "cycle": 0,
    }


def test_a_router_fallback_makes_one_call_even_after_an_infra_failure(tmp_path, monkeypatch):
    from agent_factory import agent
    from agent_factory.ext import groups

    text = NO_CATCH_ALL.format(mode="llm") + (
        '[groups.g]\nmembers = [{ name = "one", runtime = "claude" }, { name = "two", runtime = "claude" }]\n'
        '[roles.router]\ngroup = "g"\n'
    )
    cfg = parse_config(tmp_path, text)
    calls: list[str] = []

    def rate_limited(cfg, store, ticket, role, cycle, settings, member, used, classify, **kwargs):
        calls.append(member.name)
        attempt = store.start_attempt(ticket.id, role, "claude", None, member=member.name, group_name="g")
        store.finish_attempt(attempt, 1, "infra", None, cost_usd=0.0, cost_source="reported")
        return "infra", "claude failed: rate_limit", groups.Failure("rate_limit"), attempt

    monkeypatch.setattr(agent, "_attempt_slot", rate_limited)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        out = engine.decide(cfg, store, ticket, "ask-or-proceed", {"body_chars": 99})
    assert len(calls) == 1  # the next member is not tried: one paid call at most (6.9.4)
    assert (out.value, out.decided_by) == ("ask", "default") and "infra" in out.reason


def test_diff_size_rules_see_the_ticket_diffstat(tmp_path, monkeypatch):
    rule = (
        '[jev.decisions.review-panel]\nsemantics = "union"\nvalues = ["reviewer-correctness", "reviewer-tests",'
        ' "reviewer-security", "reviewer-experience"]\ndefault = []\n[[jev.decisions.review-panel.rules]]\n'
        'id = "panel.big-diff"\nwhen = { lines_changed = { gt = 500 }, files_changed = { ge = 3 } }\n'
        'then = ["reviewer-security"]\n'
    )
    cfg = parse_config(tmp_path, "[jev]\n" + rule)
    monkeypatch.setattr(jev, "diffstat", lambda cfg, ticket: jev.Diffstat(600, 3, ("a.py", "b.py", "c.py")))
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.update(ticket.id, risk="medium", surfaces=[])
        Path(ticket.worktree).mkdir(parents=True)  # the diff counts once the worktree exists
        assert "reviewer-security" in engine.review_panel(cfg, store, ticket, ["a.py"])
        recorded = store.decisions(ticket.id, "review-panel")[-1]["inputs"]
        assert (recorded["lines_changed"], recorded["files_changed"]) == (600, 3)  # replayable


def test_trusted_facts_keep_the_non_label_context(tmp_path):
    size_by_risk = SIZE_S.replace(
        'id = "size.always-s"\nwhen = {}', 'id = "size.medium-s"\nwhen = { risk = ["medium"] }'
    )
    cfg = parse_config(tmp_path, "[jev]\n" + size_by_risk.replace('default = "l"', 'default = "xl"'))
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Add a page", "x" * 50)
        store.event(ticket.id, "source.labels", {"labels": ["unrelated"]})
        facts = jev.decide_facts(cfg, store, ticket, "VERDICT: ACCEPT risk=medium surfaces=none\n\nok")
    assert (facts.size, facts.trusted_size) == ("s", "s")  # an unrelated label changes nothing


def test_protected_rules_glob_over_the_touched_paths(tmp_path):
    rule = (
        '[[jev.decisions.council-needed.rules]]\nid = "council.private"\nwhen = { protected = ["private/**"] }\n'
        'then = "council"\n'
    )
    cfg = parse_config(tmp_path, "[jev]\n[council]\n" + SAFETY_ADD + rule)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.update(ticket.id, risk="low", surfaces=[])
        out = engine.council_needed(cfg, store, ticket, ["private/credentials.py"])
        assert (out.value, out.rule_id) == ("council", "council.private")
        assert store.decisions(ticket.id, "council-needed")[-1]["inputs"]["protected"] == ["private/credentials.py"]


@pytest.mark.parametrize("answer", [("timeout", "no result within 60s"), ("invalid", "value=maybe is not one of")])
def test_llm_fallback_failures_give_the_strict_default_without_a_second_call(tmp_path, monkeypatch, answer):
    from agent_factory import agent

    cfg = parse_config(tmp_path, NO_CATCH_ALL.format(mode="llm"))
    calls: list = []
    monkeypatch.setattr(agent, "run_role", lambda *a, **k: calls.append(k) or answer)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        out = engine.decide(cfg, store, ticket, "ask-or-proceed", {"body_chars": 99})
    assert (out.value, out.decided_by) == ("ask", "default") and len(calls) == 1
    assert calls[0]["max_attempts"] == 1 and calls[0]["weight"] == "light"
    assert calls[0]["verdict_context"] == {"allowed": ["proceed", "ask"], "set_valued": False}
    assert calls[0]["skills"] == ()  # a decision call never runs skill search


def test_safety_decisions_never_reach_a_model(tmp_path, monkeypatch):
    from agent_factory import agent

    monkeypatch.setattr(agent, "run_role", lambda *a, **k: pytest.fail("a safety decision called a model"))
    text = (
        '[jev.decisions.failure-action]\nsemantics = "first-match"\nvalues = ["retry", "needs-owner"]\n'
        'default = "needs-owner"\n[[jev.decisions.failure-action.rules]]\nid = "failure.violation"\n'
        'when = { outcome = ["violation"] }\nthen = "needs-owner"\n'
    )
    cfg = parse_config(tmp_path, text)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        out = engine.decide(cfg, store, ticket, "failure-action", {"outcome": "invalid", "attempt": 1})
    assert (out.value, out.decided_by) == ("needs-owner", "default")


# ---------------------------------------------------------------- J11 replay, J12 report and explain


def test_replay_reproduces_rule_decisions_and_flags_changes(env, tmp_path):
    cfg, store, ticket = env
    decide(env, "ask-or-proceed", {"body_chars": 80, "template_missing": []})
    decide(env, "council-needed", {"risk": "low", "surfaces": [], "paths": ["src/billing/x.py"], "signoff": "signer"})
    engine.record_only(store, ticket, "member", "m1", "member.cheapest", {"group": "g"})
    result = engine.replay(cfg, store, ticket.id)
    assert [row["status"] for row in result["decisions"]] == ["same", "same", "recorded"]
    assert result["differences"] == 0 and result["rules_changed"] == []
    changed = parse_config(tmp_path, SAFETY_ADD)
    assert engine.replay(changed, store, ticket.id)["rules_changed"]  # flagged, yet replayed with the old rules
    assert engine.replay(changed, store, ticket.id)["differences"] == 0
    with sqlite3.connect(store.db_path) as db:  # tamper with the record behind the store's back
        db.execute("UPDATE jev_decisions SET value = 'signer' WHERE decision = 'council-needed'")
    assert engine.replay(cfg, store, ticket.id)["differences"] == 1


def test_report_proposes_rules_that_turn_the_inputs_into_rule_decisions(tmp_path):
    text = NO_CATCH_ALL.format(mode="strict-default")
    config = tmp_path / ".forge" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(text, encoding="utf-8")
    cfg = parse_config(tmp_path, text)
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        for size in (60, 80, 120):
            engine.decide(cfg, store, ticket, "ask-or-proceed", {"body_chars": size, "labels": ["question"]})
        items = engine.proposals(cfg, store, 30)
        assert [(i["decision"], i["count"], i["values"]) for i in items] == [("ask-or-proceed", 3, {"ask": 3})]
        proposal = engine.report_toml(cfg, items, 30)
        parsed = tomllib.loads(proposal)["jev"]["decisions"]["ask-or-proceed"]
        assert parsed["trust_labels"] is True  # the proposed rule matches on labels (6.9.2)
        assert parsed["rules"][-1]["when"] == {"labels": ["question"], "body_chars": {"ge": 60, "le": 120}}
        pasted = parse_config(tmp_path, proposal)  # replaces the project's table
        replayed = [
            engine.evaluate(engine.resolve(pasted)["ask-or-proceed"], row["inputs"]) for row in store.decisions()
        ]
        assert all(out is not None and out.decided_by == "rule" for out in replayed)
        explained = engine.explain(cfg, store, ticket.id)
        assert explained[0]["decided_by"] == "default" and explained[0]["matching_rules"] == []
        again = engine.proposals(pasted, store, 30)  # the same undecided rows, after the owner adopted the rule
        assert again == []  # already represented in the configured rules: not proposed twice
        assert engine.report_toml(pasted, again, 30) == ""
        parse_config(tmp_path, engine.report_toml(pasted, items, 30))  # stale proposals: no duplicate rule id
    assert config.read_text(encoding="utf-8") == text  # report and explain never write config


def test_board_json_has_route_budget_and_jev_panel(tmp_path):
    from agent_factory.board import snapshot

    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.update(
            ticket.id,
            route={"template": "lean", "source": "rules", "upgrades": [{"from": "lean", "to": "standard",
                   "threshold": "lines_changed"}], "effective": {"signoff": "signer"}},
            budget={"usd": 1.0, "attempts": 12},
        )  # fmt: skip
        attempt = store.start_attempt(ticket.id, "triager", "fake", None)
        store.finish_attempt(attempt, 0, "ok", None, cost_usd=0.4, cost_source="estimated")
        for by, cost in (("rule", None), ("rule", None), ("fallback", 0.03), ("default", None), ("owner", None)):
            store.record_decision(
                ticket.id, cycle=0, phase="triage", decision="ask-or-proceed", value="ask", rule_id=None,
                decided_by=by, rules_sha256=None, inputs={}, cost_usd=cost,
            )  # fmt: skip
    data = snapshot(tmp_path)
    card = next(t for lane in data["phases"] for t in lane["tickets"])
    assert card["route"] == {
        "template": "lean",
        "source": "rules",
        "upgraded": True,
        "upgrades": ["lean -> standard (lines_changed)"],
        "signoff": "signer",
    }
    assert card["budget"] == {
        "usd": 0.4,
        "usd_limit": 1.0,
        "attempts": 1,
        "attempts_limit": 12,
        "estimated_usd": 0.4,
        "unpriced_attempts": 0,
    }
    assert [d["by"] for d in card["decisions"]] == ["rule", "rule", "fallback", "default", "owner"]
    [row] = data["jev"]["windows"]["7d"]["decisions"]
    assert (row["total"], row["rule_share"], row["fallback_share"], row["default_share"]) == (5, 0.4, 0.2, 0.2)
    assert row["needs_owner"] == 1 and row["fallback_cost_usd"] == 0.03
    assert data["jev"]["windows"]["30d"]["needs_owner"] == 1


def test_since_parsing():
    assert engine._since_days("30d") == 30 and engine._since_days("7") == 7
    with pytest.raises(ValueError):
        engine._since_days("a month")


def test_skill_selection_is_recorded_as_a_decision(tmp_path):
    from types import SimpleNamespace

    from agent_factory import agent

    chosen = (SimpleNamespace(name="security-review", score=9), SimpleNamespace(name="tdd", score=4))
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        rules = ("deterministic", "deterministic (skill-ranker answer invalid)", "skill-ranker re-rank")
        for rule in rules:
            ranking = SimpleNamespace(rule=rule, excluded=(("old", "below min_score"),))
            selection = SimpleNamespace(ranking=ranking, chosen=chosen, dropped=())
            agent._record_skills(store, ticket, "reviewer-security", 1, None, selection)
        rows = store.decisions(ticket.id, "skills")
    assert [(r["value"], r["rule_id"], r["decided_by"]) for r in rows] == [
        ("security-review,tdd", "skills.deterministic", "rule"),
        ("security-review,tdd", None, "default"),
        ("security-review,tdd", None, "fallback"),  # the skill-ranker's model (S5, off by default)
    ]
    assert rows[0]["inputs"]["scores"] == {"security-review": 9, "tdd": 4}

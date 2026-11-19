# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""J1-J6 as pure functions: facts and their precedence, the template matcher, task weights and their floor, the
route snapshot, the diffstat upgrade and its join, cost normalisation and limits, and the owner override."""

from __future__ import annotations

import dataclasses
import itertools
import random
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_factory import roles
from agent_factory.config import ConfigError, parse_config
from agent_factory.ext import budget, jev
from agent_factory.ext.jev import Diffstat, Facts
from agent_factory.state import Store

DESIGN = Path(__file__).resolve().parents[2] / "docs" / "design" / "council-skills-groups-jev.md"
GROUPS = """\
[groups.coders]
members = [
  { name = "strong", runtime = "claude", model = "opus", tier = "heavy", cost_rank = 5 },
  { name = "cheap", runtime = "claude", model = "haiku", tier = "light", cost_rank = 0 },
]
[groups.reviewers]
members = [{ name = "rev", runtime = "claude", model = "sonnet" }]
[groups.signers]
members = [{ name = "sig", runtime = "codex", model = "m", provider = "openai", tier = "heavy" }]
[council]
"""


def design_jev_example() -> str:
    """The complete 6.3 example (`[jev]`, `[jev.labels]`, `[jev.weight]` and the three templates)."""
    blocks = re.findall(r"```toml\n(.*?)```", DESIGN.read_text(encoding="utf-8"), re.S)
    return next(block for block in blocks if "[jev.templates.lean]" in block)


@pytest.fixture
def cfg(tmp_path):
    return parse_config(tmp_path, GROUPS + design_jev_example())


def accept(risk="low", surfaces="none", **extra) -> str:
    fields = "".join(f" {key}={value}" for key, value in extra.items())
    return f"VERDICT: ACCEPT risk={risk} surfaces={surfaces}{fields}\n\nOk."


def ticket(title="Update the guide", **fields):
    return SimpleNamespace(id="T1", title=title, risk=None, surfaces=[], route=None, budget=None, **fields)


def facts(risk="low", surfaces=(), type_="feature", size="m", trusted_type=None, trusted_size=None) -> Facts:
    return Facts(
        risk=risk,
        surfaces=tuple(surfaces),
        type=type_,
        size=size,
        trusted_type=trusted_type or type_,
        trusted_size=trusted_size or size,
    )


# ---------------------------------------------------------------- J1 facts


def test_the_triager_may_add_type_and_size_and_nothing_else():
    assert roles.validate_artifact("triager", accept(type="docs", size="xs")) == (True, "ACCEPT")
    assert roles.validate_artifact("triager", accept(size="l")) == (True, "ACCEPT")
    assert roles.triage_extras(accept(type="docs", size="xs")) == {"type": "docs", "size": "xs"}
    assert roles.validate_artifact("triager", accept(type="poem"))[1].startswith("type must be one of")
    assert roles.validate_artifact("triager", accept(size="huge"))[1].startswith("size must be one of")
    ok, reason = roles.validate_artifact("triager", accept(colour="red"))
    assert not ok and "optionally type=" in reason
    assert not roles.validate_artifact("triager", "VERDICT: ACCEPT risk=low type=docs\n\nOk.")[0]


@pytest.mark.parametrize(
    ("title", "labels", "triage", "expected"),
    [
        # label mapping beats the title prefix, which beats the triager, which beats the default
        ("fix: typo", ("documentation",), accept(type="refactor"), ("docs", "label:documentation")),
        ("fix: typo", (), accept(type="refactor"), ("fix", "title")),
        ("Fix the typo", (), accept(type="refactor"), ("refactor", "triager")),
        ("Fix the typo", (), accept(), ("feature", "default")),
        ("feat(api)!: new route", ("unmapped",), accept(), ("feature", "title")),
        ("docs: guide", ("type/bug", "documentation"), accept(), ("fix", "label:type/bug")),  # config order
    ],
)
def test_type_precedence(cfg, title, labels, triage, expected):
    found = jev.derive_facts(cfg, ticket(title), triage, labels)
    assert (found.type, found.sources["type"]) == expected


@pytest.mark.parametrize(
    ("labels", "triage", "expected"),
    [
        (("size/XS",), accept(size="l"), ("xs", "label:size/XS")),
        ((), accept(size="l"), ("l", "triager")),
        ((), accept(), ("m", "default")),
    ],
)
def test_size_precedence(cfg, labels, triage, expected):
    found = jev.derive_facts(cfg, ticket(), triage, labels)
    assert (found.size, found.sources["size"]) == expected


def test_labels_never_set_or_lower_risk(cfg, tmp_path):
    with pytest.raises(ConfigError, match="unknown key"):
        parse_config(tmp_path, '[jev.labels]\n"low-risk" = { risk = "low" }\n')
    found = jev.derive_facts(cfg, ticket("docs: x"), accept(risk="high", surfaces="security"), ("size/XS",))
    assert (found.risk, found.surfaces) == ("high", ("security",))
    assert found.sources["risk"] == "triager"


def test_label_and_prefix_facts_are_seen_only_by_trust_labels_templates(cfg):
    found = jev.derive_facts(cfg, ticket("docs: guide"), accept(), ("size/XS",))
    assert found.view(True)["type"] == "docs" and found.view(True)["size"] == "xs"
    assert found.view(False)["type"] == "feature" and found.view(False)["size"] == "m"
    # `lean` trusts labels, so a requester's docs + size/XS selects it; without trust it would not match
    assert jev.choose_template(cfg.jev, found).template == "lean"
    untrusted = dataclasses.replace(cfg.jev.templates["lean"], trust_labels=False)
    assert not jev.template_matches(untrusted, found.view(untrusted.trust_labels))


# ---------------------------------------------------------------- J2 matcher and weights


def test_the_complete_6_3_example_validates(cfg):
    assert list(cfg.jev.templates) == ["lean", "standard", "critical"]
    assert cfg.jev.weight["planner"] == "heavy" and cfg.jev.weight["reviewer-*"] == "standard"
    orders = {name: t.order for name, t in cfg.jev.templates.items()}
    for template in cfg.jev.templates.values():
        if template.upgrade_to:
            assert orders[template.upgrade_to] < template.order


@pytest.mark.parametrize(
    "where", ["[jev.weight]\ntriage = 'light'\n", "[jev.templates.a]\norder = 1\nweight = { triage = 'light' }\n"]
)
def test_an_unknown_weight_key_is_a_config_error(tmp_path, where):
    with pytest.raises(ConfigError, match="unknown role 'triage'"):
        parse_config(tmp_path, where)


def test_worked_examples_of_6_4_with_weights(cfg):
    lean = jev.choose_template(cfg.jev, facts("low", (), "docs", "xs"))
    assert (lean.template, lean.source, lean.candidates) == ("lean", "rules-specific", ("standard", "lean"))
    snap = jev.build_snapshot(SimpleNamespace(jev=cfg.jev), lean, facts("low", (), "docs", "xs"))
    weights = snap["effective"]["weights"]
    assert {r: weights[r] for r in ("triager", "implementer", "reviewer-correctness", "planner", "signer")} == {
        "triager": "light",
        "implementer": "light",
        "reviewer-correctness": "light",
        "planner": "heavy",
        "signer": "heavy",
    }
    medium_security = jev.choose_template(cfg.jev, facts("medium", ("security",)))
    assert (medium_security.template, medium_security.source) == ("critical", "rules-strictest")
    assert "safety override" in medium_security.reason
    high = jev.choose_template(cfg.jev, facts("high"))
    assert (high.template, high.source) == ("critical", "rules")
    critical = jev.build_snapshot(SimpleNamespace(jev=cfg.jev), high, facts("high"))["effective"]["weights"]
    assert all(critical[r] == "heavy" for r in ("planner", "implementer", "reviewer-tests", "council"))
    assert all(critical[r] == "light" for r in ("triager", "router", "skill-ranker"))


def test_one_none_and_many_matches(tmp_path):
    text = (
        "[jev]\ndefault_template = 'base'\n"
        "[jev.templates.base]\norder = 50\nmatch = { risk = ['medium'] }\n"
        "[jev.templates.a]\norder = 10\nmatch = { risk = ['low'], type = ['docs'] }\n"
        "[jev.templates.b]\norder = 20\nmatch = { risk = ['low'], size = ['xs'] }\n"
    )
    config = parse_config(tmp_path, text).jev
    assert jev.choose_template(config, facts("high")).source == "default"
    assert jev.choose_template(config, facts("high")).template == "base"
    single = jev.choose_template(config, facts("medium"))
    assert (single.template, single.source) == ("base", "rules")
    tie = jev.choose_template(config, facts("low", (), "docs", "xs"))
    assert (tie.template, tie.source, tie.tied) == ("a", "rules-strictest", ("a", "b"))


def test_no_templates_means_a_pass_through_route(tmp_path):
    config = parse_config(tmp_path, "[jev]\n")
    choice = jev.choose_template(config.jev, facts())
    snap = jev.build_snapshot(config, choice, facts())
    assert (snap["template"], snap["source"]) == ("standard", "default")
    assert snap["effective"]["signoff"] == "signer" and snap["effective"]["panel_extra"] == []


SURFACE_SETS = [tuple(c) for n in range(5) for c in itertools.combinations(("ui", "security", "data", "infra"), n)]


def test_the_high_risk_floor_holds_for_every_template(cfg):
    for name, template in cfg.jev.templates.items():
        for risk, surfaces in [("high", ()), ("low", ("security",)), ("medium", ("security", "ui"))]:
            weights = jev.template_entry(cfg.jev, template, facts(risk, surfaces))["weights"]
            for role, weight in weights.items():
                if role in jev.OUTSIDE_ROUTE:
                    continue
                assert weight != "light", (name, role)
                if role in ("planner", "signer", "council"):
                    assert weight == "heavy", (name, role)


def test_property_the_panel_always_contains_the_baseline(cfg):
    for risk, surfaces in itertools.product(("low", "medium", "high"), SURFACE_SETS):
        base = SimpleNamespace(risk=risk, surfaces=list(surfaces), route=None)
        baseline = roles.panel_for(cfg, base)
        for name in cfg.jev.templates:
            snap = jev.build_snapshot(cfg, jev.Choice(name, "rules"), facts(risk, surfaces))
            routed = SimpleNamespace(risk=risk, surfaces=list(surfaces), route=snap)
            assert set(baseline) <= set(jev.panel_for(cfg, routed))


def test_editing_or_removing_templates_after_routing_changes_nothing_in_flight(cfg, tmp_path):
    snap = jev.build_snapshot(cfg, jev.Choice("critical", "rules"), facts("high"))
    routed = SimpleNamespace(risk="high", surfaces=[], route=snap)
    before = (jev.panel_for(cfg, routed), jev.signoff_mode(routed), jev.task_weight(cfg, "implementer", routed))
    edited = parse_config(
        tmp_path,
        GROUPS
        + "[jev]\ndefault_template = 'critical'\n"
        + "[jev.templates.critical]\norder = 0\nmatch = { risk = ['high'] }\nsignoff = 'signer'\n",
    )
    assert (
        jev.panel_for(edited, routed),
        jev.signoff_mode(routed),
        jev.task_weight(edited, "implementer", routed),
    ) == (before)
    assert before == (["reviewer-correctness", "reviewer-tests", "reviewer-security"], "council", "heavy")
    lean = jev.build_snapshot(cfg, jev.Choice("lean", "rules"), facts("low", (), "docs", "xs"))
    assert list(lean["templates"]) == ["lean", "standard", "critical"]  # the whole upgrade chain is frozen
    removed = parse_config(tmp_path, GROUPS + "[jev]\n")
    current, effective, hops = jev.upgrade_hops(lean, Diffstat(900, 3, ("a.py",)))
    assert current == "critical" and len(hops) == 2 and not removed.jev.templates


def test_a_group_removed_after_routing_is_named(cfg, tmp_path):
    snap = jev.build_snapshot(cfg, jev.Choice("lean", "rules"), facts("low", (), "docs", "xs"))
    routed = SimpleNamespace(risk="low", surfaces=[], route=snap)
    assert jev.route_group(cfg, routed, "implementer").name == "coders"
    without = parse_config(tmp_path, "[groups.other]\nmembers = [{ name = 'o', runtime = 'claude' }]\n")
    with pytest.raises(jev.MissingGroup, match="coders"):
        jev.route_group(without, routed, "implementer")


# ---------------------------------------------------------------- J4 upgrade and join


def test_upgrade_examples_of_6_4(cfg):
    lean = jev.build_snapshot(cfg, jev.Choice("lean", "rules"), facts("low", (), "docs", "xs"))
    current, effective, hops = jev.upgrade_hops(lean, Diffstat(400, 3, ("src/app.py",)))
    assert current == "standard" and [h["threshold"] for h in hops] == ["lines_changed"]
    current, effective, hops = jev.upgrade_hops(lean, Diffstat(900, 3, ("src/app.py",)))
    assert current == "critical" and [(h["from"], h["to"]) for h in hops] == [
        ("lean", "standard"),
        ("standard", "critical"),
    ]
    assert effective["signoff"] == "council"
    assert effective["panel_extra"] == ["reviewer-security", "reviewer-tests"]
    assert effective["budget"] == {"usd": 3.0, "attempts": 60}
    assert effective["weights"]["implementer"] == "heavy"
    current, _, hops = jev.upgrade_hops(lean, Diffstat(10, 1, ("src/x/auth/login.py",)))
    assert current == "standard" and hops[0] == {
        "from": "lean",
        "to": "standard",
        "threshold": "paths",
        "value": "src/x/auth/login.py",
    }
    assert jev.upgrade_hops(lean, Diffstat(300, 15, ("docs/a.md",)))[2] == []  # thresholds are strict


def test_join_keeps_both_approvals_and_reviewers_when_upgrading_to_a_looser_shaped_template(tmp_path):
    text = (
        GROUPS
        + "[jev]\ndefault_template = 'plain'\n"
        + "[jev.templates.custom]\norder = 20\nsignoff = 'signer+council'\npanel_extra = ['reviewer-security']\n"
        "upgrade_if = { lines_changed = 10 }\nupgrade_to = 'plain'\n"
        "[jev.templates.plain]\norder = 10\nsignoff = 'signer'\nweight = { implementer = 'light' }\n"
    )
    config = parse_config(tmp_path, text)
    snap = jev.build_snapshot(config, jev.Choice("custom", "rules"), facts())
    current, effective, _ = jev.upgrade_hops(snap, Diffstat(50, 1, ("a",)))
    assert current == "plain"
    assert effective["signoff"] == "signer+council" and effective["panel_extra"] == ["reviewer-security"]
    assert effective["weights"]["implementer"] == "standard"  # light in plain, standard before: never lowered


def random_config(seed: int) -> str:
    rng = random.Random(seed)
    count = rng.randint(1, 6)
    orders = rng.sample(range(100), count)
    lines = ["[jev]", "default_template = 't0'"]
    for index, order in enumerate(orders):
        lines += [f"[jev.templates.t{index}]", f"order = {order}"]
        lines.append(f"signoff = {rng.choice(['signer', 'council', 'signer+council'])!r}")
        lines.append(f"panel_extra = {rng.sample(list(roles.REVIEWERS), rng.randint(0, 2))!r}")
        lines.append(f"weight = {{ implementer = {rng.choice(['light', 'standard', 'heavy'])!r} }}")
        stricter = [i for i, o in enumerate(orders) if o < order]
        if stricter:
            lines.append(f"upgrade_if = {{ lines_changed = {rng.randint(0, 50)} }}")
            lines.append(f"upgrade_to = 't{rng.choice(stricter)}'")
    return GROUPS + "\n".join(lines) + "\n"


@pytest.mark.parametrize("seed", range(40))
def test_property_upgrades_stop_within_the_bound_and_never_lower_scrutiny(tmp_path, seed):
    config = parse_config(tmp_path, random_config(seed))
    for name in config.jev.templates:
        snap = jev.build_snapshot(config, jev.Choice(name, "rules"), facts())
        current, effective, hops = jev.upgrade_hops(snap, Diffstat(1000, 50, ("x",)))
        assert len(hops) <= len(config.jev.templates) - 1
        start = snap["effective"]
        assert set(start["panel_extra"]) <= set(effective["panel_extra"])
        assert jev.SIGNOFF_RANK[effective["signoff"]] >= jev.SIGNOFF_RANK[start["signoff"]]
        for role, weight in start["weights"].items():
            assert jev.TIER_RANK[effective["weights"][role]] >= jev.TIER_RANK[weight]
        orders = [config.jev.templates[h["to"]].order for h in hops]
        assert orders == sorted(orders, reverse=True)  # every hop goes stricter: no downgrade path


def test_diffstat_reads_verbatim_paths(tmp_path):
    import subprocess

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    names = ["src/auth/café.py", "docs/a b.md", "docs/ünï.md"]  # git quotes non-ASCII paths without -z
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("one\ntwo\n", encoding="utf-8")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "change")
    stat = jev.diffstat(SimpleNamespace(base_branch="main"), SimpleNamespace(worktree=str(tmp_path)))
    assert (stat.lines, stat.files, sorted(stat.paths)) == (6, 3, sorted(names))
    entry = {"upgrade_if": {"paths": ["src/**/auth/**"]}, "upgrade_to": "critical"}
    assert jev.exceeded(entry, stat) == ("paths", "src/auth/café.py")


def test_inherited_limits_are_frozen_in_the_snapshot(tmp_path):
    text = "[jev]\ndefault_template = 'a'\n[jev.templates.a]\norder = 5\nupgrade_if = { lines_changed = 1 }\n"
    text += "upgrade_to = 'b'\n[jev.templates.b]\norder = 1\n"
    before = parse_config(tmp_path, text)
    snap = jev.build_snapshot(before, jev.Choice("a", "rules"), facts())
    assert (
        snap["templates"]["b"]["budget"] == {"usd": 3.0, "attempts": 60} and snap["templates"]["b"]["max_cycles"] == 3
    )
    edited = parse_config(
        tmp_path, "[defaults]\nmax_cycles = 1\n[budget]\nticket_usd = 0.5\nticket_attempts = 5\n" + text
    )
    _, effective, hops = jev.upgrade_hops(snap, Diffstat(5, 1, ("x",)))
    assert hops and jev.ticket_fields(edited, SimpleNamespace(budget=None), effective) == {
        "budget": {"usd": 3.0, "attempts": 60},
        "max_cycles": 3,
    }


# ---------------------------------------------------------------- J5 cost and limits


def test_budget_defaults_and_overrides(tmp_path):
    defaults = parse_config(tmp_path, "").budget
    assert (defaults.ticket_usd, defaults.run_usd, defaults.daily_usd) == (3.0, 25.0, 50.0)
    assert not budget.enforced(parse_config(tmp_path, ""))
    assert budget.enforced(parse_config(tmp_path, "[jev]\n")) and budget.enforced(parse_config(tmp_path, "[budget]\n"))
    project = parse_config(tmp_path, "[budget]\nticket_usd = 1.5\nrun_usd = 5\n")
    assert (project.budget.ticket_usd, project.budget.run_usd, project.budget.daily_usd) == (1.5, 5.0, 50.0)
    plain = SimpleNamespace(budget=None)
    assert budget.ticket_limits(project, plain) == budget.Limits(1.5, 60)
    routed = SimpleNamespace(budget={"usd": 1.0, "attempts": 12, "added_usd": 0.5})
    assert budget.ticket_limits(project, routed) == budget.Limits(1.5, 12)


def test_running_attempts_hold_a_reservation(tmp_path):
    cfg = parse_config(tmp_path, "[budget]\nticket_usd = 0.6\nreserve_per_attempt_usd = 0.25\n")
    with Store(tmp_path, max_cycles=3) as store:
        t = store.create_ticket("adhoc", "1", "t", "b")
        for _ in range(2):
            assert budget.preflight(cfg, store, t) is None
            store.start_attempt(t.id, "reviewer-tests", "fake", None)  # still running: its cost is unknown
        block = budget.preflight(cfg, store, t)
        assert block == budget.Block("ticket", "budget exhausted: $0.50 of $0.60")
        assert budget.ticket_meter(store, t.id).running == 2


def test_a_run_hold_latches_for_the_rest_of_the_run(tmp_path):
    cfg = parse_config(tmp_path, "[budget]\nrun_usd = 0.3\nreserve_per_attempt_usd = 0.25\n")
    with Store(tmp_path, max_cycles=3) as store:
        assert store.acquire_run_lock("test")
        a, b = (store.create_ticket("adhoc", str(n), "t", "b") for n in (1, 2))
        assert budget.preflight(cfg, store, a) is None
        running = store.start_attempt(a.id, "implementer", "fake", None)
        assert budget.preflight(cfg, store, b).scope == "run"  # A's reservation holds the run
        store.finish_attempt(running, 0, "invalid", None, cost_usd=0.01, cost_source="reported")
        held = budget.preflight(cfg, store, a)  # A's retry: the reservation is released, the hold is not
        assert held is not None and held.scope == "run"
        store.release_run_lock()
        assert store.acquire_run_lock("next run")
        assert budget.preflight(cfg, store, a) is None  # a new run starts unheld


def test_a_run_restarted_within_the_same_second_starts_its_meter_at_zero(tmp_path, monkeypatch):
    frozen = datetime(2026, 11, 19, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr("agent_factory.state.utcnow", lambda: frozen)
    cfg = parse_config(tmp_path, "[budget]\nrun_usd = 0.3\nreserve_per_attempt_usd = 0.25\n")
    with Store(tmp_path, max_cycles=3) as store:
        assert store.acquire_run_lock("first run")
        t = store.create_ticket("adhoc", "1", "t", "b")
        attempt = store.start_attempt(t.id, "implementer", "fake", None)
        store.finish_attempt(attempt, 0, "ok", None, cost_usd=0.25, cost_source="estimated")
        assert budget.run_spent(store) == 0.25 and budget.preflight(cfg, store, t, frozen).scope == "run"
        store.release_run_lock()
        assert store.acquire_run_lock("second run")  # same second: timestamps cannot tell the runs apart
        assert store.lock_info()["acquired_at"] == store.attempts(t.id)[0]["ended_at"]
        budget.reset_latch(store)
        assert budget.run_spent(store) == 0.0 and budget.preflight(cfg, store, t, frozen) is None
        assert budget.report(cfg, store, None, frozen)["run_usd"]["spent"] == 0.0
        store.start_attempt(t.id, "implementer", "fake", None)
        assert budget.run_spent(store, 0.25) == 0.25  # this run's own attempts still count


def test_attempt_cost_sources(tmp_path):
    cfg = parse_config(tmp_path, "")
    priced = SimpleNamespace(price={"input_per_mtok": 2.0, "output_per_mtok": 8.0})
    assert budget.attempt_cost(cfg, {"cost_usd": 0.12, "input_tokens": 9}, priced) == (0.12, "reported")
    # Codex reports tokens only: priced from the member's table
    assert budget.attempt_cost(cfg, {"input_tokens": 1_000_000, "output_tokens": 500_000}, priced) == (6.0, "priced")
    assert budget.attempt_cost(cfg, {"input_tokens": 100}, None) == (None, "unpriced")  # no built-in guess
    assert budget.attempt_cost(cfg, None, None) == (None, "unpriced")
    estimated = parse_config(tmp_path, "[budget]\nunknown_attempt_usd = 0.4\n")
    assert budget.attempt_cost(estimated, {}, None) == (0.4, "estimated")


def test_unpriced_sources_are_listed_for_doctor(tmp_path):
    from agent_factory import doctor

    text = (
        "[budget]\n[groups.g]\nmembers = [{ name = 'cx', runtime = 'codex' },"
        " { name = 'cx-priced', runtime = 'codex', price = { input_per_mtok = 1.0, output_per_mtok = 2.0 } },"
        " { name = 'cl', runtime = 'claude' }]\n[roles.implementer]\ngroup = 'g'\n[roles.planner]\nruntime = 'codex'\n"
    )
    config = parse_config(tmp_path, text)
    assert budget.unpriced_sources(config) == ["g/cx (codex)", "role planner (codex)"]
    [check] = doctor.check_budget(config)
    assert check.status == "WARN" and "g/cx (codex)" in check.detail
    assert doctor.check_budget(parse_config(tmp_path, "")) == []  # budgets not enforced: nothing to warn about


# ---------------------------------------------------------------- J6 owner override


def routed_store(tmp_path, cfg, template: str):
    store = Store(tmp_path / "proj", max_cycles=3)
    t = store.create_ticket("adhoc", "1", "docs: guide", "body")
    snap = jev.build_snapshot(cfg, jev.Choice(template, "rules"), facts("low", (), "docs", "xs"))
    jev.save_route(cfg, store, t, snap)
    return store, store.get(t.id)


def walk(store, ticket_id, *phases):
    for phase in phases:
        store.move(ticket_id, phase)


def test_rerouting_past_review_reopens_review_and_signoff(cfg, tmp_path):
    store, t = routed_store(tmp_path, cfg, "lean")
    with store:
        walk(store, t.id, "plan", "implement", "verify", "review", "signoff", "land")
        joined = jev.reroute(cfg, store, store.get(t.id), "critical")
        current = store.get(t.id)
        assert current.phase == "review" and joined["effective"]["signoff"] == "council"
        moves = [(e["data"]["from"], e["data"]["to"]) for e in store.events(t.id, "move")][-2:]
        assert moves == [("land", "needs-owner"), ("needs-owner", "review")]
        assert "rerouted to critical: review and signoff run again" in current.note
        jev.reroute(cfg, store, current, "critical")  # same gates: nothing to reopen
        assert store.get(t.id).phase == "review"
        walk(store, t.id, "signoff", "land", "landed")
        with pytest.raises(ValueError, match="cannot be rerouted"):
            jev.reroute(cfg, store, store.get(t.id), "critical")


def test_rerouting_a_ticket_waiting_to_land_reopens_review(cfg, tmp_path):
    store, t = routed_store(tmp_path, cfg, "lean")
    with store:
        walk(store, t.id, "plan", "implement", "verify", "review", "signoff")
        store.move(t.id, "needs-owner", "merge conflict", resume_phase="land")
        jev.reroute(cfg, store, store.get(t.id), "standard")
        assert store.get(t.id).phase == "review"


@pytest.mark.parametrize("role", ["signer", "reviewer-*"])
def test_a_group_only_reroute_reopens_review(tmp_path, role):
    templates = "".join(
        f'[jev.templates.{name}]\norder = {order}\ngroups = {{ "{role}" = "{group}" }}\n'
        for name, order, group in (("old", 1, "reviewers"), ("new", 0, "signers"))
    )
    cfg = parse_config(tmp_path, GROUPS + "[jev]\ndefault_template = 'old'\n" + templates)
    old, new = (jev.template_entry(cfg.jev, cfg.jev.templates[n], facts()) for n in ("old", "new"))
    assert old["weights"] == new["weights"] and old["signoff"] == new["signoff"]  # only the group differs
    store, t = routed_store(tmp_path, cfg, "old")
    with store:
        walk(store, t.id, "plan", "implement", "verify", "review", "signoff", "land")
        joined = jev.reroute(cfg, store, store.get(t.id), "new")
        assert joined["effective"]["groups"] == {role: "signers"}
        assert store.get(t.id).phase == "review"  # the new group's approval is asked before landing


def test_reroute_refuses_a_looser_template_without_force(cfg, tmp_path):
    store, t = routed_store(tmp_path, cfg, "standard")
    with store:
        with pytest.raises(ValueError, match="refused: lean"):
            jev.reroute(cfg, store, t, "lean")
        replaced = jev.reroute(cfg, store, t, "lean", force=True)
        assert replaced["template"] == "lean" and replaced["source"] == "override"
        assert store.get(t.id).budget == {"usd": 1.0, "attempts": 12}
        joined = jev.reroute(cfg, store, store.get(t.id), "critical")
        assert joined["effective"]["signoff"] == "council"
        assert joined["effective"]["weights"]["implementer"] == "heavy"
        events = [e["data"] for e in store.events(t.id, "route.override")]
        assert [(e["to"], e["force"]) for e in events] == [("lean", True), ("critical", False)]
        assert events[1]["old_sha256"] == replaced["sha256"] and events[1]["new_sha256"] == joined["sha256"]
        with pytest.raises(ValueError, match="unknown template"):
            jev.reroute(cfg, store, store.get(t.id), "ghost")

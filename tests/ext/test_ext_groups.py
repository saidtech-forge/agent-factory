# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""G1-G3, G5: member selection policies, task-weight tiers, failure classification, cooldowns, health rows and
signer diversity, as pure functions and on a real Store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agent_factory.config import parse_config
from agent_factory.ext import groups
from agent_factory.ext.groups import Failure, Identity, classify_failure, cooldown, select_member
from agent_factory.state import Store, to_iso

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)

CONFIG = """\
[groups.coders]
policy = "priority"
sticky = true
members = [
  { name = "codex-sol", runtime = "codex", model = "gpt-6.1-sol", provider = "openai", cost_rank = 3, tier = "heavy" },
  { name = "claude-opus", runtime = "claude", model = "opus", provider = "anthropic", cost_rank = 4, tier = "heavy" },
  { name = "oc-free", runtime = "opencode", model = "free", provider = "opencode", cost_rank = 0, tier = "light" },
  { name = "hermes-std", runtime = "hermes", profile = "dev", provider = "openai", cost_rank = 2 },
]
[groups.rr]
policy = "round-robin"
members = [
  { name = "a", runtime = "claude" },
  { name = "b", runtime = "codex" },
  { name = "c", runtime = "opencode" },
]
[groups.signers]
policy = "priority"
diversity = "provider"
members = [
  { name = "s-claude", runtime = "claude", model = "sonnet", provider = "anthropic", tier = "heavy" },
  { name = "s-codex", runtime = "codex", model = "gpt-6.1-mini", provider = "openai", tier = "heavy" },
]
[roles.implementer]
group = "coders"
[roles.signer]
group = "signers"
[group_policy]
rate_limit_minutes = 30
credit_hours = 12
[group_policy.signatures.opencode]
credit = ["out of free requests"]
"""


@pytest.fixture
def cfg(tmp_path):
    return parse_config(tmp_path, CONFIG)


def health(**rows):
    return {name: {"member": name, **row} for name, row in rows.items()}


def cooling(minutes, failure_class="rate_limit"):
    return {"state": "cooling", "failure_class": failure_class, "until": to_iso(NOW + timedelta(minutes=minutes))}


BLOCKED = {"state": "blocked", "failure_class": "auth", "until": None}


def pick(cfg, group="coders", role="implementer", weight="standard", rows=None, **kwargs):
    return select_member(cfg, cfg.groups[group], role, weight, rows or {}, NOW, **kwargs)


# ---------------------------------------------------------------- G1 policies


def test_priority_takes_the_first_healthy_member(cfg):
    assert pick(cfg).member.name == "codex-sol"
    chosen = pick(cfg, rows=health(**{"codex-sol": cooling(10)}))
    assert chosen.member.name == "claude-opus" and chosen.skipped[0][0] == "codex-sol"


def test_cheapest_takes_the_lowest_cost_rank_and_ties_go_by_list_order(cfg):
    group = cfg.groups["coders"]
    cheapest = SimpleNamespace(**{**group.__dict__, "policy": "cheapest"})
    assert select_member(cfg, cheapest, "planner", "standard", {}, NOW).member.name == "oc-free"
    tied = parse_config(
        cfg.project_root,
        '[groups.t]\npolicy = "cheapest"\nmembers = [{ name = "x", runtime = "claude", cost_rank = 1 },'
        ' { name = "y", runtime = "codex", cost_rank = 1 }, { name = "z", runtime = "codex" }]\n',
    )
    assert select_member(tied, tied.groups["t"], "planner", "standard", {}, NOW).member.name == "x"


def test_round_robin_continues_after_the_cursor_and_wraps(cfg):
    assert pick(cfg, "rr", "reviewer-tests").member.name == "a"
    assert pick(cfg, "rr", "reviewer-tests", cursor="a").member.name == "b"
    assert pick(cfg, "rr", "reviewer-tests", cursor="c").member.name == "a"
    assert pick(cfg, "rr", "reviewer-tests", cursor="a", rows=health(b=BLOCKED)).member.name == "c"


def test_sticky_implementer_keeps_its_member_while_it_is_healthy(cfg):
    assert pick(cfg, sticky="claude-opus").member.name == "claude-opus"
    assert pick(cfg, sticky="claude-opus").policy == "sticky"
    assert pick(cfg, sticky="claude-opus", rows=health(**{"claude-opus": cooling(5)})).member.name == "codex-sol"
    assert pick(cfg, role="planner", sticky="claude-opus").member.name == "codex-sol"  # sticky is implementer only


def test_light_weight_runs_on_the_cheapest_member(cfg):
    chosen = pick(cfg, weight="light")
    assert (chosen.member.name, chosen.policy) == ("oc-free", "cheapest")


def test_heavy_weight_uses_only_the_strongest_tier(cfg):
    assert pick(cfg, weight="heavy").member.name == "codex-sol"
    both_cool = health(**{"codex-sol": cooling(20), "claude-opus": cooling(5)})
    waiting = pick(cfg, weight="heavy", rows=both_cool)
    assert waiting.member is None and waiting.wait_until == NOW + timedelta(minutes=5)  # never the light member
    blocked = pick(cfg, weight="heavy", rows=health(**{"codex-sol": BLOCKED, "claude-opus": BLOCKED}))
    assert blocked.member is None and blocked.wait_until is None
    assert "every heavy-tier member is blocked" in blocked.reason and "lower tiers not used" in blocked.reason
    standard = pick(cfg, rows=health(**{"codex-sol": BLOCKED, "claude-opus": BLOCKED}))
    assert standard.member.name == "oc-free"  # standard weight keeps the whole group


def test_an_expired_cooldown_is_healthy_again(cfg):
    assert pick(cfg, rows=health(**{"codex-sol": cooling(-1)})).member.name == "codex-sol"


@pytest.mark.parametrize(
    ("role", "risk", "surfaces", "expected"),
    [
        ("planner", "low", [], "heavy"),
        ("triager", "high", [], "light"),
        ("implementer", "low", [], "standard"),
        ("signer", "medium", ["security"], "heavy"),
        ("reviewer-tests", "low", [], "standard"),
    ],
)
def test_task_weight_from_jev_weight_with_the_high_risk_floor(tmp_path, role, risk, surfaces, expected):
    cfg = parse_config(tmp_path, '[jev.weight]\n"reviewer-*" = "light"\nimplementer = "standard"\n')
    ticket = SimpleNamespace(risk=risk, surfaces=surfaces)
    weight = groups.task_weight(cfg, role, ticket)
    assert weight == (expected if role != "reviewer-tests" else "light")
    high = SimpleNamespace(risk="high", surfaces=[])
    assert groups.task_weight(cfg, "reviewer-tests", high) == "standard"  # floor: nothing below standard


# ---------------------------------------------------------------- G2 classifier


@pytest.mark.parametrize(
    ("exit_code", "timed_out", "final", "log", "expected"),
    [
        (None, True, "", "Error: Insufficient balance. Retrying...", "credit"),  # OpenCode keeps retrying
        (1, False, "", "ERROR: 429 Too Many Requests", "rate_limit"),  # Codex
        (127, False, "", "", "unavailable"),
        (1, False, "", "Error: Invalid API key provided", "auth"),
        (1, False, "", "You are not logged in. Run `claude /login`", "auth"),
        (1, False, "", "segfault", None),
        (0, False, "VERDICT: PASS\n\nRetries on 429 are handled.", "429 rate limit in the code under review", None),
        (0, False, "", "usage limit reached", "rate_limit"),  # empty final text counts as failed
    ],
)
def test_failures_are_classified_only_when_the_attempt_failed(exit_code, timed_out, final, log, expected):
    failure = classify_failure(exit_code, timed_out, final, log)
    assert (failure.failure_class if failure else None) == expected


def test_reset_hints_and_configured_signatures(cfg):
    failure = classify_failure(1, False, "", "usage limit reached; resets in 2h 30m")
    assert failure == Failure("rate_limit", timedelta(hours=2, minutes=30))
    assert classify_failure(1, False, "", "rate limit hit, resets in 45m").reset_after == timedelta(minutes=45)
    extra = cfg.group_policy.signatures["opencode"]
    assert classify_failure(1, False, "", "out of free requests today", extra).failure_class == "credit"
    assert classify_failure(1, False, "", "out of free requests today") is None


def test_cooldowns_follow_the_failure_class(cfg):
    policy = cfg.group_policy
    assert cooldown(Failure("auth"), NOW, policy) == ("blocked", None)
    assert cooldown(Failure("credit"), NOW, policy) == ("cooling", NOW + timedelta(hours=12))
    assert cooldown(Failure("rate_limit"), NOW, policy) == ("cooling", NOW + timedelta(minutes=30))
    hinted = Failure("rate_limit", timedelta(hours=2))
    assert cooldown(hinted, NOW, policy) == ("cooling", NOW + timedelta(hours=2))
    assert cooldown(Failure("unavailable"), NOW, policy) == ("cooling", NOW + timedelta(minutes=30))


# ---------------------------------------------------------------- G3 health rows on a real Store


def test_health_rows_cursor_and_reset_survive_a_new_store(tmp_path, cfg):
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.start_attempt(
            ticket.id, "reviewer-tests", "claude", None, member="a", group_name="rr", cursor_role="reviewer-tests"
        )
        store.set_member_health("b", "rr", "blocked", "auth", None, 1, ticket.id)
        store.set_member_health("c", "rr", "cooling", "credit", NOW + timedelta(hours=1), 1)
    with Store(tmp_path, max_cycles=3) as store:
        assert store.group_cursor("rr", "reviewer-tests") == "a"
        rows = store.member_health()
        assert rows["b"]["state"] == "blocked" and rows["c"]["until"] == to_iso(NOW + timedelta(hours=1))
        chosen = select_member(cfg, cfg.groups["rr"], "reviewer-tests", "standard", rows, NOW, cursor="a")
        assert chosen.member.name == "a"  # b is blocked and c is cooling: the rotation wraps to a
        alone = select_member(cfg, cfg.groups["rr"], "reviewer-tests", "standard", rows, NOW, exclude=["a"])
        assert alone.member is None and alone.wait_until == NOW + timedelta(hours=1)
        assert store.reset_member_health("b", "rr") is True
        assert [e["data"]["member"] for e in store.events(None, "member.reset")] == ["b"]
        assert [e["data"]["class"] for e in store.events(None, "member.cooldown")] == ["auth", "credit"]
        chosen = select_member(
            cfg, cfg.groups["rr"], "reviewer-tests", "standard", store.member_health(), NOW, cursor="a"
        )
        assert chosen.member.name == "b"


# ---------------------------------------------------------------- G5 signer diversity


def test_signer_group_picks_a_member_independent_of_the_actual_implementer(cfg):
    fell_back_to_claude = Identity("claude", "opus", "anthropic", "claude-opus")
    chosen = pick(cfg, "signers", "signer", "heavy", implementer=fell_back_to_claude)
    assert chosen.member.name == "s-codex"  # the configured first signer (anthropic) is rejected
    assert chosen.skipped == (("s-claude", "same provider as implementer"),)
    openai = Identity("codex", "gpt-6.1-sol", "openai", "codex-sol")
    assert pick(cfg, "signers", "signer", "heavy", implementer=openai).member.name == "s-claude"
    nobody = parse_config(
        cfg.project_root,
        '[groups.s]\ndiversity = "provider"\nmembers = [{ name = "x", runtime = "claude", provider = "anthropic" }]\n',
    )
    none = select_member(nobody, nobody.groups["s"], "signer", "heavy", {}, NOW, implementer=fell_back_to_claude)
    assert none.member is None and none.wait_until is None
    assert none.reason == "s: no member differs from implementer claude-opus by provider"


def test_actual_implementer_is_the_identity_the_attempt_ran_with(tmp_path, cfg):
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        assert groups.actual_implementer(cfg, store, ticket) is None
        first = store.start_attempt(
            ticket.id, "implementer", "codex", "gpt-6.1-sol", member="codex-sol", group_name="coders"
        )
        store.finish_attempt(first, 1, "infra", None, failure_class="rate_limit")
        executed = {"runtime": "claude", "model": "opus", "provider": "anthropic"}
        second = store.start_attempt(
            ticket.id, "implementer", "claude", "opus", member="claude-opus", group_name="coders", identity=executed
        )
        store.finish_attempt(second, 0, "ok", None)
        expected = Identity("claude", "opus", "anthropic", "claude-opus")
        assert groups.actual_implementer(cfg, store, ticket) == expected
        # editing the member afterwards (new model, new provider) cannot change who implemented
        edited = parse_config(
            tmp_path,
            CONFIG.replace('model = "opus", provider = "anthropic"', 'model = "opus-2", provider = "other"'),
        )
        assert groups.actual_implementer(edited, store, ticket) == expected
        plain = store.start_attempt(ticket.id, "implementer", "codex", None)
        store.finish_attempt(plain, 0, "ok", None)
        assert groups.actual_implementer(cfg, store, ticket) == Identity("codex", None, "codex")


def test_executed_identity_records_runtime_kind_model_and_provider(tmp_path):
    from agent_factory.roles import RoleSettings

    cfg = parse_config(tmp_path, '[runtimes.fast]\nkind = "codex"\nmodel = "gpt-x"\n')
    settings = RoleSettings("implementer", "fast", None, None, 60)
    assert groups.executed_identity(cfg, settings, None) == {"runtime": "codex", "model": "gpt-x", "provider": "codex"}
    member = groups.Member(name="m", runtime="fast", provider="openai")
    assert groups.executed_identity(cfg, settings, member)["provider"] == "openai"

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Context economy P1.3: normalised usage per CLI and cache-aware pricing, from recorded CLI usage reports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from recorded_usage import CASES

from agent_factory.config import ConfigError, parse_config
from agent_factory.ext import budget, prompt_ab
from agent_factory.ext.settings import Member
from agent_factory.runtimes import BUILTINS
from agent_factory.runtimes.base import NORMALISED_KEYS, Invocation, ProcessOutcome, normalised_usage
from agent_factory.state import Store

# Rates that reproduce the CLI-reported cost of the recorded rows (per million tokens: input, output, cache read,
# cache write): Claude Code on claude-opus-5-5[1m] (1-hour cache writes) and Hermes on claude-sonnet-5-5.
CLAUDE_PRICE = {"input_per_mtok": 4.0, "output_per_mtok": 20.0, "cache_read_per_mtok": 0.2, "cache_write_per_mtok": 8.0}
HERMES_PRICE = {"input_per_mtok": 2.0, "output_per_mtok": 10.0, "cache_read_per_mtok": 0.1, "cache_write_per_mtok": 2.5}


def reparse(case: dict, tmp_path: Path) -> dict:
    """The usage the adapter reads from a recorded CLI report, normalised record included."""
    adapter = BUILTINS[case["runtime"]]()
    inv = Invocation(argv=[])
    if "usage_file" in case:
        inv.usage_path = tmp_path / f"{case['attempt']}.usage.json"
        inv.usage_path.write_text(json.dumps(case["usage_file"]), encoding="utf-8")
    stdout = "\n".join(json.dumps(event) for event in case.get("events", [])) or "VERDICT: PASS"
    _, _, usage = adapter.parse(ProcessOutcome(0, stdout, "", False, 1.0), inv)
    assert usage is not None
    return {**usage, "normalised": adapter.normalise(usage)}


def by_attempt(attempt: int) -> dict:
    return next(case for case in CASES if case["attempt"] == attempt)


def test_the_fixture_covers_every_cli():
    assert {case["runtime"] for case in CASES} == {"claude", "codex", "hermes", "opencode"}


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c['runtime']}-{c['attempt']}")
def test_recorded_reports_parse_and_normalise(case, tmp_path):
    usage = reparse(case, tmp_path)
    assert {k: v for k, v in usage.items() if k != "normalised"} == case["stored"]  # the report is the recorded one
    record = usage["normalised"]
    assert set(record) == set(NORMALISED_KEYS)
    assert record["prompt_total"] == record["fresh_input"] + (record["cache_read"] or 0) + (record["cache_write"] or 0)
    if case["runtime"] == "hermes":  # Hermes' own total is prompt + output
        assert record["prompt_total"] + record["output"] == case["usage_file"]["total_tokens"]
    if case["runtime"] == "opencode":  # OpenCode's step total is prompt + output + reasoning
        steps = [event["part"]["tokens"]["total"] for event in case["events"]]
        assert record["prompt_total"] + record["output"] == sum(steps)
    if case["runtime"] == "codex":  # input already counts the cached tokens
        assert record["prompt_total"] == case["stored"]["input_tokens"]
    if case["runtime"] == "claude":  # input counts only the fresh tokens
        assert record["fresh_input"] == case["stored"]["input_tokens"]


def test_recorded_light_review_floors_per_cli(tmp_path):
    """The prompt sizes of one reviewer-correctness step per runtime quoted in the design (P1.2 baseline)."""
    floors = {attempt: reparse(by_attempt(attempt), tmp_path)["normalised"] for attempt in (25, 35, 14)}
    assert [floors[a]["prompt_total"] for a in (25, 35, 14)] == [13_107, 26_280, 86_994]
    assert floors[14]["fresh_input"] == 22_994 and floors[14]["cache_read"] == 64_000
    hermes = reparse(by_attempt(16), tmp_path)["normalised"]
    assert (hermes["fresh_input"], hermes["cache_read"], hermes["cache_write"]) == (8, 46_259, 25_327)


@pytest.mark.parametrize("runtime,price", [("claude", CLAUDE_PRICE), ("hermes", HERMES_PRICE)])
def test_meter_matches_the_cli_reported_cost(runtime, price, tmp_path):
    """The P1.3 metric: priced from the normalised record, the meter equals the CLI's own cost on every row."""
    member = Member(name=f"{runtime}-m", runtime=runtime, price=price)
    cfg = parse_config(tmp_path, "")
    rows = [case for case in CASES if case["runtime"] == runtime]
    assert rows
    for case in rows:
        usage = reparse(case, tmp_path)
        reported = usage["cost_usd"]
        unreported = {k: v for k, v in usage.items() if k != "cost_usd"}
        usd, source = budget.attempt_cost(cfg, unreported, member)
        assert source == "priced" and usd == pytest.approx(reported, abs=1e-6), case["attempt"]


def test_cached_tokens_are_priced_at_their_own_rates(tmp_path):
    """Codex reviewer-correctness (attempt 14): 64,000 of its 86,994 prompt tokens were cache reads."""
    record = reparse(by_attempt(14), tmp_path)["normalised"]
    flat = {"input_per_mtok": 1.25, "output_per_mtok": 10.0}
    full_rate = (86_994 * 1.25 + 486 * 10.0) / 1e6  # the meter before P1.3
    defaulted = (22_994 * 1.25 + 64_000 * 1.25 * budget.CACHE_READ_FACTOR + 486 * 10.0) / 1e6
    assert budget.priced_usd(record, flat) == pytest.approx(defaulted, abs=1e-6)
    assert budget.priced_usd(record, flat) < full_rate / 2
    explicit = {**flat, "cache_read_per_mtok": 0.125, "cache_write_per_mtok": 1.5}
    assert budget.priced_usd(record, explicit) == pytest.approx(
        (22_994 * 1.25 + 64_000 * 0.125 + 4_860) / 1e6, abs=1e-6
    )
    write = {"prompt_total": 10_000, "fresh_input": 0, "cache_read": 0, "cache_write": 10_000, "output": 0}
    assert budget.priced_usd(write, flat) == pytest.approx(10_000 * 1.25 * budget.CACHE_WRITE_FACTOR / 1e6)


def test_unknown_convention_charges_the_whole_prompt_at_the_input_rate():
    """A command template's usage has no known cache split: priced as before P1.3, cache tokens not added."""
    record = normalised_usage({"input_tokens": 1_000_000, "cache_read_tokens": 900_000, "output_tokens": 0}, None)
    assert record == {"prompt_total": 1_000_000, "fresh_input": None, "cache_read": 900_000, "cache_write": None,
                      "output": 0}  # fmt: skip
    assert budget.priced_usd(record, {"input_per_mtok": 2.0}) == 2.0
    assert normalised_usage({"model": "x"}, True) is None


def test_attempts_recorded_before_p13_are_normalised_on_read(tmp_path):
    """No schema change: rows without a stored record are derived with their runtime's convention, aliases too."""
    cfg = parse_config(tmp_path, '[runtimes.cx]\nkind = "codex"\n')
    for case in CASES:
        derived = budget.usage_record(cfg, case["stored"], case["runtime"])
        assert derived == reparse(case, tmp_path)["normalised"]
    codex = by_attempt(14)["stored"]
    assert budget.usage_record(cfg, codex, "cx") == budget.usage_record(cfg, codex, "codex")
    stored = {"input_tokens": 1, "normalised": {"prompt_total": 7}}
    assert budget.usage_record(cfg, stored, "codex") == {"prompt_total": 7}  # the stored record wins
    member = Member(name="m", runtime="codex", price={"input_per_mtok": 1.25, "output_per_mtok": 10.0})
    usd, _ = budget.attempt_cost(cfg, codex, member)
    assert usd == budget.priced_usd(budget.usage_record(cfg, codex, "codex"), member.price)


def test_finish_attempt_keeps_the_normalised_record(tmp_path):
    case = by_attempt(35)
    usage = reparse(case, tmp_path)
    with Store(tmp_path / "proj", max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        attempt = store.start_attempt(ticket.id, "reviewer-correctness", "hermes", None)
        store.finish_attempt(attempt, 0, "ok", usage, cost_usd=usage["cost_usd"], cost_source="reported")
        [row] = store.attempts(ticket.id)
        [event] = store.events(ticket.id, "attempt-finish")
    assert row["usage"]["normalised"] == usage["normalised"]
    assert event["data"]["usage"] == usage["normalised"] and event["data"]["usage"]["prompt_total"] == 26_280


def test_prompt_ab_reads_the_same_record(tmp_path):
    usage = reparse(by_attempt(28), tmp_path)  # opencode: reasoning counted as output
    assert prompt_ab.normalise("opencode", usage)["output_tokens"] == 83 + 27
    assert prompt_ab.normalise("opencode", by_attempt(28)["stored"]) == prompt_ab.normalise("opencode", usage)


def test_price_accepts_cache_rates_and_rejects_unknown_keys(tmp_path):
    member = (
        "[groups.g]\nmembers = [{ name = 'c', runtime = 'codex', price = { input_per_mtok = 1.25,"
        " output_per_mtok = 10.0, cache_read_per_mtok = 0.125, cache_write_per_mtok = 0.0%s } }]\n"
    )
    cfg = parse_config(tmp_path, member % "")
    assert cfg.groups["g"].members[0].price == {
        "cache_read_per_mtok": 0.125,
        "cache_write_per_mtok": 0.0,
        "input_per_mtok": 1.25,
        "output_per_mtok": 10.0,
    }
    with pytest.raises(ConfigError):
        parse_config(tmp_path, member % ", cached_per_mtok = 1.0")

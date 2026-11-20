# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Context economy P1.2: `forge budget --by-member` and the doctor's prompt-floor warning, on a fixture database
built from the recorded sandbox attempts."""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from recorded_usage import CASES

from agent_factory import doctor
from agent_factory.config import parse_config
from agent_factory.ext import budget
from agent_factory.state import Store, to_iso

START = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
CLAUDE_PRICE = "{ input_per_mtok = 4.0, output_per_mtok = 20.0, cache_read_per_mtok = 0.2, cache_write_per_mtok = 8.0 }"
HERMES_PRICE = "{ input_per_mtok = 2.0, output_per_mtok = 10.0, cache_read_per_mtok = 0.1, cache_write_per_mtok = 2.5 }"
RUNTIMES = ("claude", "codex", "hermes", "opencode")


def group_config(ranks: dict[str, int], extra: str = "") -> str:
    members = ", ".join(
        f"{{ name = '{rt}-m', runtime = '{rt}', cost_rank = {ranks[rt]}"
        + {"claude": f", price = {CLAUDE_PRICE}", "hermes": f", price = {HERMES_PRICE}"}.get(rt, "")
        + " }"
        for rt in RUNTIMES
    )
    return f"[groups.review]\nmembers = [{members}]\n[roles.triager]\ngroup = 'review'\n{extra}"


def fixture_db(project: Path, cfg, grouped: bool) -> None:
    """Every recorded attempt, with its recorded usage and duration; as members of group `review` or groupless."""
    with Store(project, max_cycles=3) as store:
        tickets: dict[str, str] = {}
        for index, case in enumerate(CASES):
            ticket = tickets.setdefault(case["runtime"], store.create_ticket("adhoc", case["runtime"], "t", "b").id)
            member = {"member": f"{case['runtime']}-m", "group_name": "review"} if grouped else {}
            attempt = store.start_attempt(ticket, case["role"], case["runtime"], None, **member)
            members = {m.name: m for g in cfg.groups.values() for m in g.members}
            cost, source = budget.attempt_cost(cfg, case["stored"], members.get(member.get("member", "")))
            store.finish_attempt(attempt, 0, "ok", case["stored"], cost_usd=cost, cost_source=source)
            started = START + timedelta(minutes=index)
            store._db.execute(
                "UPDATE attempts SET started_at = ?, ended_at = ? WHERE id = ?",
                (to_iso(started), to_iso(started + timedelta(seconds=case["seconds"])), attempt),
            )
        store.start_attempt(tickets["claude"], "signer", "claude", None)  # still running: not in the report


def attempts(project: Path) -> list[dict]:
    with Store(project) as store:
        return store.attempts()


def expected(runtime: str) -> dict:
    rows = [case for case in CASES if case["runtime"] == runtime]
    prompts = [budget.usage_record(None, case["stored"], runtime)["prompt_total"] for case in rows]
    read_only = [p for p, case in zip(prompts, rows, strict=True) if case["role"] != "implementer"]
    return {
        "attempts": len(rows),
        "avg": round(statistics.fmean(prompts), 1),
        "read_only": round(statistics.fmean(read_only), 1),
        "p50": round(statistics.median(case["seconds"] for case in rows), 1),
        "reported": round(sum(case["stored"].get("cost_usd") or 0.0 for case in rows), 6),
    }


def test_by_member_report_from_the_normalised_records(tmp_path):
    cfg = parse_config(tmp_path, "")
    fixture_db(tmp_path, cfg, grouped=False)
    report = {row["member"]: row for row in budget.member_report(cfg, attempts(tmp_path))}
    assert set(report) == set(RUNTIMES)
    for runtime in RUNTIMES:
        want, row = expected(runtime), report[runtime]
        assert (row["attempts"], row["measured"], row["group"]) == (want["attempts"], want["attempts"], "-")
        assert row["avg_prompt_tokens"] == want["avg"] and row["read_only_prompt_tokens"] == want["read_only"]
        assert row["p50_seconds"] == want["p50"]
        assert row["usd"] == pytest.approx(want["reported"], abs=1e-5)  # each attempt's cost is rounded to 1e-6
    assert report["codex"]["unpriced"] == 11 and report["codex"]["cache_read_share"] == pytest.approx(0.83, abs=0.01)
    # read-only floors per runtime, lowest first: claude, opencode, hermes, codex
    floors = [row["member"] for row in budget.member_report(cfg, attempts(tmp_path))]
    assert floors == ["claude", "opencode", "hermes", "codex"]


def test_members_with_a_price_show_meter_vs_reported(tmp_path):
    cfg = parse_config(tmp_path, group_config({"claude": 1, "codex": 0, "hermes": 2, "opencode": 3}))
    fixture_db(tmp_path, cfg, grouped=True)
    report = {row["member"]: row for row in budget.member_report(cfg, attempts(tmp_path))}
    assert report["claude-m"]["meter_checked"] == 10 and report["claude-m"]["meter_max_delta_usd"] < 1e-6
    assert report["hermes-m"]["meter_checked"] == 16 and report["hermes-m"]["meter_max_delta_usd"] < 1e-6
    assert report["codex-m"]["meter_checked"] == 0 and report["codex-m"]["unpriced"] == 11
    assert {row["group"] for row in report.values()} == {"review"}


def test_doctor_warns_when_a_light_role_runs_on_the_highest_floor_member(tmp_path):
    cfg = parse_config(tmp_path, group_config({"claude": 1, "codex": 0, "hermes": 2, "opencode": 3}))
    fixture_db(tmp_path, cfg, grouped=True)
    [check] = doctor.check_prompt_floor(cfg)  # triager is light; the cheapest member is codex-m
    assert check.status == "WARN" and check.name == "prompt floor"
    assert "triager (light, read-only) runs on codex-m" in check.detail and "claude-m: 27,451" in check.detail
    assert "cost_rank in group review" in check.detail
    cheaper = parse_config(tmp_path, group_config({"claude": 0, "codex": 1, "hermes": 2, "opencode": 3}))
    assert doctor.check_prompt_floor(cheaper) == []
    hermes_first = parse_config(tmp_path, group_config({"claude": 2, "codex": 3, "hermes": 0, "opencode": 1}))
    assert doctor.check_prompt_floor(hermes_first) == []  # not the highest floor: no warning


def test_groupless_light_roles_compare_runtimes(tmp_path):
    fixture_db(tmp_path, parse_config(tmp_path, ""), grouped=False)
    codex = parse_config(tmp_path, "[roles.triager]\nruntime = 'codex'\n")
    [warning] = budget.floor_warnings(codex, attempts(tmp_path))
    assert warning.startswith("triager (light, read-only) runs on codex") and "set [roles.triager] runtime" in warning
    assert budget.floor_warnings(parse_config(tmp_path, "[roles.triager]\nruntime = 'hermes'\n"), []) == []
    assert budget.floor_warnings(parse_config(tmp_path, "[roles.triager]\nruntime = 'hermes'\n"),
                                 attempts(tmp_path)) == []  # fmt: skip
    # a reviewer made light in [jev.weight] is checked too; at the default `standard` weight it is not
    light_reviewers = "[jev.weight]\n'reviewer-*' = 'light'\n[roles.reviewer-correctness]\nruntime = 'codex'\n"
    warnings = budget.floor_warnings(parse_config(tmp_path, light_reviewers), attempts(tmp_path))
    assert [w.split(" ")[0] for w in warnings] == ["reviewer-correctness"]
    standard = parse_config(tmp_path, "[roles.reviewer-correctness]\nruntime = 'codex'\n")
    assert budget.floor_warnings(standard, attempts(tmp_path)) == []


def light_roles(cfg, rows=()) -> list[str]:
    return [step.role for step in budget.light_steps(cfg, rows)]


def test_light_roles(tmp_path):
    assert light_roles(parse_config(tmp_path, "")) == ["triager"]
    assert light_roles(parse_config(tmp_path, ""), [{"role": "router"}]) == ["triager", "router"]
    signer_group = "[groups.g]\nmembers = [{ name = 'a', runtime = 'claude' }]\n[roles.signer]\ngroup = 'g'\n"
    assert "signer" not in light_roles(parse_config(tmp_path, signer_group))
    assert "signer" in light_roles(parse_config(tmp_path, signer_group + "[jev]\n"))  # W9


def test_template_weights_and_groups_are_checked(tmp_path):
    """A JEV template that makes reviewers light and runs them in its own group (what `jev.route_group` executes)."""
    ranks = {"claude": 1, "codex": 0, "hermes": 2, "opencode": 3}
    template = (
        "[jev]\ndefault_template = 'docs'\n"
        "[jev.templates.docs]\norder = 5\nweight = { 'reviewer-*' = 'light' }\ngroups = { 'reviewer-*' = 'review' }\n"
    )
    text = group_config(ranks).replace("[roles.triager]\ngroup = 'review'\n", "") + template
    cfg = parse_config(tmp_path, text)
    fixture_db(tmp_path, cfg, grouped=True)
    steps = budget.light_steps(cfg)
    assert {(s.role, s.group.name, s.template) for s in steps if s.group} == {
        (role, "review", "docs")
        for role in ("reviewer-correctness", "reviewer-tests", "reviewer-security", "reviewer-experience")
    }
    warnings = budget.floor_warnings(cfg, attempts(tmp_path))
    assert len(warnings) == 4 and all("(light in template docs, read-only) runs on codex-m" in w for w in warnings)
    standard = text.replace("weight = { 'reviewer-*' = 'light' }\n", "")
    assert budget.floor_warnings(parse_config(tmp_path, standard), attempts(tmp_path)) == []


def test_doctor_reads_a_v1_database_read_only(tmp_path):
    """Projects that never ran a v2 forge: no member, group or cost columns; the database is not migrated."""
    from agent_factory import state

    db = tmp_path / ".forge" / "state" / "forge.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.executescript(state._SCHEMA_V1)
    for index, case in enumerate(c for c in CASES if c["runtime"] in ("codex", "claude")):
        started = START + timedelta(minutes=index)
        conn.execute(
            "INSERT INTO attempts (ticket_id, role, runtime, started_at, ended_at, exit_code, outcome, usage)"
            " VALUES ('T1', ?, ?, ?, ?, 0, 'ok', ?)",
            (case["role"], case["runtime"], to_iso(started), to_iso(started + timedelta(seconds=5)),
             json.dumps(case["stored"])),
        )  # fmt: skip
    conn.commit()
    conn.close()
    before = db.read_bytes()
    [check] = doctor.check_prompt_floor(parse_config(tmp_path, "[roles.triager]\nruntime = 'codex'\n"))
    assert check.status == "WARN" and "runs on codex" in check.detail
    assert db.read_bytes() == before


def test_forge_budget_by_member_cli(tmp_path, capsys):
    cfg_text = "[roles.triager]\nruntime = 'codex'\n"
    (tmp_path / ".forge").mkdir()
    (tmp_path / ".forge" / "config.toml").write_text(cfg_text, encoding="utf-8")
    fixture_db(tmp_path, parse_config(tmp_path, cfg_text), grouped=False)
    args = argparse.Namespace(project_root=str(tmp_path), ticket=None, add=None, json=True, by_member=True)
    assert budget.cmd_budget(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert [row["member"] for row in data["members"]] == ["claude", "opencode", "hermes", "codex"]
    assert data["floor_warnings"][0].startswith("triager (light, read-only) runs on codex")
    args.json = False
    assert budget.cmd_budget(args) == 0
    text = capsys.readouterr().out.splitlines()
    assert text[0].split() == ["member", "group", "runtime", "attempts", "avg", "prompt", "read-only", "cache",
                               "read", "USD", "USD/att", "p50", "s"]  # fmt: skip
    assert text[1].split()[:6] == ["claude", "-", "claude", "10", "77,395", "27,451"]
    assert text[-1].startswith("warning: triager (light, read-only) runs on codex")

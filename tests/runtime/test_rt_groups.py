# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""G4-G6 on real runtimes: fallback inside run_role, WAIT in any phase, signer diversity from the actual implementer,
`forge groups`, the board Groups panel and the doctor check."""

from __future__ import annotations

import dataclasses
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from rt_harness import make_config, make_deps
from rt_support import FAKE_CLI, make_project

from agent_factory import agent, cli, doctor, gitops
from agent_factory.board import snapshot
from agent_factory.config import parse_config
from agent_factory.orchestrator import EXIT_DONE, EXIT_WAITING, Orchestrator
from agent_factory.state import Store, from_iso

EXE = sys.executable.replace("\\", "/")
CLI = str(FAKE_CLI).replace("\\", "/")
RATE_LIMITED = "Error: 429 Too Many Requests (usage limit reached, resets in 1h)"
LOGGED_OUT = "Error: 401 Unauthorized - invalid API key"


def runtime_table(name: str, mode: str = "reply", stderr: str = "", reply: str | None = None) -> str:
    env = {"FAKE_AGENT_MODE": mode, "FAKE_AGENT_STDERR": stderr}
    if reply is not None:
        env["FAKE_AGENT_REPLY"] = reply
    pairs = ", ".join(f"{key} = {json.dumps(value)}" for key, value in env.items())
    return f"[runtimes.{name}]\nargv = ['{EXE}', '{CLI}', '{{prompt_file}}']\nenv = {{ {pairs} }}\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nLooks right.")
    return project


def setup_role(project: Path, members: str, *, extra: str = "", max_fallbacks: int = 2):
    text = (
        runtime_table("flaky", "fail", RATE_LIMITED)
        + runtime_table("locked", "fail", LOGGED_OUT)
        + runtime_table("good")
        + runtime_table("sloppy", reply="Sure, looks fine to me.")
        + f"[groups.g]\nmax_fallbacks = {max_fallbacks}\nmembers = [{members}]\n"
        + '[roles.reviewer-correctness]\ngroup = "g"\n'
        + extra
    )
    cfg = parse_config(project, text)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "Demo", "Do the thing")
    gitops.ensure_worktree(cfg, ticket)
    return cfg, store, ticket


def member(name: str, runtime: str, **extra: str) -> str:
    fields = {"name": name, "runtime": runtime, **extra}
    return "{ " + ", ".join(f'{key} = "{value}"' for key, value in fields.items()) + " }"


# ---------------------------------------------------------------- G4 fallback inside run_role


def test_a_rate_limited_member_falls_back_to_the_next_in_the_same_step(project):
    cfg, store, ticket = setup_role(project, f"{member('a', 'flaky')}, {member('b', 'good')}")
    before = datetime.now(UTC)
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    attempts = store.attempts(ticket.id)
    assert [(a["member"], a["outcome"], a["failure_class"]) for a in attempts] == [
        ("a", "infra", "rate_limit"),
        ("b", "ok", None),
    ]
    health = store.member_health()["a"]
    assert health["state"] == "cooling" and from_iso(health["until"]) >= before + timedelta(minutes=59)
    selected = [e["data"]["member"] for e in store.events(ticket.id, "group.selected")]
    assert selected == ["a", "b"]
    assert store.last_event(ticket.id, "group.fallback")["data"] == {
        "role": "reviewer-correctness",
        "group": "g",
        "from": "a",
        "failure_class": "rate_limit",
    }
    assert store.last_event(ticket.id, "attempt.ok")["data"]["attempt"] == 1  # the infra failure used no retry
    # the cooled member is skipped in the next step, without being called again
    assert agent.run_role(cfg, store, ticket, "reviewer-correctness", 1) == ("ok", "PASS")
    assert [a["member"] for a in store.attempts(ticket.id)][2:] == ["b"]


def test_the_cooldown_starts_when_the_failed_attempt_ends(project, monkeypatch):
    from agent_factory import agent as agent_module

    cfg, store, ticket = setup_role(project, member("a", "flaky"))
    clock = [datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 3, tzinfo=UTC)]
    monkeypatch.setattr(agent_module, "utcnow", lambda: clock.pop(0) if len(clock) > 1 else clock[0])
    outcome, until = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    # the attempt "took" 3 hours; the 1 h reset hint is counted from its end, so the member still cools down
    assert outcome == "wait" and from_iso(until) == datetime(2026, 1, 1, 4, tzinfo=UTC)


def test_every_member_cooling_returns_wait_until_the_earliest_comes_back(project):
    cfg, store, ticket = setup_role(project, member("a", "flaky"))
    outcome, until = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "wait" and until == store.member_health()["a"]["until"]
    assert store.last_event(ticket.id, "group.wait")["data"]["until"] == until


def test_only_the_cli_output_classifies_a_failure_not_the_prompt_in_the_log_header(project):
    # a ticket about "401 Unauthorized" handling, passed as an argument, lands in the log's argv header
    text = (
        "[runtimes.argfail]\n"
        f"argv = ['{EXE}', '{CLI}', '{{prompt}}']\nprompt = \"argument\"\n"
        'env = { FAKE_AGENT_MODE = "fail", FAKE_AGENT_STDERR = "boom" }\n'
        f"[groups.g]\nmembers = [{member('a', 'argfail')}]\n"
        '[roles.reviewer-correctness]\ngroup = "g"\n'
    )
    cfg = parse_config(project, text)
    with Store(project, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Return 401 Unauthorized on a bad token", "Handle HTTP 401.")
        outcome, _ = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
        assert outcome == "invalid" and store.member_health() == {}
        log = Path(store.artifact_dir(ticket.id), "logs").glob("*.log")
        assert any("401" in path.read_text(encoding="utf-8").split("--- stdout ---")[0] for path in log)


def test_auth_failures_block_members_and_end_in_no_member(project):
    cfg, store, ticket = setup_role(project, member("a", "locked"))
    outcome, reason = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "no-member" and "blocked" in reason
    assert store.member_health()["a"]["state"] == "blocked"
    assert len(store.attempts(ticket.id)) == 1  # a blocked member is never called again in the step


def test_max_fallbacks_caps_the_members_tried_in_one_step(project):
    members = f"{member('a', 'flaky')}, {member('b', 'good')}"
    cfg, store, ticket = setup_role(project, members, max_fallbacks=0)
    outcome, until = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "wait" and until == store.member_health()["a"]["until"]
    assert [a["member"] for a in store.attempts(ticket.id)] == ["a"]


def test_validity_retries_are_shared_by_the_step_and_not_used_by_infra_failures(project):
    cfg, store, ticket = setup_role(project, f"{member('a', 'flaky')}, {member('b', 'sloppy')}")
    outcome, _ = agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    assert outcome == "invalid"
    assert [(a["member"], a["outcome"]) for a in store.attempts(ticket.id)] == [
        ("a", "infra"),
        ("b", "invalid"),
        ("b", "invalid"),
    ]


def test_roles_without_a_group_never_classify(project):
    cfg, store, ticket = setup_role(project, member("a", "good"))
    cfg = dataclasses.replace(cfg, roles={**cfg.roles, "reviewer-tests": {**cfg.roles["planner"], "runtime": "flaky"}})
    outcome, detail = agent.run_role(cfg, store, ticket, "reviewer-tests", 1)
    assert (outcome, detail) == ("invalid", "flaky exited with 3")
    assert all(a["failure_class"] is None for a in store.attempts(ticket.id))
    assert store.member_health() == {}


# ---------------------------------------------------------------- G4/G5 through the orchestrator


def orchestrate(project: Path, scenario: dict, groups_toml: str, roles: dict[str, str], once: bool = False):
    base = make_config(project, scenario)
    flaky = runtime_table("flaky", "fail", RATE_LIMITED) + runtime_table("locked", "fail", LOGGED_OUT)
    fake = base.runtimes["fake"]
    fake_toml = (
        f"[runtimes.fake]\nargv = {json.dumps([a.replace(chr(92), '/') for a in fake['argv']])}\n"
        f"env = {{ FORGE_FAKE_SCENARIO = {json.dumps(fake['env']['FORGE_FAKE_SCENARIO'].replace(chr(92), '/'))} }}\n"
    )
    parsed = parse_config(project, flaky + fake_toml + groups_toml)
    cfg = dataclasses.replace(
        base,
        runtimes={**base.runtimes, **{k: v for k, v in parsed.runtimes.items() if k != "fake"}},
        groups=parsed.groups,
        group_policy=parsed.group_policy,
        roles={**base.roles, **{role: {**base.roles[role], "group": name} for role, name in roles.items()}},
    )
    deps = make_deps(3)
    store = deps.Store(project)
    ticket = store.create_ticket("adhoc", "1", "Add feature", "Please make feature.txt say good.")
    _last_cfg[:] = [cfg]
    code = Orchestrator(cfg, deps, 1, None).run(once=once)
    return code, store, store.get(ticket.id)


_last_cfg: list = []


GOOD = {"commit": {"path": "feature.txt", "content": "good"}}


def test_an_implementer_falls_back_and_the_ticket_lands(project, fake_gh_state):
    groups_toml = f"[groups.coders]\nmembers = [{member('a', 'flaky')}, {member('b', 'fake')}]\n"
    code, store, ticket = orchestrate(project, {"implementer": [GOOD]}, groups_toml, {"implementer": "coders"})
    assert code == EXIT_DONE and ticket.phase == "landed"
    implementer = [(a["member"], a["outcome"]) for a in store.attempts(ticket.id) if a["role"] == "implementer"]
    assert implementer == [("a", "infra"), ("b", "ok")]


def test_a_cooling_group_waits_in_its_phase_and_the_run_exits_3(project, fake_gh_state):
    groups_toml = f"[groups.coders]\nmembers = [{member('a', 'flaky')}]\n"
    code, store, ticket = orchestrate(project, {"implementer": [GOOD]}, groups_toml, {"implementer": "coders"})
    assert code == EXIT_WAITING
    assert ticket.phase == "implement" and ticket.next_check_at == store.member_health()["a"]["until"]
    assert "needs-owner" not in [e["data"]["to"] for e in store.events(ticket.id, "move")]


def test_groups_reset_wakes_tickets_waiting_on_that_group_only(project, fake_gh_state):
    from agent_factory.ext import groups as ext_groups

    groups_toml = f"[groups.coders]\nmembers = [{member('a', 'flaky')}]\n"
    _, store, ticket = orchestrate(project, {"implementer": [GOOD]}, groups_toml, {"implementer": "coders"})
    assert ticket.next_check_at is not None
    other = store.create_ticket("adhoc", "2", "Landing", "b")
    store.update(other.id, next_check_at="2099-01-01T00:00:00+00:00")
    assert ext_groups.wake_waiting(store, "elsewhere") == []
    store.reset_member_health("a", "coders")
    assert ext_groups.wake_waiting(store, "coders") == [ticket.id]
    assert store.get(ticket.id).next_check_at is None and store.get(other.id).next_check_at is not None


def test_a_reset_of_any_group_a_panel_waits_on_wakes_it(tmp_path):
    from agent_factory.ext import groups as ext_groups

    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "t", "b")
        store.move(ticket.id, "plan")
        store.event(ticket.id, "group.wait", {"role": "reviewer-tests", "group": "old", "until": "x"})
        store.move(ticket.id, "implement")
        store.event(ticket.id, "group.wait", {"role": "reviewer-tests", "group": "slow", "until": "x"})
        store.event(ticket.id, "group.wait", {"role": "reviewer-security", "group": "fast", "until": "x"})
        store.update(ticket.id, next_check_at="2099-01-01T00:00:00+00:00")
        assert ext_groups.wake_waiting(store, "old") == []  # waited on before the last phase change
        assert ext_groups.wake_waiting(store, "slow") == [ticket.id]  # not only the last recorded wait


def test_a_requested_change_wins_over_a_waiting_reviewer(project, fake_gh_state):
    groups_toml = f"[groups.rev]\nmembers = [{member('a', 'flaky')}]\n"
    scenario = {
        "triager": ["VERDICT: ACCEPT risk=medium surfaces=none\n\nOk."],
        "implementer": [GOOD],
        "reviewer-correctness": ["VERDICT: CHANGES\n\n- feature.txt: wrong word"],
    }
    code, store, ticket = orchestrate(project, scenario, groups_toml, {"reviewer-tests": "rev"}, once=False)
    moves = [e["data"]["to"] for e in store.events(ticket.id, "move")]
    assert moves[:5] == ["plan", "implement", "verify", "review", "implement"]


def test_a_sleeping_run_wakes_when_a_reset_clears_the_wait(project, fake_gh_state, monkeypatch):
    import threading
    import time

    from agent_factory import orchestrator as orchestrator_module
    from agent_factory.ext import groups as ext_groups

    monkeypatch.setattr(orchestrator_module, "HEARTBEAT_SECONDS", 0.2)
    groups_toml = f"[groups.coders]\nmembers = [{member('a', 'flaky')}]\n"
    _, store, ticket = orchestrate(project, {"implementer": [GOOD]}, groups_toml, {"implementer": "coders"})
    assert ticket.next_check_at is not None  # cooling for an hour
    runner = Orchestrator(_last_cfg[0], make_deps(3), 1, None, wait_land=True)
    calls: list[str] = []
    runner.advance_all = lambda ids: (calls.extend(ids), runner.stop.set())

    def reset_soon() -> None:
        time.sleep(0.5)
        with Store(project) as other:
            other.reset_member_health("a", "coders")
            ext_groups.wake_waiting(other, "coders")

    threading.Thread(target=reset_soon, daemon=True).start()
    started = time.monotonic()
    runner.run(once=False)
    assert calls == [ticket.id] and time.monotonic() - started < 30


def test_an_auth_blocked_group_goes_to_needs_owner(project, fake_gh_state):
    groups_toml = f"[groups.coders]\nmembers = [{member('a', 'locked')}]\n"
    code, store, ticket = orchestrate(project, {"implementer": [GOOD]}, groups_toml, {"implementer": "coders"})
    assert ticket.phase == "needs-owner" and "no agent-group member can run" in ticket.note


HIGH = {"triager": ["VERDICT: ACCEPT risk=high surfaces=none\n\nRisky."], "implementer": [GOOD]}
IMPLEMENTERS = (
    "[groups.coders]\nmembers = ["
    + member("codex-sol", "flaky", provider="openai")
    + ", "
    + member("claude-opus", "fake", provider="anthropic")
    + "]\n"
)


def test_signer_diversity_follows_the_member_that_actually_implemented(project, fake_gh_state):
    signers = (
        '[groups.signers]\ndiversity = "provider"\nmembers = ['
        + member("s-claude", "fake", provider="anthropic")
        + ", "
        + member("s-codex", "fake", provider="openai")
        + "]\n"
    )
    code, store, ticket = orchestrate(
        project, HIGH, IMPLEMENTERS + signers, {"implementer": "coders", "signer": "signers"}
    )
    assert code == EXIT_DONE and ticket.phase == "landed"
    signer = [e["data"] for e in store.events(ticket.id, "group.selected") if e["data"]["role"] == "signer"]
    assert [s["member"] for s in signer] == ["s-codex"]
    assert signer[0]["skipped"] == [["s-claude", "same provider as implementer"]]


def test_no_independent_signer_member_goes_to_needs_owner(project, fake_gh_state):
    signers = (
        '[groups.signers]\ndiversity = "provider"\nmembers = [' + member("s", "fake", provider="anthropic") + "]\n"
    )
    code, store, ticket = orchestrate(
        project, HIGH, IMPLEMENTERS + signers, {"implementer": "coders", "signer": "signers"}
    )
    assert ticket.phase == "needs-owner"
    assert "signers: no member differs from implementer claude-opus by provider" in ticket.note


def test_without_a_signer_group_the_configured_signer_is_checked_against_the_actual_implementer(project, fake_gh_state):
    # the configured implementer runtime is `fake`; the member that implemented is `fake` too, while the configured
    # signer also runs `fake`: no alternate -> needs-owner, judged on the real attempt
    code, store, ticket = orchestrate(project, HIGH, IMPLEMENTERS, {"implementer": "coders"})
    assert ticket.phase == "needs-owner" and "different runtime or model" in ticket.note


# ---------------------------------------------------------------- G6 CLI, board, doctor


def test_forge_groups_list_health_and_reset(project, capsys):
    cfg, store, ticket = setup_role(project, f"{member('a', 'flaky')}, {member('b', 'good')}")
    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "config.toml").write_text(
        runtime_table("flaky", "fail", RATE_LIMITED)
        + runtime_table("good")
        + f"[groups.g]\nmembers = [{member('a', 'flaky')}, {member('b', 'good')}]\n"
        + '[roles.reviewer-correctness]\ngroup = "g"\n',
        encoding="utf-8",
    )
    agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    store.close()
    assert cli.main(["--project", str(project), "groups", "list"]) == 0
    listed = capsys.readouterr().out
    assert "g  policy=priority diversity=model roles: reviewer-correctness" in listed and "- a: flaky" in listed
    assert cli.main(["--project", str(project), "groups", "health", "--json"]) == 0
    report = {row["member"]: row for row in json.loads(capsys.readouterr().out)}
    assert report["a"]["state"] == "cooling" and report["a"]["failure_class"] == "rate_limit"
    assert report["b"]["state"] == "ok"
    assert cli.main(["--project", str(project), "groups", "reset", "g/a"]) == 0
    assert "reset g/a" in capsys.readouterr().out
    assert cli.main(["--project", str(project), "groups", "reset", "g/zz"]) == 2
    with Store(project) as again:
        assert again.member_health() == {}
        assert again.events(None, "member.reset")[-1]["data"]["member"] == "a"


def test_board_json_has_members_health_and_attempt_members(project):
    cfg, store, ticket = setup_role(project, f"{member('a', 'flaky')}, {member('b', 'good')}")
    agent.run_role(cfg, store, ticket, "reviewer-correctness", 1)
    store.close()
    data = snapshot(project)
    rows = {row["member"]: row for row in data["groups"]}
    assert rows["a"]["state"] == "cooling" and rows["a"]["failure_class"] == "rate_limit"
    assert rows["a"]["attempts_7d"] == 1 and rows["b"]["attempts_7d"] == 1 and rows["b"]["state"] == "ok"
    card = next(t for lane in data["phases"] for t in lane["tickets"])
    assert [(a["member"], a["failure_class"]) for a in card["attempts"]] == [("a", "rate_limit"), ("b", None)]


def test_doctor_warns_when_no_signer_can_be_independent(project):
    text = (
        '[groups.coders]\nmembers = [{ name = "c", runtime = "codex", model = "m", provider = "openai" }]\n'
        '[groups.signers]\ndiversity = "provider"\n'
        'members = [{ name = "s", runtime = "claude", provider = "openai" }]\n'
        '[roles.implementer]\ngroup = "coders"\n[roles.signer]\ngroup = "signers"\n'
    )
    checks = doctor.check_groups(parse_config(project, text))
    assert [(c.name, c.status) for c in checks] == [("signer diversity", "WARN")]
    assert "implementer c" in checks[0].detail
    fine = text.replace('runtime = "claude", provider = "openai"', 'runtime = "claude", provider = "anthropic"')
    assert [c.status for c in doctor.check_groups(parse_config(project, fine))] == ["PASS"]
    assert doctor.check_groups(parse_config(project, "")) == []

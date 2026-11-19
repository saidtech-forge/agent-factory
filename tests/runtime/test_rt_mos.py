# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""M2-M6 through the orchestrator on the real core with fake CLIs and the stub Mahmoud OS API: routing through the
bridge, skills as an index source, escalations and remote decisions, allowance reservations, `forge connector`,
doctor, the board panel, and the equivalence of a dead server with a disabled connector."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import pytest
from jev_support import BODY, GOOD, run
from mos_stub import MosStub, skill
from rt_harness import agent_calls, make_deps
from rt_support import make_project

from agent_factory import board, cli, doctor
from agent_factory.config import parse_config
from agent_factory.orchestrator import EXIT_DONE, EXIT_WAITING, Orchestrator
from agent_factory.state import Store

TOKEN = "tok-RT-SECRET-0815"
DOCS_XS = "VERDICT: ACCEPT risk=low surfaces=none type=docs size=xs\n\nA docs fix."
MEDIUM = "VERDICT: ACCEPT risk=medium surfaces=none type=feature size=m\n\nA feature."
ESCALATE = "VERDICT: ESCALATE\n\nReason: unsure about the scope."
TEMPLATES = """
[jev.templates.lean]
order = 20
trust_labels = true
match = { risk = ["low"], size = ["xs", "s"], type = ["docs", "chore"], surfaces = [] }
weight = { implementer = "light", "reviewer-*" = "light" }
max_cycles = 2
budget = { usd = 1.00, attempts = 12 }

[jev.templates.standard]
order = 10
match = { risk = ["low", "medium"] }
panel_extra = ["reviewer-tests"]
budget = { usd = 2.00, attempts = 30 }
"""


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture
def stub(monkeypatch):
    server = MosStub(token=TOKEN)
    server.url = server.start()
    monkeypatch.setenv("FORGE_MOS_TOKEN", TOKEN)
    yield server
    server.stop()
    assert server.violations == []


def connector(url: str, stub: MosStub, *, mapping: str = "", extra: str = "", enabled: bool = True) -> str:
    return (
        "[connectors.mahmoud-os]\n"
        f"enabled = {'true' if enabled else 'false'}\n"
        f'base_url = "{url}"\nproject_id = "{stub.project_id}"\ntimeout_seconds = 2\n{extra}'
        f"[connectors.mahmoud-os.jev]\nworkflow_template = {{ {mapping} }}\n"
        f'[connectors.mahmoud-os.allowance]\nledger_id = "{stub.ledger_id}"\nunits_per_usd = 100\n'
    )


def again(project: Path, cfg, store: Store) -> int:
    return Orchestrator(cfg, make_deps(3), 1, None).run(once=False)


def connector_kinds(store: Store, ticket_id: str | None = None) -> list[str]:
    return [e["kind"] for e in store.events(ticket_id) if e["kind"].startswith("connector.")]


# ---------------------------------------------------------------- M2: routing


def test_a_stricter_mapped_template_is_accepted_and_joined_with_the_built_in_route(project, stub):
    extra = TEMPLATES + connector(stub.url, stub, mapping='"security-change" = "standard"')
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [GOOD]}, extra)
    assert code == EXIT_DONE and ticket.phase == "landed"
    route = store.last_event(ticket.id, "route.decided")["data"]
    assert (route["template"], route["source"]) == ("standard", "mahmoud-os")
    assert store.last_event(ticket.id, "route.connector")["data"] == {
        "template": "standard",
        "builtin": "lean",
        "accepted": True,
    }
    weights = ticket.route["effective"]["weights"]
    assert weights["implementer"] == "standard"  # join: never lower than the built-in route's weight
    assert ticket.route["effective"]["panel_extra"] == ["reviewer-tests"]
    panel = [row[0] for row in store.last_event(ticket.id, "review.panel")["data"]["results"]]
    assert panel == ["reviewer-correctness", "reviewer-tests"]
    [created] = stub.calls("bridge.create")
    assert created["body"]["raw_input"] == (
        "docs: update the guide\nrisk=low surfaces=none type=docs size=xs labels=none"
    )  # no body without send_body
    assert BODY not in json.dumps(stub.requests)


def test_a_looser_mapped_template_is_ignored(project, stub):
    extra = TEMPLATES + connector(stub.url, stub, mapping='"security-change" = "lean"')
    code, store, ticket, _ = run(project, {"triager": [MEDIUM], "implementer": [GOOD]}, extra, title="feat: export")
    assert code == EXIT_DONE
    route = store.last_event(ticket.id, "route.decided")["data"]
    assert (route["template"], route["source"]) == ("standard", "rules")
    assert store.last_event(ticket.id, "route.connector")["data"]["accepted"] is False


@pytest.mark.parametrize(
    "tier, explanation", [("automated", "Keyword match routed to workflow 'other-v2'."), ("human", "")]
)
def test_an_unmapped_or_not_automated_classification_keeps_the_local_route(project, stub, tier, explanation):
    stub.tier, stub.explanation = tier, explanation
    extra = TEMPLATES + connector(stub.url, stub, mapping='"security-change" = "standard"')
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [GOOD]}, extra)
    assert code == EXIT_DONE
    assert store.last_event(ticket.id, "route.decided")["data"]["source"] == "rules-specific"
    assert store.events(ticket.id, "route.connector") == []
    assert store.last_event(ticket.id, "connector.route")["data"]["template"] is None


def test_an_accepted_mapping_keeps_the_built_in_upgrade_chain(project, stub):
    """Built-in lean upgrades to standard past 300 lines; Mahmoud OS maps to `mid`, stricter than lean but with no
    upgrade of its own. A 400-line diff still gets standard's panel: the built-in chain is a floor."""
    templates = """
[jev.templates.lean]
order = 20
trust_labels = true
match = { risk = ["low"], size = ["xs", "s"], type = ["docs", "chore"], surfaces = [] }
upgrade_if = { lines_changed = 300 }
upgrade_to = "standard"

[jev.templates.mid]
order = 15
match = { risk = ["high"] }

[jev.templates.standard]
order = 10
match = { risk = ["medium"] }
panel_extra = ["reviewer-tests"]
weight = { "reviewer-*" = "heavy" }
"""
    from test_rt_jev import big

    implementer = big(400)
    extra = templates + connector(stub.url, stub, mapping='"security-change" = "mid"')
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [implementer]}, extra)
    assert code == EXIT_DONE and ticket.phase == "landed"
    assert store.last_event(ticket.id, "route.decided")["data"]["template"] == "mid"
    [hop] = [e["data"] for e in store.events(ticket.id, "route.upgraded")]
    assert (hop["from"], hop["to"], hop["chain"]) == ("lean", "standard", "built-in")
    assert ticket.route["template"] == "standard" and ticket.route["floor"] == {"template": "standard", "mapped": "mid"}
    panel = [row[0] for row in store.last_event(ticket.id, "review.panel")["data"]["results"]]
    assert panel == ["reviewer-correctness", "reviewer-tests"]
    assert ticket.route["effective"]["weights"]["reviewer-tests"] == "heavy"
    route_md = (Path(store.artifact_dir(ticket.id)) / "route.md").read_text(encoding="utf-8")
    assert "Upgraded: lean -> standard (lines_changed" in route_md


# ---------------------------------------------------------------- M3: skills


def test_mahmoud_os_skills_are_indexed_with_reference_trust(project, stub):
    stub.skills = [skill(stub.project_id, "release-notes-style", "How we write release notes", {"body": "Be brief."})]
    extra = '[skills]\nsources = ["project", "mahmoud-os"]\n' + connector(stub.url, stub)
    code, store, ticket, cfg = run(project, {"implementer": [GOOD]}, extra)
    assert code == EXIT_DONE
    rows = [r for r in store.skills_index() if r["source"] == "mahmoud-os"]
    assert [r["name"] for r in rows] == ["release-notes-style"]
    from agent_factory.ext import skills

    [indexed] = [s for s in skills.from_rows(cfg, rows)]
    assert indexed.trust == "reference"


# ---------------------------------------------------------------- M4: escalations and remote decisions


def _escalated(project: Path, stub: MosStub, extra: str = ""):
    scenario = {"implementer": [GOOD], "signer": [ESCALATE, "VERDICT: APPROVE\n\nAll proven."]}
    code, store, ticket, cfg = run(project, scenario, connector(stub.url, stub, extra=extra), write=True)
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    [decision_id] = stub.decisions
    return store, ticket, cfg, decision_id


def test_an_approval_in_mahmoud_os_resumes_the_ticket_on_the_next_run(project, stub):
    store, ticket, cfg, decision_id = _escalated(project, stub)
    assert stub.decisions[decision_id]["details"]["resume_phase"] == "signoff"
    stub.decide(decision_id, "approved")
    assert again(project, cfg, store) == EXIT_DONE
    final = store.get(ticket.id)
    assert final.phase == "landed"
    assert store.last_event(ticket.id, "owner.remote-decision")["data"]["to"] == "signoff"
    assert [c["role"] for c in agent_calls(project)].count("signer") == 2


def test_a_denial_in_mahmoud_os_declines_the_ticket_and_removes_its_worktree(project, stub):
    store, ticket, cfg, decision_id = _escalated(project, stub)
    stub.decide(decision_id, "denied", "out of scope")
    assert again(project, cfg, store) == EXIT_DONE
    final = store.get(ticket.id)
    assert final.phase == "declined" and "out of scope" in final.note
    assert not Path(final.worktree).exists()
    # the run exits right after the denial: the reservation is released before it does
    assert [r["status"] for r in stub.reservations.values()] == ["released"]


def test_decisions_never_act_while_the_connector_is_disabled(project, stub):
    store, ticket, cfg, decision_id = _escalated(project, stub)
    stub.decide(decision_id, "approved")
    seen = len(stub.requests)
    text = (project / ".forge" / "config.toml").read_text(encoding="utf-8")
    off = parse_config(project, text.replace("enabled = true", "enabled = false"))
    assert again(project, off, store) == EXIT_WAITING
    assert store.get(ticket.id).phase == "needs-owner" and len(stub.requests) == seen


# ---------------------------------------------------------------- M4: the council step mirrors its sitting


def test_a_council_sitting_is_mirrored_to_mahmoud_os(project, stub):
    from test_rt_council import COUNCIL, HIGH_DATA
    from test_rt_council import config_text as council_config

    text = council_config(project, {"triager": [HIGH_DATA], "implementer": [GOOD]}, COUNCIL + connector(stub.url, stub))
    cfg = parse_config(project, text)
    store = make_deps(3).Store(project)
    ticket = store.create_ticket("adhoc", "1", "feat: add a field", BODY)
    assert Orchestrator(cfg, make_deps(3), 1, None).run(once=False) == EXIT_DONE
    assert store.get(ticket.id).phase == "landed"
    [council] = stub.councils.values()
    create = stub.calls("council.create")[0]["body"]
    assert create["mode"] == "perspectives" and create["question"] == f"{ticket.id}: feat: add a field"
    personas = {seat["label"] for seat in create["seats"]}
    assert personas == {row["persona"] for row in store.council_seats(ticket.id)}
    assert {seat["model"] for seat in create["seats"]} == {"seat"}  # one member and model route for every seat
    assert council["stage"] == "complete" and council["status"] == "completed"
    assert all(seat["opinion"].startswith("VERDICT: APPROVE") for seat in council["seats"])
    assert council["synthesis"].startswith("Outcome: APPROVE\nTally: ")
    assert base_pending(store) == []


def base_pending(store: Store) -> list:
    from agent_factory.connectors.base import pending

    return pending(store)


# ---------------------------------------------------------------- M5: allowance


def test_a_reservation_is_held_from_routing_and_released_when_the_ticket_lands(project, stub):
    extra = TEMPLATES + connector(stub.url, stub)
    code, store, ticket, cfg = run(project, {"triager": [DOCS_XS], "implementer": [GOOD]}, extra)
    assert code == EXIT_DONE and ticket.phase == "landed"
    [reservation] = stub.reservations.values()
    assert reservation["units"] == 100  # lean budget $1.00 x 100 units per USD
    assert reservation["status"] == "released"  # by the pass after the iteration that landed it
    assert [k for k in connector_kinds(store, ticket.id) if k != "connector.route"] == [
        "connector.reserved",
        "connector.queued",
        "connector.delivered",
    ]


def test_a_one_pass_run_that_lands_the_ticket_releases_before_it_exits(project, stub):
    import jev_support

    text = jev_support.config_text(
        project, {"triager": [DOCS_XS], "implementer": [GOOD]}, TEMPLATES + connector(stub.url, stub)
    )
    cfg = parse_config(project, text)
    store = make_deps(3).Store(project)
    ticket = store.create_ticket("adhoc", "1", "docs: update the guide", BODY)
    for _ in range(20):  # `forge run --once` advances one step per run
        Orchestrator(cfg, make_deps(3), 1, None).run(once=True)
        if store.get(ticket.id).phase == "landed":
            break
    assert store.get(ticket.id).phase == "landed"
    assert [r["status"] for r in stub.reservations.values()] == ["released"]  # by the run that landed it


def test_an_exhausted_allowance_sends_the_ticket_to_the_owner(project, stub):
    stub.allowance_units = 50
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS]}, TEMPLATES + connector(stub.url, stub))
    assert code == EXIT_WAITING and ticket.phase == "needs-owner"
    assert ticket.note.startswith("budget exhausted: the Mahmoud OS allowance ledger refused 100 units")
    assert [c["role"] for c in agent_calls(project)] == ["triager"]


# ---------------------------------------------------------------- M6: equivalence with a dead server


def _closed_port() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"


def _summary(store: Store, ticket) -> dict:
    events = [e["kind"] for e in store.events(ticket.id) if not e["kind"].startswith("connector.")]
    decisions = [(d["decision"], d["value"], d["rule_id"], d["decided_by"]) for d in store.decisions(ticket.id)]
    route = {k: ticket.route[k] for k in ("template", "source", "effective")} if ticket.route else None
    skills = sorted((r["name"], r["source"]) for r in store.skills_index())
    return {"phase": ticket.phase, "events": events, "decisions": decisions, "route": route, "skills": skills}


def test_with_the_server_down_everything_equals_a_disabled_connector_except_connector_events(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_MOS_TOKEN", TOKEN)
    stub = MosStub(token=TOKEN)
    results = {}
    for name, enabled in (("disabled", False), ("down", True)):
        (tmp_path / name).mkdir()
        project = make_project(tmp_path / name)
        skill_dir = project / ".forge" / "skills" / "house-style"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: house-style\ndescription: docs style\n---\nBe brief.\n")
        extra = (
            TEMPLATES
            + '[skills]\nsources = ["project", "mahmoud-os"]\n'
            + connector(_closed_port(), stub, mapping='"security-change" = "standard"', enabled=enabled)
        )
        scenario = {"triager": [DOCS_XS], "implementer": [GOOD]}
        code, store, ticket, _ = run(project, scenario, extra)
        results[name] = (
            code,
            _summary(store, ticket),
            connector_kinds(store),
            [c["role"] for c in agent_calls(project)],
        )
    assert results["down"][0] == results["disabled"][0] == EXIT_DONE
    assert results["down"][1] == results["disabled"][1]
    assert results["down"][3] == results["disabled"][3]
    assert results["disabled"][2] == []
    assert "connector.fallback" in results["down"][2] and "connector.circuit" in results["down"][2]


def test_a_full_run_never_writes_the_token_to_state_artifacts_or_output(project, stub, capsys):
    extra = TEMPLATES + connector(stub.url, stub, mapping='"security-change" = "standard"')
    scenario = {"triager": [DOCS_XS], "implementer": [GOOD], "signer": [ESCALATE]}
    run(project, scenario, extra)
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err
    for path in (project / ".forge").rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


# ---------------------------------------------------------------- M6: forge connector, doctor, board


def _write_config(project: Path, text: str) -> None:
    (project / ".forge").mkdir(exist_ok=True)
    (project / ".forge" / "config.toml").write_text(text, encoding="utf-8", newline="\n")


def test_forge_connector_test_probes_every_configured_use_read_only(project, stub, capsys, monkeypatch):
    _write_config(
        project, TEMPLATES + connector(stub.url, stub, mapping='"security-change" = "standard", "gone" = "lean"')
    )
    code = cli.main(["--project", str(project), "connector", "test"])
    lines = [line.split(None, 1) for line in capsys.readouterr().out.splitlines()]
    assert code == 1  # "gone" is not a Mahmoud OS workflow
    status = {rest.split("  ")[0].strip(): word for word, rest in lines}
    assert status == {
        "health": "OK",
        "project": "OK",
        "workflows": "OK",
        "jev mapping": "FAIL",
        "skills": "OK",
        "allowance": "OK",
    }
    assert {r["method"] for r in stub.requests} == {"GET"}
    monkeypatch.setenv("FORGE_MOS_TOKEN", "tok-wrong")
    assert cli.main(["--project", str(project), "connector", "test", "--json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert {row["check"]: row["ok"] for row in rows}["project"] is False


def test_forge_connector_sync_delivers_queued_writes_and_status_lists_them(project, stub, capsys):
    store, ticket, cfg, decision_id = _escalated(project, stub)
    stub.decide(decision_id, "approved")
    store.close()
    assert cli.main(["--project", str(project), "connector", "sync"]) == 0
    assert f"{ticket.id}: approved in Mahmoud OS -> signoff" in capsys.readouterr().out
    assert cli.main(["--project", str(project), "connector", "status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["enabled"] and status["token_present"] and status["outbox"] == []
    assert TOKEN not in json.dumps(status)


def test_forge_connector_sync_takes_the_project_lock(project, stub, capsys):
    store, ticket, cfg, decision_id = _escalated(project, stub)
    stub.decide(decision_id, "approved")
    # a live local run (the parent process) in a long agent step: its heartbeat is older than the stale threshold
    with store._tx() as db:
        db.execute(
            "INSERT INTO locks (name, owner, pid, host, acquired_at, heartbeat_at)"
            " VALUES ('run', 'other:1', ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (os.getppid(), socket.gethostname()),
        )
    seen = len(stub.requests)
    assert cli.main(["--project", str(project), "connector", "sync"]) == 3
    assert "other:1 holds the project lock" in capsys.readouterr().out
    assert len(stub.requests) == seen and store.get(ticket.id).phase == "needs-owner"


def test_doctor_warns_about_connector_problems_without_failing(project, stub, monkeypatch):
    monkeypatch.delenv("FORGE_MOS_TOKEN")
    text = connector("http://mos.example:8100", stub, mapping='"x" = "lean"').replace(
        'ledger_id = "' + stub.ledger_id + '"\n', ""
    )
    cfg = parse_config(project, TEMPLATES + text)
    checks = doctor.check_connector(cfg)
    details = " | ".join(c.detail for c in checks)
    assert {c.status for c in checks} == {"WARN"}
    assert "no token in $FORGE_MOS_TOKEN" in details and "plain http" in details
    assert 'does not list "mahmoud-os"' in details and "ledger_id is not set" in details
    assert doctor.check_connector(parse_config(project, "")) == []


def test_the_board_has_a_connector_panel(project, stub):
    stub.overrides["bridge.create"] = (503, {"detail": "down"})
    extra = TEMPLATES + connector(stub.url, stub, mapping='"security-change" = "standard"')
    code, store, ticket, _ = run(project, {"triager": [DOCS_XS], "implementer": [GOOD]}, extra, write=True)
    assert code == EXIT_DONE
    panel = board.snapshot(project)["connector"]
    assert panel["enabled"] and panel["fallbacks"] == {"jev": 1}
    assert panel["last_fallback"]["use"] == "jev" and panel["circuit_opened"] is None
    assert panel["outbox"] == {"pending": 0, "delivered": 1, "abandoned": 0}  # the allowance release
    assert panel["routes"] == {"accepted": 0, "ignored": 0} and panel["skills"] == 0

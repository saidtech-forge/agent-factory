# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""M1-M5 against the stub Mahmoud OS API: token handling, redaction, the circuit, the outbox, and each adapter."""

from __future__ import annotations

import logging
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest
from mos_stub import MosStub

from agent_factory import connectors
from agent_factory.config import ConfigError, parse_config
from agent_factory.connectors import base
from agent_factory.connectors.mahmoud_os import MahmoudOS, needs_owner_entry
from agent_factory.ext import jev
from agent_factory.ext.protocols import Ballot, CouncilOutcome
from agent_factory.state import Store

TOKEN = "tok-SECRET-4711-do-not-leak"
PID = "6f1c1a3e-2b6f-4b8e-9d55-0d6c1d1b9a10"
ROOT = Path(__file__).resolve().parents[2]


def config_text(stub: MosStub, url: str, *, use: str | None = None, extra: str = "", allowance: bool = True) -> str:
    lines = [
        "[connectors.mahmoud-os]",
        "enabled = true",
        f'base_url = "{url}"',
        f'project_id = "{stub.project_id}"',
        "timeout_seconds = 2",
    ]
    if use is not None:
        lines.append(f"use = {use}")
    if allowance:
        lines += ["[connectors.mahmoud-os.allowance]", f'ledger_id = "{stub.ledger_id}"', "units_per_usd = 100"]
    return "\n".join(lines) + "\n" + extra


@pytest.fixture
def stub(monkeypatch):
    server = MosStub(token=TOKEN)
    url = server.start()
    server.url = url
    monkeypatch.setenv("FORGE_MOS_TOKEN", TOKEN)
    yield server
    server.stop()
    assert server.violations == []


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "my project"
    (root / ".forge").mkdir(parents=True)
    return root


def make(project: Path, stub: MosStub, **kwargs) -> tuple[MahmoudOS, Store]:
    cfg = parse_config(project, config_text(stub, stub.url, **kwargs))
    return connectors.load(cfg), Store(project, max_cycles=3)


def facts(**kw) -> jev.Facts:
    return jev.Facts(risk=kw.get("risk", "medium"), surfaces=tuple(kw.get("surfaces", ("security",))))


def kinds(store: Store) -> list[str]:
    return [e["kind"] for e in store.events()]


# ---------------------------------------------------------------- M1: lazy import, token, redaction, circuit


def test_a_disabled_connector_imports_nothing(tmp_path):
    code = textwrap.dedent(
        f"""
        import sys
        from pathlib import Path
        from agent_factory import connectors, orchestrator, cli
        from agent_factory.config import parse_config
        cli.build_parser()
        cfg = parse_config(Path({str(tmp_path)!r}), '[connectors.mahmoud-os]\\nenabled = false\\n')
        assert connectors.load(cfg) is None
        names = ("agent_factory.connectors.base", "agent_factory.connectors.mahmoud_os")
        print([m for m in names if m in sys.modules])
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, check=True)
    assert out.stdout.strip() == "[]"


def test_the_token_is_read_on_every_call_so_a_rotated_token_needs_no_restart(project, stub, monkeypatch):
    connector, store = make(project, stub)
    assert connector.sync_skills(store) == 0
    stub.token = "tok-rotated-2"
    monkeypatch.setenv("FORGE_MOS_TOKEN", "tok-rotated-2")
    assert connector.sync_skills(store) == 0
    assert [r["authorization"] for r in stub.calls("skills.list")] == [f"Bearer {TOKEN}", "Bearer tok-rotated-2"]
    assert not connector.circuit.open


def test_an_expired_token_opens_the_circuit_at_once_and_callers_fall_back(project, stub, monkeypatch):
    connector, store = make(project, stub)
    monkeypatch.setenv("FORGE_MOS_TOKEN", "tok-expired")
    assert connector.sync_skills(store) is None
    assert connector.circuit.open and "auth" in connector.circuit.reason
    before = len(stub.requests)
    ticket = store.create_ticket("adhoc", "1", "fix: login", "body")
    assert connector.reserve(store, ticket, 3.0) == ("fallback", None)
    assert len(stub.requests) == before  # the open circuit makes no call
    reasons = [e["data"] for e in store.events(None, "connector.fallback")]
    assert [r["use"] for r in reasons] == ["skills", "allowance"]
    assert store.events(None, "connector.circuit")[0]["data"]["state"] == "open"


def test_a_missing_token_is_an_auth_failure_without_any_request(project, stub, monkeypatch):
    connector, store = make(project, stub)
    monkeypatch.delenv("FORGE_MOS_TOKEN")
    assert connector.sync_skills(store) is None
    assert stub.requests == [] and connector.circuit.open


def test_three_consecutive_failures_open_the_circuit_and_a_success_resets_the_count(project, stub):
    connector, store = make(project, stub)
    stub.failures["skills.list"] = [503, 503]
    assert connector.sync_skills(store) is None
    assert connector.sync_skills(store) is None
    assert connector.sync_skills(store) == 0  # third call succeeds: the count starts again
    stub.overrides["skills.list"] = (500, {"detail": "boom"})
    for _ in range(3):
        assert connector.sync_skills(store) is None
    assert connector.circuit.open
    calls = len(stub.calls("skills.list"))
    assert connector.sync_skills(store) is None and len(stub.calls("skills.list")) == calls


def test_the_token_never_reaches_the_database_artifacts_or_logs(project, stub, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: login", "body")
    connector.sync_skills(store)
    connector.reserve(store, ticket, 2.0)
    store.move(ticket.id, "needs-owner", "stuck")
    connector.sync(store)
    stub.overrides["skills.list"] = (403, {"detail": f"token {TOKEN} is not allowed"})
    connector.sync_skills(store)
    store.close()
    assert "GET /api/v1/skills -> 200" in caplog.text  # method, path and status are logged
    assert TOKEN not in caplog.text
    for path in project.rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


def test_a_redirect_is_never_followed_so_the_token_stays_with_the_configured_host(project, stub):
    other = MosStub(token=TOKEN)
    other_url = other.start()
    try:
        stub.overrides["skills.list"] = (302, {"detail": "moved"})
        connector, store = make(project, stub)
        original = stub._send

        def send(handler, op, status, body):
            if status == 302:
                handler.send_response(302)
                handler.send_header("Location", other_url + "/api/v1/skills")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return None
            return original(handler, op, status, body)

        stub._send = send
        assert connector.sync_skills(store) is None
        assert other.requests == []
    finally:
        other.stop()


def test_a_truncated_response_is_a_connector_failure_not_a_crash(project, stub):
    connector, store = make(project, stub)

    def truncated(handler, op, status, body):
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        handler.wfile.write(b'40\r\n[{"name": ')
        handler.wfile.flush()
        handler.close_connection = True

    stub._send = truncated
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    assert connector.sync_skills(store) is None
    assert connector.reserve(store, ticket, 1.0) == ("fallback", None)
    assert [e["data"]["reason"].split(":")[0] for e in store.events(None, "connector.fallback")] == ["network"] * 2


def test_answers_of_the_wrong_shape_count_toward_the_circuit(project, stub):
    connector, store = make(project, stub)
    stub.overrides["skills.list"] = (200, {})  # valid JSON, not the list the schema promises
    for _ in range(3):
        assert connector.sync_skills(store) is None
    assert connector.circuit.open and "schema" in connector.circuit.reason
    calls = len(stub.calls("skills.list"))
    assert connector.sync_skills(store) is None and len(stub.calls("skills.list")) == calls
    stub.violations.clear()  # the stub reports the malformed answers it was told to send


def test_the_token_can_come_from_a_keyring_service(project, stub, monkeypatch):
    seen = []
    fake = types.SimpleNamespace(get_password=lambda service, name: seen.append((service, name)) or TOKEN)
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.delenv("FORGE_MOS_TOKEN")
    extra_cfg = config_text(stub, stub.url).replace(
        "timeout_seconds = 2", 'timeout_seconds = 2\ntoken_keyring = "agent-factory"'
    )
    connector = connectors.load(parse_config(project, extra_cfg))
    assert connector.sync_skills(Store(project, max_cycles=3)) == 0
    assert seen == [("agent-factory", "FORGE_MOS_TOKEN")]


@pytest.mark.parametrize(
    "line, message",
    [
        ('base_url = "ftp://mos.example"', "must be an http"),
        ('base_url = "https://user:pw@mos.example"', "without credentials"),
        ('base_url = "https://mos.example/?x=1"', "without credentials or a query"),
    ],
)
def test_the_base_url_must_be_plain_http_or_https(project, line, message):
    text = f'[connectors.mahmoud-os]\nenabled = true\nproject_id = "{PID}"\n{line}\n'
    with pytest.raises(ConfigError, match=message):
        parse_config(project, text)


def test_an_enabled_connector_needs_the_project_uuid(project):
    text = '[connectors.mahmoud-os]\nenabled = true\nproject_id = "demo"\nbase_url = "https://mos.example"\n'
    with pytest.raises(ConfigError, match="project_id must be the Mahmoud OS project's UUID"):
        parse_config(project, text)


def test_the_mahmoud_os_skill_source_has_no_path(project):
    with pytest.raises(ConfigError, match="connector serves this source"):
        parse_config(project, '[skills.source.mahmoud-os]\npath = "elsewhere"\n')


# ---------------------------------------------------------------- M2: the JEV adapter's payload and mapping


def test_the_built_in_floor_is_walked_and_the_stricter_end_wins(project):
    text = (
        "[jev]\ndefault_template = 'lean'\n"
        "[jev.templates.lean]\norder = 30\nupgrade_if = { lines_changed = 10 }\nupgrade_to = 'top'\n"
        "[jev.templates.mid]\norder = 20\nupgrade_if = { files_changed = 5 }\nupgrade_to = 'high'\n"
        "[jev.templates.high]\norder = 10\npanel_extra = ['reviewer-security']\n"
        "[jev.templates.top]\norder = 5\npanel_extra = ['reviewer-tests']\n"
    )
    cfg = parse_config(project, text)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "docs: a", "body")
    builtin = jev.build_snapshot(cfg, jev.Choice("lean", "default"), facts())
    snap = jev.connector_route(cfg, store, ticket, facts(), builtin, "mid")
    assert snap["template"] == "mid" and snap["floor"] == {"template": "lean", "mapped": "mid"}
    assert jev.upgrade_hops(snap, jev.Diffstat(5, 1, ("a",)))[2] == []  # neither chain fires
    current, effective, hops = jev.upgrade_hops(snap, jev.Diffstat(50, 9, ("a",)))
    assert current == "top"  # both fire: the built-in end (order 5) is stricter than the mapped one (order 10)
    assert [(h["from"], h["to"], h.get("chain")) for h in hops] == [
        ("mid", "high", "mapped"),
        ("lean", "top", "built-in"),
    ]
    assert effective["panel_extra"] == ["reviewer-security", "reviewer-tests"] and effective["template"] == "top"
    assert jev.upgrade_hops(snap, jev.Diffstat(1, 9, ("a",)))[0] == "high"  # only the mapped chain fires


def test_when_both_chains_fire_the_winning_template_keeps_its_own_limits(project):
    text = (
        "[groups.weak]\nmembers = [{ name = 'w', runtime = 'claude', model = 'haiku' }]\n"
        "[groups.strong]\nmembers = [{ name = 's', runtime = 'claude', model = 'opus' }]\n"
        "[jev]\ndefault_template = 'lean'\n"
        "[jev.templates.lean]\norder = 30\nupgrade_if = { lines_changed = 10 }\nupgrade_to = 'top'\n"
        "[jev.templates.mid]\norder = 20\nupgrade_if = { files_changed = 5 }\nupgrade_to = 'highest'\n"
        "[jev.templates.top]\norder = 5\nbudget = { usd = 1.0, attempts = 10 }\nmax_cycles = 1\nskills_max = 1\n"
        "groups = { signer = 'weak' }\n"
        "[jev.templates.highest]\norder = 1\nbudget = { usd = 2.5, attempts = 50 }\nmax_cycles = 3\nskills_max = 6\n"
        "groups = { signer = 'strong' }\n"
    )
    cfg = parse_config(project, text)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "docs: a", "body")
    builtin = jev.build_snapshot(cfg, jev.Choice("lean", "default"), facts())
    snap = jev.connector_route(cfg, store, ticket, facts(), builtin, "mid")
    current, effective, hops = jev.upgrade_hops(snap, jev.Diffstat(50, 9, ("a",)))
    assert current == "highest" and [h["to"] for h in hops] == ["highest", "top"]
    assert effective["template"] == "highest"
    assert effective["budget"] == {"usd": 2.5, "attempts": 50} and effective["max_cycles"] == 3
    assert effective["groups"] == {"signer": "strong"} and effective["skills_max"] == 6


def test_each_chain_keeps_its_own_upgrade_cursor_across_cycles(project):
    text = (
        "[jev]\ndefault_template = 'lean'\n"
        "[jev.templates.lean]\norder = 30\nupgrade_if = { lines_changed = 10 }\nupgrade_to = 'top'\n"
        "[jev.templates.mid]\norder = 20\nupgrade_if = { files_changed = 5 }\nupgrade_to = 'highest'\n"
        "[jev.templates.top]\norder = 5\npanel_extra = ['reviewer-tests']\n"
        "[jev.templates.highest]\norder = 1\npanel_extra = ['reviewer-security']\n"
    )
    cfg = parse_config(project, text)
    store = Store(project, max_cycles=3)
    ticket = store.create_ticket("adhoc", "1", "docs: a", "body")
    builtin = jev.build_snapshot(cfg, jev.Choice("lean", "default"), facts())
    ticket = jev.save_route(cfg, store, ticket, jev.connector_route(cfg, store, ticket, facts(), builtin, "mid"))
    jev.upgrade(cfg, store, ticket, jev.Diffstat(50, 1, ("a",)))  # cycle 1: only the built-in chain fires
    route = store.get(ticket.id).route
    assert route["template"] == "top" and route["floor"] == {"template": "top", "mapped": "mid"}
    jev.upgrade(cfg, store, store.get(ticket.id), jev.Diffstat(50, 9, ("a",)))  # cycle 2: the mapped chain fires
    route = store.get(ticket.id).route
    assert route["template"] == "highest" and route["floor"] == {"template": "top", "mapped": "highest"}
    assert route["effective"]["panel_extra"] == ["reviewer-tests", "reviewer-security"]


def test_the_bridge_request_carries_title_and_facts_and_the_body_only_with_send_body(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: rotate keys", "SECRET BODY TEXT")
    payload = connector.bridge_request(ticket, facts(), "SECRET BODY TEXT")
    assert payload["raw_input"] == "fix: rotate keys\nrisk=medium surfaces=security type=feature size=m labels=none"
    assert payload["request_metadata"]["surfaces"] == ["security"] and payload["correlation_id"] == ticket.id
    sending = connectors.load(
        parse_config(
            project, config_text(stub, stub.url).replace("timeout_seconds = 2", "timeout_seconds = 2\nsend_body = true")
        )
    )
    assert sending.bridge_request(ticket, facts(), "SECRET BODY TEXT")["raw_input"].endswith("\n\nSECRET BODY TEXT")


def test_only_an_automated_mapped_workflow_names_a_template(project, stub):
    connector, _ = make(project, stub)
    connector.settings = connector.settings.__class__(
        **{**connector.settings.__dict__, "workflow_template": {"security-change": "critical", "abc": "lean"}}
    )
    explained = "Keyword match routed to workflow 'security-change-v3'."
    assert connector.map_workflow({"tier": "automated", "explanation": explained}) == ("critical", "security-change")
    assert connector.map_workflow({"tier": "automated", "planned_workflow_id": "abc"}) == ("lean", "abc")
    assert connector.map_workflow({"tier": "assisted", "explanation": explained}) == (None, None)
    unmapped = "Keyword match routed to workflow 'other-v1'."
    assert connector.map_workflow({"tier": "automated", "explanation": unmapped}) == (None, "other")


# ---------------------------------------------------------------- M3: skills


def test_project_skills_land_in_the_cache_and_a_failed_sync_empties_it(project, stub):
    stub.skills = [
        {**_skill(stub, "deploy-checklist", "How we deploy\nsafely", {"body": "# Deploy\nStep 1"})},
        _skill(stub, "no-body", "Only a description", {"other": 1}),
        _skill(stub, "Bad Name", "skipped", None),
        _skill(stub, "deploy-checklist", "duplicate", None),
    ]
    connector, store = make(project, stub)
    assert connector.sync_skills(store) == 2
    cache = project / ".forge" / "state" / "connectors" / "mahmoud-os" / "skills"
    assert sorted(p.name for p in cache.iterdir()) == ["deploy-checklist", "no-body"]
    text = (cache / "deploy-checklist" / "SKILL.md").read_text(encoding="utf-8")
    assert text == "---\nname: deploy-checklist\ndescription: How we deploy safely\n---\n# Deploy\nStep 1"
    from agent_factory.ext.skills import split_frontmatter

    # delivery sends the body only: a description-only skill delivers its description
    _, body = split_frontmatter((cache / "no-body" / "SKILL.md").read_text(encoding="utf-8"))
    assert body.strip() == "Only a description"
    assert store.events(None, "connector.skills")[-1]["data"]["skipped"] == ["Bad Name", "deploy-checklist"]
    stub.overrides["skills.list"] = (500, {"detail": "down"})
    assert connector.sync_skills(store) is None and not cache.exists()


def _skill(stub: MosStub, name: str, description: str, config: dict | None) -> dict:
    from mos_stub import skill

    return skill(stub.project_id, name, description, config)


# ---------------------------------------------------------------- M4: escalations, decisions and the outbox


def _needs_owner(store: Store, title: str = "fix: login") -> object:
    ticket = store.create_ticket("adhoc", title, title, "body")
    return store.move(ticket.id, "needs-owner", "signer escalated: unsure about the migration")


def test_a_needs_owner_entry_becomes_one_governance_decision(project, stub):
    connector, store = make(project, stub)
    ticket = _needs_owner(store)
    connector.sync(store)
    connector.sync(store)
    [call] = stub.calls("decision.create")
    body = call["body"]
    assert body["name"] == f"{ticket.id}: fix: login" and body["action"] == "forge:needs-owner"
    assert body["details"] == {"ticket": ticket.id, "phase": "triage", "resume_phase": "triage", "pr": ""}
    assert body["scope"] == "signer escalated: unsure about the migration" and body["project_id"] == stub.project_id


@pytest.mark.parametrize("status, phase", [("approved", "triage"), ("denied", "declined")])
def test_an_owner_decision_in_mahmoud_os_resumes_or_declines_the_ticket(project, stub, status, phase):
    connector, store = make(project, stub)
    ticket = _needs_owner(store)
    assert connector.sync(store) == []  # pending
    stub.decide(next(iter(stub.decisions)), status, "looks fine" if status == "approved" else "not now")
    [decision] = connector.sync(store)
    assert connector.apply(store, decision) == phase
    moved = store.get(ticket.id)
    assert moved.phase == phase
    event = store.last_event(ticket.id, "owner.remote-decision")["data"]
    assert (event["status"], event["to"]) == (status, phase)
    if status == "denied":
        assert moved.note == "declined in Mahmoud OS by user_owner: not now"


def test_decisions_are_ignored_without_accept_decisions_or_without_escalations(project, stub):
    for change in ("accept_decisions = false", 'use = ["jev", "skills"]'):
        text = config_text(stub, stub.url).replace("timeout_seconds = 2", "timeout_seconds = 2\n" + change)
        connector = connectors.load(parse_config(project, text))
        store = Store(project, max_cycles=3)
        _needs_owner(store, f"fix: {change}")
        connector.sync(store)
        for decision_id in list(stub.decisions):
            stub.decide(decision_id, "approved")
        assert connector.sync(store) == []
        assert stub.calls("decision.get") == []
        store.close()


def test_a_stale_decision_never_acts_after_the_ticket_left_and_reentered_needs_owner(project, stub):
    connector, store = make(project, stub)
    ticket = _needs_owner(store)
    connector.sync(store)
    first = next(iter(stub.decisions))
    stub.decide(first, "approved")
    [decision] = connector.sync(store)
    store.move(ticket.id, "triage", "owner retried locally")
    store.move(ticket.id, "needs-owner", "stuck again")
    assert connector.apply(store, decision) is None
    assert store.get(ticket.id).phase == "needs-owner"
    connector.sync(store)
    assert len(stub.decisions) == 2  # the new entry is escalated again


def test_an_outage_queues_the_escalation_and_a_later_run_delivers_it(project, stub):
    connector, store = make(project, stub)
    ticket = _needs_owner(store)
    stub.failures["decision.create"] = [503]
    connector.sync(store)
    assert [j.id for j in base.pending(store)] == [f"escalation:{ticket.id}:{needs_owner_entry(store, ticket.id)}"]
    later, _ = make(project, stub)  # a new run: a fresh connector and circuit
    later.sync(store)
    assert base.pending(store) == [] and len(stub.decisions) == 1
    assert [e["kind"] for e in store.events(ticket.id) if e["kind"].startswith("connector.")] == [
        "connector.queued",
        "connector.failed",
        "connector.delivered",
    ]


def test_an_escalation_is_dropped_when_the_ticket_left_needs_owner_before_delivery(project, stub):
    connector, store = make(project, stub)
    ticket = _needs_owner(store)
    stub.failures["decision.create"] = [503]
    connector.sync(store)
    store.move(ticket.id, "triage", "owner retried locally")
    make(project, stub)[0].sync(store)
    assert stub.decisions == {} and base.pending(store) == []
    assert "left this needs-owner entry" in store.events(None, "connector.abandoned")[0]["data"]["reason"]


def test_an_open_circuit_polls_nothing_and_logs_no_fallback_per_ticket(project, stub):
    connector, store = make(project, stub)
    _needs_owner(store, "fix: a")
    _needs_owner(store, "fix: b")
    connector.sync(store)  # escalates both and polls both (pending)
    stub.overrides["decision.get"] = (503, {"detail": "down"})
    for _ in range(4):
        connector.sync(store)
    assert connector.circuit.open and len(stub.calls("decision.get")) == 2 + 3
    assert len(store.events(None, "connector.fallback")) == 3


@pytest.mark.parametrize("status", [502, 504])
def test_a_gateway_error_after_a_committed_create_is_not_repeated(project, stub, status):
    connector, store = make(project, stub)
    _needs_owner(store)
    stub.lost["decision.create"] = [status]  # Mahmoud OS created the decision; the gateway answered with an error
    connector.sync(store)
    make(project, stub)[0].sync(store)
    assert len(stub.decisions) == 1 and len(stub.calls("decision.create")) == 1
    assert "not repeated" in store.events(None, "connector.abandoned")[0]["data"]["reason"]


def test_a_queued_write_is_abandoned_after_five_failures(project, stub):
    _, store = make(project, stub)
    _needs_owner(store)
    stub.overrides["decision.create"] = (503, {"detail": "down"})
    for _ in range(5):
        connector, _ = make(project, stub)
        connector.flush(store) if base.pending(store) else connector.sync(store)
    assert base.pending(store) == []
    assert "gave up after 5 failures" in store.events(None, "connector.abandoned")[0]["data"]["reason"]


def test_a_create_whose_outcome_is_unknown_is_not_repeated(project, stub):
    connector, store = make(project, stub)
    _needs_owner(store)
    stub.delays["decision.create"] = 3  # longer than timeout_seconds = 2: the server created it, the client gave up
    connector.sync(store)
    assert base.pending(store) == []
    assert "not repeated" in store.events(None, "connector.abandoned")[0]["data"]["reason"]
    stub.delays.clear()
    make(project, stub)[0].sync(store)
    assert len(stub.calls("decision.create")) == 1


def test_an_auth_failure_defers_a_queued_write_without_counting_it(project, stub, monkeypatch):
    _, store = make(project, stub)
    _needs_owner(store)
    monkeypatch.setenv("FORGE_MOS_TOKEN", "tok-expired")
    for _ in range(6):
        make(project, stub)[0].sync(store)
    assert len(base.pending(store)) == 1 and store.events(None, "connector.abandoned") == []
    monkeypatch.setenv("FORGE_MOS_TOKEN", TOKEN)
    make(project, stub)[0].sync(store)
    assert base.pending(store) == [] and len(stub.decisions) == 1


# ---------------------------------------------------------------- M4: council mirror


def _ballots() -> list[Ballot]:
    return [
        Ballot("s1", "solution-architect", "APPROVE", member="claude:opus", text="Design holds."),
        Ballot("s2", "qa-lead", "CHANGES", ("tests",), member="claude:opus", text="x" * 5000),
        Ballot("s3", "product-owner", "APPROVE", advisory=True, member="opencode:free"),
    ]


def test_a_council_is_mirrored_in_perspectives_mode_through_the_forward_only_stages(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "feat: billing", "body")
    outcome = CouncilOutcome("CHANGES", {"approve": 1, "changes": 1}, ("qa-lead",))
    assert connector.mirror_council(store, ticket, outcome, _ballots(), "c1-1")
    assert not connector.mirror_council(store, ticket, outcome, _ballots(), "c1-1")  # queued once
    connector.flush(store)
    [council] = stub.councils.values()
    create = stub.calls("council.create")[0]["body"]
    assert create["mode"] == "perspectives" and "model_routes" not in create
    assert [s["model"] for s in create["seats"]] == ["claude:opus", "claude:opus", "opencode:free"]  # shared route
    assert create["seats"][2]["label"] == "product-owner (advisory)"
    stages = [c["body"].get("stage") for c in stub.calls("council.update")]
    assert stages == [None, "synthesis", "complete"]
    assert council["stage"] == "complete" and council["status"] == "completed"
    assert len(council["seats"][1]["opinion"]) == 4000 and council["seats"][1]["status"] == "opinion"
    assert council["synthesis"].startswith("Outcome: CHANGES\nTally: approve=1, changes=1\nDissent: qa-lead")


def test_a_mirror_interrupted_after_create_resumes_without_a_second_council(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "feat: billing", "body")
    connector.mirror_council(store, ticket, CouncilOutcome("APPROVE"), _ballots(), "c1-1")
    stub.failures["council.update"] = [504]  # the council exists; its first PATCH fails
    connector.flush(store)
    assert len(base.pending(store)) == 1 and len(stub.councils) == 1
    make(project, stub)[0].flush(store)
    assert base.pending(store) == [] and len(stub.calls("council.create")) == 1
    assert next(iter(stub.councils.values()))["stage"] == "complete"


# ---------------------------------------------------------------- M5: allowance


def test_a_remote_denial_releases_the_reservation_before_the_caller_exits(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    _, rid = connector.reserve(store, ticket, 1.0)
    store.move(ticket.id, "needs-owner", "stuck")
    connector.sync(store)
    stub.decide(next(iter(stub.decisions)), "denied")
    assert [phase for _, phase in connector.settle(store, connector.sync(store))] == ["declined"]
    assert stub.reservations[rid]["status"] == "released" and base.pending(store) == []


def test_a_reservation_whose_answer_timed_out_is_recorded_for_the_owner(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    stub.delays["allowance.reserve"] = 3  # Mahmoud OS reserved the units; the answer came after timeout_seconds
    assert connector.reserve(store, ticket, 1.0) == ("fallback", None)
    [remote] = stub.reservations.values()
    [unknown] = [e["data"] for e in store.events(ticket.id, "connector.allowance-unknown")]
    assert unknown["invocation_id"] == remote["invocation_id"] and unknown["units"] == remote["units"] == 100
    data = connectors.status(connector.cfg, store)
    assert data["unreconciled_reservations"] == [
        {"ticket": ticket.id, "ledger_id": stub.ledger_id, "units": 100, "invocation_id": remote["invocation_id"]}
    ]


def test_a_reservation_is_held_once_and_released_when_the_ticket_finishes(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    status, rid = connector.reserve(store, ticket, 2.5)
    assert status == "reserved" and stub.calls("allowance.reserve")[0]["body"]["units"] == 250
    assert connector.reserve(store, ticket, 2.5) == ("held", rid)
    connector.sync(store)
    assert stub.reservations[rid]["status"] == "reserved"
    store.move(ticket.id, "declined", "no")
    connector.sync(store)
    assert stub.reservations[rid]["status"] == "released"
    connector.sync(store)
    assert len(stub.calls("allowance.release")) == 1


def test_a_validation_422_on_reserve_is_a_connector_failure_not_budget_exhausted(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    stub.overrides["allowance.reserve"] = (422, {"detail": [{"loc": ["path", "ledger_id"], "msg": "bad uuid"}]})
    assert connector.reserve(store, ticket, 1.0) == ("fallback", None)
    assert connector.circuit.failures == 1 and store.events(ticket.id, "connector.allowance-refused") == []


def test_an_enabled_allowance_needs_the_ledger_uuid(project):
    text = (
        f'[connectors.mahmoud-os]\nenabled = true\nproject_id = "{PID}"\nbase_url = "https://mos.example"\n'
        '[connectors.mahmoud-os.allowance]\nledger_id = "not-a-uuid"\n'
    )
    with pytest.raises(ConfigError, match="ledger_id must be the Mahmoud OS allowance ledger's UUID"):
        parse_config(project, text)


def test_an_insufficient_allowance_is_budget_exhausted_and_not_a_connector_failure(project, stub):
    stub.allowance_units = 100
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    status, reason = connector.reserve(store, ticket, 3.0)
    assert status == "exhausted" and reason.startswith("budget exhausted:") and "300 units" in reason
    assert connector.circuit.failures == 0 and store.events(None, "connector.fallback") == []


def test_a_release_of_an_already_released_reservation_counts_as_done(project, stub):
    connector, store = make(project, stub)
    ticket = store.create_ticket("adhoc", "1", "fix: a", "body")
    _, rid = connector.reserve(store, ticket, 1.0)
    stub.reservations[rid]["status"] = "released"
    store.move(ticket.id, "declined", "no")
    connector.sync(store)
    assert base.pending(store) == [] and base.delivered(store, ticket.id, f"release:{rid}") == {"already": 409}

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Contract tests against the vendored Mahmoud OS OpenAPI subset (tests/fixtures/mahmoud_os/openapi.json).

No live calls: the subset is refreshed by scripts/refresh_mos_openapi.py from a Mahmoud OS checkout or document.
Checked here: every operation the connector calls exists with the same parameters, every request body the connector
builds validates against the operation's request schema, and every response shape the adapters read is required by
the response schema (so a valid Mahmoud OS answer always has what the connector reads).
"""

from __future__ import annotations

import importlib.util
import json
import re
import urllib.error
from pathlib import Path

import pytest
from mos_stub import DOC, OPENAPI, request_schema, resolve, response_schema, validate

from agent_factory import connectors
from agent_factory.config import parse_config
from agent_factory.connectors.mahmoud_os import OPERATIONS
from agent_factory.ext import jev
from agent_factory.ext.protocols import Ballot, CouncilOutcome
from agent_factory.state import Store

ROOT = Path(__file__).resolve().parents[2]
PROJECT_ID = "6f1c1a3e-2b6f-4b8e-9d55-0d6c1d1b9a10"
LEDGER_ID = "0a7c55a4-3a7d-4a51-8f3e-0c4a3f6a2e11"
SUCCESS = {"POST": ("201", "200"), "GET": ("200",), "PATCH": ("200",)}


def _refresh_module():
    spec = importlib.util.spec_from_file_location("refresh_mos_openapi", ROOT / "scripts" / "refresh_mos_openapi.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def connector(tmp_path):
    text = (
        f'[connectors.mahmoud-os]\nenabled = true\nbase_url = "https://mos.example"\nproject_id = "{PROJECT_ID}"\n'
        f'send_body = true\n[connectors.mahmoud-os.allowance]\nledger_id = "{LEDGER_ID}"\n'
    )
    project = tmp_path / "p"
    (project / ".forge").mkdir(parents=True)
    return connectors.load(parse_config(project, text)), Store(project, max_cycles=3)


def test_the_vendored_subset_names_its_source_and_carries_the_header():
    assert DOC["_copyright"].startswith("Copyright (c) 2026 Mahmoud Said Hassan")
    assert DOC["_source"].startswith("Mahmoud OS ") and DOC["openapi"].startswith("3.")


@pytest.mark.parametrize("op", sorted(OPERATIONS))
def test_every_operation_the_connector_calls_exists_with_its_path_parameters(op):
    method, path = OPERATIONS[op]
    operation = DOC["paths"][path][method.lower()]
    declared = {p["name"] for p in operation.get("parameters", []) if p["in"] == "path"}
    assert declared == set(re.findall(r"\{(\w+)\}", path))
    assert any(code in operation["responses"] for code in SUCCESS[method])


def test_the_subset_is_exactly_the_connector_operations_and_a_refresh_is_a_fixed_point():
    vendored = {(m.upper(), p) for p, ops in DOC["paths"].items() for m in ops}
    assert vendored == set(OPERATIONS.values())
    again = _refresh_module().subset(DOC, DOC["_source"])
    assert again["paths"] == DOC["paths"] and again["components"] == DOC["components"]
    assert json.loads(OPENAPI.read_text(encoding="utf-8")) == DOC


def test_a_refresh_fails_when_mahmoud_os_drops_an_operation():
    document = json.loads(json.dumps(DOC))
    del document["paths"]["/api/v1/governance/decisions"]
    with pytest.raises(SystemExit, match="POST /api/v1/governance/decisions"):
        _refresh_module().subset(document, "test")


def test_a_refresh_from_a_url_never_follows_a_redirect_with_the_token(monkeypatch):
    from mos_stub import MosStub

    target, origin = MosStub(token="t"), MosStub(token="t")
    target_url, origin_url = target.start(), origin.start()

    def redirect(handler, op, status, body):
        handler.send_response(302)
        handler.send_header("Location", target_url + "/openapi.json")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    origin._send = redirect
    monkeypatch.setenv("FORGE_MOS_TOKEN", "tok-refresh-SECRET")
    try:
        with pytest.raises(urllib.error.HTTPError) as raised:
            _refresh_module()._from_source(origin_url + "/openapi.json")
        assert raised.value.code == 302
        assert origin.requests[0]["authorization"] == "Bearer tok-refresh-SECRET" and target.requests == []
    finally:
        origin.stop()
        target.stop()


def test_every_request_body_the_connector_builds_matches_the_request_schemas(connector):
    mos, store = connector
    ticket = store.create_ticket("adhoc", "1", "fix: " + "long title " * 40, "body " * 100)
    facts = jev.Facts(risk="high", surfaces=("security", "data"), labels=("billing",))
    bodies = {"bridge.create": [mos.bridge_request(ticket, facts, store.get_body(ticket.id))]}
    store.move(ticket.id, "needs-owner", "x" * 9000)
    mos.queue_escalations(store)
    ballots = [Ballot(f"s{n}", "solution-architect " * 10, "APPROVE", member="claude:opus " * 30) for n in range(14)]
    mos.mirror_council(store, store.get(ticket.id), CouncilOutcome("APPROVE", {"approve": 14}), ballots, "c1")
    jobs = {e["data"]["op"]: e["data"]["payload"] for e in store.events(None, "connector.queued")}
    bodies["decision.create"] = [jobs["decision.create"]["body"]]
    mirror = jobs["council.mirror"]
    bodies["council.create"] = [mirror["create"]]
    bodies["council.update"] = [mirror["opinions"], mirror["synthesis"], mirror["complete"]]
    bodies["allowance.reserve"] = [{"ledger_id": LEDGER_ID, "units": 300}]
    for op, items in bodies.items():
        for body in items:
            assert validate(request_schema(op), body) == [], op
    assert len(mirror["create"]["seats"]) == 12  # CouncilCreate.seats maxItems


@pytest.mark.parametrize(
    "op, status, keys",
    [
        ("bridge.create", 201, {"id"}),
        ("bridge.classify", 200, {"id"}),
        ("decision.create", 201, {"id", "status"}),
        ("decision.get", 200, {"id", "status", "decision_reason", "decided_by"}),
        ("council.create", 201, {"id"}),
        ("allowance.reserve", 201, {"id", "units", "status"}),
        ("project.get", 200, {"id", "name"}),
    ],
)
def test_every_field_an_adapter_reads_is_required_by_the_response_schema(op, status, keys):
    schema = resolve(response_schema(op, status))
    assert keys <= set(schema["required"]), op


def test_list_responses_are_lists_of_the_read_schemas_the_adapters_expect():
    skills = response_schema("skills.list", 200)
    assert skills["type"] == "array" and {"name", "project_id"} <= set(resolve(skills["items"])["required"])
    item = resolve(skills["items"])["properties"]
    assert {"description", "config"} <= set(item)
    workflows = response_schema("workflows.list", 200)
    assert workflows["type"] == "array" and "name" in resolve(workflows["items"])["required"]


def test_the_allowance_reserve_body_needs_the_ledger_id_twice_as_mahmoud_os_requires():
    assert {"ledger_id", "units"} <= set(resolve(request_schema("allowance.reserve"))["required"])


def test_council_seats_and_stages_follow_the_schema_enums():
    update = resolve(request_schema("council.update"))
    stages = update["properties"]["stage"]["anyOf"][0]["enum"]
    assert stages[:4] == ["opinions", "critiques", "synthesis", "complete"]
    assert "action" in update["required"]
    seat = resolve(DOC["components"]["schemas"]["CouncilSeat"])
    assert "opinion" in seat["properties"]["status"]["enum"] and seat["properties"]["opinion"]["maxLength"] == 4000

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""A stub Mahmoud OS API built from the vendored OpenAPI subset (tests/fixtures/mahmoud_os/openapi.json).

Every request body the connector sends is validated against the operation's request schema, and every response the
stub sends against the operation's response schema; any mismatch is recorded in `stub.violations` (the contract
tests assert it stays empty). Only the operations in `agent_factory.connectors.mahmoud_os.OPERATIONS` exist.
Authentication: `Authorization: Bearer <stub.token>` (re-read per request, so tests can rotate it) or 401.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from agent_factory.connectors.mahmoud_os import OPERATIONS

OPENAPI = Path(__file__).resolve().parent / "mahmoud_os" / "openapi.json"
DOC: dict[str, Any] = json.loads(OPENAPI.read_text(encoding="utf-8"))
UUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
STAGES = ("opinions", "critiques", "synthesis", "complete", "cancelled")


# ---------------------------------------------------------------------------------------------------------------
# A small JSON Schema checker for the keywords the Mahmoud OS (FastAPI / pydantic) document uses.


def resolve(schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = DOC["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
    return schema


def _type_ok(kind: str, value: Any) -> bool:
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, int | float) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }[kind]


def validate(schema: dict[str, Any], value: Any, where: str = "$") -> list[str]:
    schema = resolve(schema)
    if "anyOf" in schema:
        options = [validate(option, value, where) for option in schema["anyOf"]]
        return [] if any(not errors for errors in options) else [f"{where}: matches no anyOf option ({options})"]
    errors: list[str] = []
    kind = schema.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(_type_ok(k, value) for k in kinds):
            return [f"{where}: expected {kind}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: {value!r} not in {schema['enum']}")
    if isinstance(value, str):
        if len(value) > schema.get("maxLength", len(value)) or len(value) < schema.get("minLength", 0):
            errors.append(f"{where}: length {len(value)} outside the schema bounds")
        if schema.get("format") == "uuid" and not UUID.match(value):
            errors.append(f"{where}: {value!r} is not a uuid")
        if schema.get("format") == "date-time":
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                errors.append(f"{where}: {value!r} is not a date-time")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{where}: {value} > maximum")
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{where}: {value} < minimum")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{where}: {value} <= exclusiveMinimum")
    if isinstance(value, list):
        if len(value) > schema.get("maxItems", len(value)) or len(value) < schema.get("minItems", 0):
            errors.append(f"{where}: {len(value)} items outside the schema bounds")
        for n, item in enumerate(value):
            errors += validate(schema.get("items", {}), item, f"{where}[{n}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        errors += [f"{where}: missing {key!r}" for key in schema.get("required", []) if key not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                errors += validate(properties[key], item, f"{where}.{key}")
            elif extra is False:
                errors.append(f"{where}: unexpected key {key!r}")
            elif isinstance(extra, dict):
                errors += validate(extra, item, f"{where}.{key}")
    return errors


def operation(op: str) -> dict[str, Any]:
    method, path = OPERATIONS[op]
    return DOC["paths"][path][method.lower()]


def request_schema(op: str) -> dict[str, Any] | None:
    body = operation(op).get("requestBody")
    return body["content"]["application/json"]["schema"] if body else None


def response_schema(op: str, status: int) -> dict[str, Any] | None:
    found = operation(op)["responses"].get(str(status))
    return (found or {}).get("content", {}).get("application/json", {}).get("schema") if found else None


# ---------------------------------------------------------------------------------------------------------------
# Response bodies shaped like the vendored read schemas


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def project(project_id: str) -> dict[str, Any]:
    stamp = now()
    return {"id": project_id, "name": "demo project", "owner_id": "user_1", "created_at": stamp, "updated_at": stamp}


def workflow(name: str) -> dict[str, Any]:
    stamp = now()
    return {
        "id": new_id(),
        "name": name,
        "owner_id": "user_1",
        "is_template": False,
        "created_at": stamp,
        "updated_at": stamp,
        "nodes": [],
        "edges": [],
    }


def skill(project_id: str, name: str, description: str | None, config: dict | None) -> dict[str, Any]:
    stamp = now()
    return {
        "id": new_id(),
        "project_id": project_id,
        "name": name,
        "description": description,
        "config": config,
        "created_at": stamp,
        "updated_at": stamp,
    }


class MosStub:
    def __init__(self, token: str = "stub-token-1", project_id: str | None = None):
        self.token = token
        self.project_id = project_id or new_id()
        self.ledger_id = new_id()
        self.requests: list[dict[str, Any]] = []
        self.violations: list[str] = []
        self.overrides: dict[str, tuple[int, Any]] = {}  # op -> (status, body) answered instead
        self.failures: dict[str, list[int]] = {}  # op -> statuses answered first, one per call, then normal
        self.lost: dict[str, list[int]] = {}  # op -> statuses answered AFTER the operation ran, one per call
        self.delays: dict[str, float] = {}  # op -> seconds to wait before answering (after the operation ran)
        self.tier = "automated"
        self.explanation = "Keyword match routed to workflow 'security-change-v1'."
        self.planned_workflow_id: str | None = new_id()
        self.workflow_names = ["security-change", "release-notes"]
        self.skills: list[dict[str, Any]] = []
        self.allowance_units = 10_000
        self.bridge: dict[str, dict[str, Any]] = {}
        self.councils: dict[str, dict[str, Any]] = {}
        self.decisions: dict[str, dict[str, Any]] = {}
        self.reservations: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        self.routes = [
            (op, method, re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path) + "$"))
            for op, (method, path) in OPERATIONS.items()
        ]

    # -- lifecycle ---------------------------------------------------------------------------------------------

    def start(self) -> str:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
                pass

            def _handle(self) -> None:
                stub.dispatch(self)

            do_GET = do_POST = do_PATCH = do_DELETE = _handle  # noqa: N815 - stdlib naming

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()

    def calls(self, op: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["op"] == op]

    # -- dispatch ----------------------------------------------------------------------------------------------

    def dispatch(self, handler: BaseHTTPRequestHandler) -> None:
        parts = urlsplit(handler.path)
        method = handler.command
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        match = next(
            ((op, m.groupdict()) for op, verb, rx in self.routes if verb == method and (m := rx.match(parts.path))),
            None,
        )
        record = {
            "op": match[0] if match else None,
            "method": method,
            "path": parts.path,
            "query": {k: v[0] for k, v in parse_qs(parts.query).items()},
            "authorization": handler.headers.get("Authorization"),
            "body": body,
        }
        with self._lock:
            self.requests.append(record)
        if match is None:
            return self._send(handler, None, 404, {"detail": "Not Found"})
        op, params = match
        if handler.headers.get("Authorization") != f"Bearer {self.token}":
            return self._send(handler, op, 401, {"detail": "Invalid token"})
        schema = request_schema(op)
        if schema is not None:
            problems = validate(schema, body)
            if problems:
                self.violations += [f"{op} request: {p}" for p in problems]
                return self._send(
                    handler, op, 422, {"detail": [{"loc": ["body"], "msg": p, "type": "value_error"} for p in problems]}
                )
        if op in self.overrides:
            status, answer = self.overrides[op]
            return self._send(handler, op, status, answer)
        with self._lock:
            queued = self.failures.get(op)
            failure = queued.pop(0) if queued else None
        if failure is not None:
            return self._send(handler, op, failure, {"detail": "stub failure"})
        with self._lock:
            status, answer = getattr(self, "op_" + op.replace(".", "_"))(params, record["query"], body)
            lost = self.lost.get(op)
            replaced = lost.pop(0) if lost else None
        if replaced is not None:  # the operation ran, but a gateway answers with an error
            return self._send(handler, op, replaced, {"detail": "gateway error"})
        time.sleep(self.delays.get(op, 0))
        try:
            self._send(handler, op, status, answer)
        except OSError:
            pass  # the client gave up (timeout test)

    def _send(self, handler: BaseHTTPRequestHandler, op: str | None, status: int, body: Any) -> None:
        if op is not None and 200 <= status < 300:
            schema = response_schema(op, status)
            if schema is None:
                self.violations.append(f"{op}: status {status} is not documented")
            else:
                self.violations += [f"{op} response: {p}" for p in validate(schema, body)]
        data = json.dumps(body).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    # -- operations --------------------------------------------------------------------------------------------

    def op_health(self, params, query, body):
        return 200, {"status": "ok"}

    def op_project_get(self, params, query, body):
        if params["project_id"] != self.project_id:
            return 404, {"detail": "Project not found"}
        return 200, project(self.project_id)

    def op_workflows_list(self, params, query, body):
        return 200, [workflow(name) for name in self.workflow_names]

    def op_bridge_create(self, params, query, body):
        rid = new_id()
        self.bridge[rid] = {
            "id": rid,
            "source": body["source"],
            "language": body.get("language", "en"),
            "correlation_id": body.get("correlation_id"),
            "raw_input": body["raw_input"],
            "request_metadata": body.get("request_metadata"),
            "status": "received",
            "created_at": now(),
        }
        return 201, self.bridge[rid]

    def op_bridge_classify(self, params, query, body):
        found = self.bridge.get(params["request_id"])
        if found is None:
            return 404, {"detail": "Bridge request not found"}
        found.update(
            tier=self.tier,
            classification=self.tier,
            explanation=self.explanation,
            planned_workflow_id=self.planned_workflow_id if self.tier == "automated" else None,
            status="classified",
        )
        return 200, found

    def op_skills_list(self, params, query, body):
        if query.get("project_id") != self.project_id:
            return 200, []
        return 200, self.skills

    def op_council_create(self, params, query, body):
        cid = new_id()
        stamp = now()
        self.councils[cid] = {
            "id": cid,
            "question": body["question"],
            "scope": body.get("scope", ""),
            "mode": body["mode"],
            "model_routes": body.get("model_routes", []),
            "seats": [
                {"status": "pending", "opinion": "", "critique": "", "rank": 1, "model": "", **s} for s in body["seats"]
            ],
            "stage": "opinions",
            "status": "running",
            "budget": body["budget"],
            "synthesis": "",
            "version": 1,
            "history": [],
            "created_at": stamp,
            "updated_at": stamp,
            "calls_used": 0,
            "execution_error": "",
            "call_budget": 0,
            "planned_calls": 0,
        }
        return 201, self.councils[cid]

    def op_council_update(self, params, query, body):
        council = self.councils.get(params["council_id"])
        if council is None:
            return 404, {"detail": "Council not found"}
        if council["stage"] in ("complete", "cancelled"):
            return 409, {"detail": f"Council is {council['stage']}; start a new council instead"}
        stage = body.get("stage")
        if stage is not None and stage != "cancelled" and STAGES.index(stage) < STAGES.index(council["stage"]):
            return 409, {"detail": f"Council cannot move back from {council['stage']} to {stage}"}
        for key in ("stage", "status", "synthesis"):
            if body.get(key) is not None:
                council[key] = body[key]
        if body.get("seats") is not None:
            council["seats"] = [{"critique": "", "rank": 1, "model": "", **s} for s in body["seats"]]
        council["version"] += 1
        council["updated_at"] = now()
        return 200, council

    def op_decision_create(self, params, query, body):
        did = new_id()
        stamp = now()
        self.decisions[did] = {
            "id": did,
            "project_id": body.get("project_id"),
            "name": body["name"],
            "description": body.get("description", ""),
            "status": "pending",
            "version": 1,
            "details": body.get("details", {}),
            "decided_by": None,
            "decided_at": None,
            "decision_reason": None,
            "created_at": stamp,
            "updated_at": stamp,
            "run_id": None,
            "node_id": None,
            "requested_by": "user_1",
            "action": body.get("action", ""),
            "scope": body.get("scope", ""),
            "destination": body.get("destination", ""),
            "expires_at": None,
        }
        return 201, self.decisions[did]

    def decide(self, decision_id: str, status: str, reason: str = "") -> None:
        with self._lock:
            self.decisions[decision_id].update(
                status=status, decided_by="user_owner", decided_at=now(), decision_reason=reason or None
            )

    def op_decision_get(self, params, query, body):
        found = self.decisions.get(params["decision_id"])
        return (200, found) if found else (404, {"detail": "Decision not found"})

    def op_allowance_ledger(self, params, query, body):
        if params["ledger_id"] != self.ledger_id:
            return 404, {"detail": "Ledger not found"}
        stamp = now()
        return 200, {
            "id": self.ledger_id,
            "scope": "project",
            "scope_id": self.project_id,
            "window_start": stamp,
            "window_end": stamp,
            "max_units": self.allowance_units,
            "used_units": 0,
            "reserved_units": sum(r["units"] for r in self.reservations.values() if r["status"] == "reserved"),
            "created_at": stamp,
        }

    def op_allowance_reserve(self, params, query, body):
        held = sum(r["units"] for r in self.reservations.values() if r["status"] == "reserved")
        if params["ledger_id"] != self.ledger_id:
            return 404, {"detail": "Ledger not found"}
        if held + body["units"] > self.allowance_units:
            return 422, {"detail": "Insufficient allowance"}
        rid = new_id()
        self.reservations[rid] = {
            "id": rid,
            "ledger_id": self.ledger_id,
            "units": body["units"],
            "invocation_id": body.get("invocation_id"),
            "status": "reserved",
            "created_at": now(),
        }
        return 201, self.reservations[rid]

    def op_allowance_release(self, params, query, body):
        found = self.reservations.get(params["reservation_id"])
        if found is None:
            return 404, {"detail": "Reservation not found"}
        if found["status"] != "reserved":
            return 409, {"detail": "Reservation is not active"}
        found.update(status="released", released_at=now())
        return 200, found

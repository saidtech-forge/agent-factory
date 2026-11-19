# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""`forge board`: a local, read-only HTML dashboard over the state database. No external assets."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_factory.doctor import open_db_readonly, parse_time
from agent_factory.opsutil import first_line, root_from_args

PHASE_ORDER = (
    "triage", "plan", "implement", "verify", "review", "signoff", "land",
    "needs-input", "needs-owner", "landed", "declined",
)  # fmt: skip
DEFAULT_PORT = 8765
CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src data:"


def _pick(row: dict[str, Any], *names: str) -> Any:
    return next((row[n] for n in names if n in row and row[n] not in (None, "")), None)


def _usage(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _attempt(row: dict[str, Any]) -> dict[str, Any]:
    usage = _usage(_pick(row, "usage", "usage_json"))
    started = parse_time(_pick(row, "started_at", "start", "start_time", "started"))
    ended = parse_time(_pick(row, "ended_at", "finished_at", "end", "end_time", "ended", "finished"))
    # The attempts.cost_usd column (schema v2) is NULL until a cost is normalised; then the CLI-reported usage counts.
    cost = _number(_pick(row, "cost_usd"))
    if cost is None:
        cost = _number(_pick({**row, **usage}, "cost_usd", "total_cost_usd", "cost"))
    tokens = _number(usage.get("total_tokens"))
    if tokens is None and any(k in usage for k in ("input_tokens", "output_tokens")):
        tokens = (_number(usage.get("input_tokens")) or 0) + (_number(usage.get("output_tokens")) or 0)
    return {
        "id": _pick(row, "id", "attempt_id"),
        "role": _pick(row, "role"),
        "runtime": _pick(row, "runtime"),
        "model": _pick(row, "model"),
        "member": _pick(row, "member"),
        "group": _pick(row, "group_name"),
        "failure_class": _pick(row, "failure_class"),
        "started_at": started.isoformat(timespec="seconds") if started else None,
        "duration_s": round((ended - started).total_seconds(), 1) if started and ended else None,
        "exit_code": _pick(row, "exit_code", "exit"),
        "outcome": _pick(row, "outcome", "status"),
        "verdict": _pick(row, "verdict"),
        "cost_usd": cost,
        "tokens": tokens,
    }


def _verdicts(artifact_dir: Path) -> list[dict[str, str]]:
    if not artifact_dir.is_dir():
        return []
    files = sorted((p for p in artifact_dir.glob("*.md") if p.is_file()), key=lambda p: (p.stat().st_mtime, p.name))
    return [
        {"artifact": p.name, "verdict": first_line(p.read_text(encoding="utf-8", errors="replace"))[:200]}
        for p in files
    ]


_READS = {
    "tickets": "SELECT * FROM tickets ORDER BY rowid",
    "attempts": "SELECT * FROM attempts ORDER BY rowid",
    "member_health": "SELECT * FROM member_health ORDER BY member",
    "jev_decisions": "SELECT * FROM jev_decisions ORDER BY id",
    "attempt_skills": "SELECT * FROM attempt_skills ORDER BY attempt_id, rank, name",
    "verdict_events": "SELECT data FROM events WHERE kind = 'attempt.ok' ORDER BY id",
    "connector_events": (
        "SELECT ticket_id, ts, kind, data FROM events"
        " WHERE kind LIKE 'connector.%' OR kind IN ('owner.remote-decision', 'route.connector') ORDER BY id"
    ),
    "council_seats": "SELECT * FROM council_seats ORDER BY id",
    "council_events": "SELECT ticket_id, kind, data FROM events WHERE kind LIKE 'council.%' ORDER BY id",
}
JEV_WINDOWS = (7, 30)
GROUP_WINDOW = timedelta(days=7)


def _groups(root: Path, health: list[dict[str, Any]], runs: list[dict[str, Any]], now: datetime) -> list[dict]:
    """Groups panel (design 5.9): every configured member (when the config loads) plus any member seen in the
    database, with its health and its attempts and cost over the last 7 days."""
    members: dict[str, dict[str, Any]] = {}
    try:
        from agent_factory.config import ConfigError, load_config

        cfg = load_config(Path(root))
    except (ConfigError, OSError):
        cfg = None
    for group in (getattr(cfg, "groups", None) or {}).values():
        for m in group.members:
            members[m.name] = {
                "group": group.name,
                "member": m.name,
                "runtime": m.runtime,
                "model": m.model,
                "profile": m.profile,
                "tier": m.tier,
            }
    states = {row["member"]: row for row in health}
    recent = [a for a in runs if a["member"] and (parse_time(a["started_at"]) or now) >= now - GROUP_WINDOW]
    for a in recent:
        members.setdefault(
            a["member"],
            {
                "group": a["group"],
                "member": a["member"],
                "runtime": a["runtime"],
                "model": a["model"],
                "profile": None,
                "tier": None,
            },
        )
    for name, row in states.items():
        members.setdefault(
            name,
            {
                "group": row.get("group_name"),
                "member": name,
                "runtime": None,
                "model": None,
                "profile": None,
                "tier": None,
            },
        )
    out = []
    for name, info in members.items():
        row = states.get(name) or {}
        until = parse_time(row.get("until"))
        cooling = row.get("state") == "cooling" and (until is None or until > now)
        state = "blocked" if row.get("state") == "blocked" else "cooling" if cooling else "ok"
        mine = [a for a in recent if a["member"] == name]
        out.append(
            {
                **info,
                "state": state,
                "failure_class": row.get("failure_class") if state != "ok" else None,
                "until": row.get("until") if state == "cooling" else None,
                "attempts_7d": len(mine),
                "cost_usd_7d": round(sum(a["cost_usd"] or 0 for a in mine), 4),
            }
        )
    return sorted(out, key=lambda r: (r["group"] or "", r["member"]))


def _config(root: Path) -> Any:
    try:
        from agent_factory.config import ConfigError, load_config

        return load_config(Path(root))
    except (ConfigError, OSError):
        return None


def _json(raw: Any) -> Any:
    if not raw or not isinstance(raw, str):
        return raw or None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _route(row: dict[str, Any]) -> dict[str, Any] | None:
    """Route column (design 6.8): template, source and the upgrade marker."""
    route = _json(row.get("route"))
    if not isinstance(route, dict):
        return None
    upgrades = route.get("upgrades") or []
    return {
        "template": route.get("template"),
        "source": route.get("source"),
        "upgraded": bool(upgrades),
        "upgrades": [f"{hop.get('from')} -> {hop.get('to')} ({hop.get('threshold')})" for hop in upgrades],
        "signoff": (route.get("effective") or {}).get("signoff"),
    }


def _budget(cfg: Any, row: dict[str, Any], runs: list[dict[str, Any]], raw_runs: list[dict[str, Any]]) -> dict:
    """Budget bar: USD and attempts against the ticket's limits, with the estimated and unpriced share."""
    caps = getattr(cfg, "budget", None)
    limits = _json(row.get("budget")) or {}
    usd_limit = limits.get("usd", getattr(caps, "ticket_usd", None))
    attempts_limit = limits.get("attempts", getattr(caps, "ticket_attempts", None))
    if usd_limit is not None:
        usd_limit = round(float(usd_limit) + float(limits.get("added_usd", 0.0)), 4)
    return {
        "usd": round(sum(a["cost_usd"] or 0 for a in runs), 4),
        "usd_limit": usd_limit,
        "attempts": len(runs),
        "attempts_limit": attempts_limit,
        "estimated_usd": round(sum(r.get("cost_usd") or 0 for r in raw_runs if r.get("cost_source") == "estimated"), 4),
        "unpriced_attempts": sum(1 for r in raw_runs if r.get("cost_source") == "unpriced"),
    }


def _jev_panel(decisions: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """JEV panel (6.9.7): per decision and window, the share decided by rule, fallback and default, the number sent
    to needs-owner, and the fallback cost."""
    out: dict[str, Any] = {"windows": {}}
    for days in JEV_WINDOWS:
        since = now - timedelta(days=days)
        recent = [d for d in decisions if (parse_time(d.get("created_at")) or now) >= since]
        per: dict[str, dict[str, Any]] = {}
        for d in recent:
            row = per.setdefault(
                d["decision"],
                {"decision": d["decision"], "total": 0, "rule": 0, "fallback": 0, "default": 0, "needs_owner": 0,
                 "fallback_cost_usd": 0.0},
            )  # fmt: skip
            row["total"] += 1
            by = d.get("decided_by")
            if by == "owner":
                row["needs_owner"] += 1
            elif by in ("rule", "fallback", "default"):
                row[by] += 1
            # the cost of every router call, also one whose answer was unusable (recorded as `default`)
            row["fallback_cost_usd"] = round(row["fallback_cost_usd"] + (d.get("cost_usd") or 0.0), 6)
        for row in per.values():
            for key in ("rule", "fallback", "default"):
                row[f"{key}_share"] = round(row[key] / row["total"], 4)
        out["windows"][f"{days}d"] = {
            "decisions": sorted(per.values(), key=lambda r: r["decision"]),
            "needs_owner": sum(r["needs_owner"] for r in per.values()),
            "fallback_cost_usd": round(sum(r["fallback_cost_usd"] for r in per.values()), 6),
        }
    return out


def _skills(attempts: list[dict[str, Any]], skill_rows: list[dict[str, Any]], events: list[dict]) -> list[dict]:
    """Skills panel (design 8.6): per skill, the attempts that received it, their outcomes and their verdicts."""
    verdicts: dict[Any, str] = {}
    for row in events:
        data = _usage(row.get("data"))
        if data.get("attempt_id") is not None:
            verdicts[data["attempt_id"]] = str(data.get("detail") or "")
    outcome = {_pick(a, "id"): _pick(a, "outcome") for a in attempts}
    out: dict[str, dict[str, Any]] = {}
    for row in skill_rows:
        entry = out.setdefault(
            row["name"], {"name": row["name"], "source": row["source"], "attempts": 0, "outcomes": {}, "verdicts": {}}
        )
        entry["attempts"] += 1
        state = outcome.get(row["attempt_id"]) or "running"
        entry["outcomes"][state] = entry["outcomes"].get(state, 0) + 1
        if row["attempt_id"] in verdicts:
            word = verdicts[row["attempt_id"]]
            entry["verdicts"][word] = entry["verdicts"].get(word, 0) + 1
    return sorted(out.values(), key=lambda e: (-e["attempts"], e["name"]))


def _connector(cfg: Any, events: list[dict[str, Any]]) -> dict[str, Any]:
    """Connector panel (design 9, task M6): fallbacks per use, the circuit, the outbox and remote decisions."""
    found = (getattr(cfg, "connectors", None) or {}).get("mahmoud-os") if cfg is not None else None
    rows = [{**e, "data": _usage(e.get("data"))} for e in events]
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_kind.setdefault(row["kind"], []).append(row)
    fallbacks: dict[str, int] = {}
    for row in by_kind.get("connector.fallback", []):
        fallbacks[str(row["data"].get("use"))] = fallbacks.get(str(row["data"].get("use")), 0) + 1
    ids = {kind: {str(r["data"].get("id")) for r in by_kind.get(f"connector.{kind}", [])} for kind in
           ("queued", "delivered", "abandoned")}  # fmt: skip
    last = (by_kind.get("connector.fallback") or [None])[-1]
    circuit = (by_kind.get("connector.circuit") or [None])[-1]
    skills = (by_kind.get("connector.skills") or [None])[-1]
    routes = [r["data"] for r in by_kind.get("route.connector", [])]
    return {
        "configured": found is not None,
        "enabled": bool(found and found.enabled),
        "base_url": found.base_url if found is not None else None,
        "use": list(found.use) if found is not None else [],
        "fallbacks": fallbacks,
        "last_fallback": {"ts": last["ts"], "ticket": last["ticket_id"], **last["data"]} if last else None,
        "circuit_opened": {"ts": circuit["ts"], **circuit["data"]} if circuit else None,
        "outbox": {
            "pending": len(ids["queued"] - ids["delivered"] - ids["abandoned"]),
            "delivered": len(ids["delivered"]),
            "abandoned": len(ids["abandoned"]),
        },
        "routes": {
            "accepted": sum(1 for r in routes if r.get("accepted")),
            "ignored": sum(1 for r in routes if not r.get("accepted")),
        },
        "skills": skills["data"].get("count") if skills else None,
        "unreconciled_reservations": len(by_kind.get("connector.allowance-unknown", [])),
        "remote_decisions": [
            {"ts": r["ts"], "ticket": r["ticket_id"], "status": r["data"].get("status"), "to": r["data"].get("to")}
            for r in by_kind.get("owner.remote-decision", [])
        ],
    }


def _council(
    ticket_id: str, events: list[dict[str, Any]], seats: list[dict[str, Any]], attempts: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Council card (design 7.9): rosters and the keys that fired, the seat grid, outcome, dissent and cost."""
    from agent_factory.ext.council_run import board_card

    mine = [{"kind": e["kind"], "data": _usage(e.get("data"))} for e in events if str(e.get("ticket_id")) == ticket_id]
    rows = [row for row in seats if str(row.get("ticket_id")) == ticket_id]
    return board_card(mine, rows, attempts)


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    name = "events" if table in ("verdict_events", "council_events", "connector_events") else table
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return [dict(r) for r in conn.execute(_READS[table])] if exists else []


def snapshot(root: Path) -> dict[str, Any]:
    """Everything the board shows, as plain JSON-able data. Never writes to the database."""
    state = Path(root) / ".forge" / "state"
    db = state / "forge.db"
    tickets: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    health: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    skill_rows: list[dict[str, Any]] = []
    verdict_events: list[dict[str, Any]] = []
    connector_events: list[dict[str, Any]] = []
    seat_rows: list[dict[str, Any]] = []
    council_events: list[dict[str, Any]] = []
    if db.is_file():
        conn = open_db_readonly(db)
        try:
            tickets, attempts = _rows(conn, "tickets"), _rows(conn, "attempts")
            health = _rows(conn, "member_health")
            decisions = _rows(conn, "jev_decisions")
            skill_rows, verdict_events = _rows(conn, "attempt_skills"), _rows(conn, "verdict_events")
            connector_events = _rows(conn, "connector_events")
            seat_rows, council_events = _rows(conn, "council_seats"), _rows(conn, "council_events")
        finally:
            conn.close()
    cfg = _config(Path(root))
    raw_by_ticket: dict[str, list[dict[str, Any]]] = {}
    for row in attempts:
        raw_by_ticket.setdefault(str(_pick(row, "ticket_id", "ticket")), []).append(row)
    decided: dict[str, list[dict[str, Any]]] = {}
    for d in decisions:
        decided.setdefault(str(d.get("ticket_id")), []).append(
            {"decision": d["decision"], "value": d["value"], "rule_id": d.get("rule_id"), "by": d.get("decided_by")}
        )
    skills_by_attempt: dict[Any, list[dict[str, Any]]] = {}
    for row in skill_rows:
        skills_by_attempt.setdefault(row["attempt_id"], []).append(
            {k: row[k] for k in ("name", "source", "delivery", "rank", "score")}
        )
    by_ticket: dict[str, list[dict[str, Any]]] = {}
    for row in attempts:
        run = _attempt(row) | {"skills": skills_by_attempt.get(_pick(row, "id", "attempt_id"), [])}
        by_ticket.setdefault(str(_pick(row, "ticket_id", "ticket")), []).append(run)
    cards = []
    for row in tickets:
        tid = str(row.get("id"))
        surfaces = row.get("surfaces")
        if isinstance(surfaces, str):
            try:
                surfaces = json.loads(surfaces)
            except ValueError:
                surfaces = [s for s in surfaces.split(",") if s]
        runs = sorted(by_ticket.get(tid, []), key=lambda a: (a["started_at"] or "", str(a["id"])))
        cards.append(
            {
                "id": tid,
                "title": row.get("title") or "",
                "phase": row.get("phase") or "unknown",
                "phase_entered_at": row.get("phase_entered_at"),
                "cycle": row.get("cycle"),
                "max_cycles": row.get("max_cycles"),
                "risk": row.get("risk"),
                "surfaces": surfaces or [],
                "pr": row.get("pr"),
                "source": row.get("source"),
                "source_ref": row.get("source_ref"),
                "next_check_at": row.get("next_check_at"),
                "note": row.get("note"),
                "attempts": runs,
                "verdicts": _verdicts(state / "tickets" / tid),
                "cost_usd": round(sum(a["cost_usd"] or 0 for a in runs), 4),
                "duration_s": round(sum(a["duration_s"] or 0 for a in runs), 1),
                "route": _route(row),
                "budget": _budget(cfg, row, runs, raw_by_ticket.get(tid, [])),
                "decisions": decided.get(tid, []),
                "council": _council(tid, council_events, seat_rows, raw_by_ticket.get(tid, [])),
            }
        )
    phases = list(PHASE_ORDER) + sorted({c["phase"] for c in cards} - set(PHASE_ORDER))
    all_runs = [a for c in cards for a in c["attempts"]]
    runtimes: dict[tuple[str, str], dict[str, Any]] = {}
    for a in all_runs:
        key = (a["runtime"] or "?", a["model"] or "default")
        agg = runtimes.setdefault(
            key, {"runtime": key[0], "model": key[1], "attempts": 0, "duration_s": 0.0, "cost_usd": 0.0}
        )
        agg["attempts"] += 1
        agg["duration_s"] = round(agg["duration_s"] + (a["duration_s"] or 0), 1)
        agg["cost_usd"] = round(agg["cost_usd"] + (a["cost_usd"] or 0), 4)
    return {
        "project": Path(root).resolve().name,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "has_state": db.is_file(),
        "phases": [{"phase": p, "tickets": [c for c in cards if c["phase"] == p]} for p in phases],
        "groups": _groups(Path(root), health, [_attempt(row) for row in attempts], datetime.now(UTC)),
        "jev": _jev_panel(decisions, datetime.now(UTC)),
        "skills": _skills(attempts, skill_rows, verdict_events),
        "connector": _connector(cfg, connector_events),
        "totals": {
            "tickets": len(cards),
            "attempts": len(all_runs),
            "cost_usd": round(sum(a["cost_usd"] or 0 for a in all_runs), 4),
            "duration_s": round(sum(a["duration_s"] or 0 for a in all_runs), 1),
            "by_runtime": sorted(runtimes.values(), key=lambda r: (r["runtime"], r["model"])),
        },
    }


def _page() -> bytes:
    return resources.files("agent_factory").joinpath("ops_assets", "board.html").read_bytes()


class _BoardServer(ThreadingHTTPServer):
    daemon_threads = True
    # SO_REUSEADDR on Windows lets a second server silently share a busy port; claim it exclusively instead.
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(root: Path, port: int = DEFAULT_PORT, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    root = Path(root)

    class Handler(BaseHTTPRequestHandler):
        server_version = "forge-board"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            return

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _host_allowed(self) -> bool:
            # Rejecting foreign Host headers blocks DNS-rebinding pages from reading the board.
            bound = self.server.server_address[1]
            allowed = {f"{name}:{bound}" for name in ("127.0.0.1", "localhost", "[::1]")}
            return (self.headers.get("Host") or "") in allowed

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            if not self._host_allowed():
                self._send(HTTPStatus.FORBIDDEN, b"forbidden host\n", "text/plain; charset=utf-8")
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, _page(), "text/html; charset=utf-8")
            elif path == "/api/board":
                try:
                    body = json.dumps(snapshot(root)).encode("utf-8")
                except sqlite3.Error as exc:
                    body = json.dumps({"error": f"state database: {exc}"}).encode("utf-8")
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, body, "application/json")
                    return
                self._send(HTTPStatus.OK, body, "application/json")
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found\n", "text/plain; charset=utf-8")

        do_HEAD = do_GET  # noqa: N815

    return _BoardServer((host, port), Handler)


def serve(cfg: Any, port: int = DEFAULT_PORT) -> None:
    """Serve the board until interrupted. Binds to 127.0.0.1 only."""
    server = make_server(Path(cfg.project_root), port)
    print(f"forge board: http://127.0.0.1:{server.server_address[1]}/  (Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _command(args: argparse.Namespace) -> int:
    root = root_from_args(args)
    if args.json:
        print(json.dumps(snapshot(root), indent=2))
        return 0
    try:
        serve(SimpleNamespace(project_root=root), args.port)
    except OSError as exc:
        print(f"forge board: cannot listen on 127.0.0.1:{args.port}: {exc}", file=sys.stderr)
        return 2
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("board", help="local read-only dashboard of tickets, attempts and costs")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port on 127.0.0.1 (default {DEFAULT_PORT})")
    parser.add_argument("--json", action="store_true", help="print the board data once instead of serving it")
    parser.set_defaults(func=_command)

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from __future__ import annotations

import http.client
import json
import re
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from ops_support import run_cli

from agent_factory import board as forge_board
from agent_factory.board import make_server, snapshot
from agent_factory.doctor import open_db_readonly

SCHEMA = """
CREATE TABLE tickets (id TEXT PRIMARY KEY, source TEXT, source_ref TEXT, title TEXT, phase TEXT,
  phase_entered_at TEXT, cycle INTEGER, max_cycles INTEGER, risk TEXT, surfaces TEXT, pr INTEGER, note TEXT);
CREATE TABLE attempts (id INTEGER PRIMARY KEY, ticket_id TEXT, role TEXT, runtime TEXT, model TEXT,
  started_at TEXT, ended_at TEXT, exit_code INTEGER, outcome TEXT, usage TEXT);
"""


def seed(root: Path) -> Path:
    state = root / ".forge" / "state"
    (state / "tickets" / "T-1").mkdir(parents=True)
    db = state / "forge.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                "T-1",
                "github",
                "12",
                "<img src=x onerror=alert(1)>",
                "review",
                "2026-11-18T10:00:00+00:00",
                1,
                3,
                "medium",
                '["ui"]',
                31,
                None,
            ),
            (
                "T-2",
                "adhoc",
                "a1",
                "Waiting one",
                "needs-owner",
                "2026-11-18T11:00:00+00:00",
                3,
                3,
                "high",
                "security,data",
                None,
                "cycles exhausted",
            ),
            ("T-3", "registry", "R9", "Odd phase", "paused", None, 0, 3, None, None, None, None),
        ],
    )
    conn.executemany(
        "INSERT INTO attempts (ticket_id, role, runtime, model, started_at, ended_at, exit_code, outcome, usage)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                "T-1",
                "implementer",
                "codex",
                "gpt-x",
                "2026-11-18T10:00:00Z",
                "2026-11-18T10:02:30Z",
                0,
                "ok",
                json.dumps({"cost_usd": 0.5, "input_tokens": 100, "output_tokens": 20}),
            ),
            (
                "T-1",
                "reviewer-correctness",
                "claude",
                None,
                "2026-11-18T10:03:00Z",
                "2026-11-18T10:03:45Z",
                0,
                "ok",
                json.dumps({"total_cost_usd": 0.25}),
            ),
            ("T-1", "reviewer-tests", "claude", None, "2026-11-18T10:03:00Z", None, None, None, None),
        ],
    )
    conn.commit()
    (state / "tickets" / "T-1" / "plan.md").write_text("VERDICT: PLANNED\nTwo criteria.\n", encoding="utf-8")
    (state / "tickets" / "T-1" / "review-1-correctness.md").write_text("\nVERDICT: PASS\nok\n", encoding="utf-8")
    return db


def test_snapshot_groups_and_aggregates(repo: Path) -> None:
    seed(repo)
    data = snapshot(repo)
    lanes = {lane["phase"]: lane["tickets"] for lane in data["phases"]}
    assert [lane["phase"] for lane in data["phases"]][:7] == [
        "triage",
        "plan",
        "implement",
        "verify",
        "review",
        "signoff",
        "land",
    ]
    assert data["phases"][-1]["phase"] == "paused"
    assert [t["id"] for t in lanes["review"]] == ["T-1"] and [t["id"] for t in lanes["needs-owner"]] == ["T-2"]
    t1 = lanes["review"][0]
    assert t1["surfaces"] == ["ui"] and t1["pr"] == 31 and t1["cycle"] == 1
    assert [a["role"] for a in t1["attempts"]] == ["implementer", "reviewer-correctness", "reviewer-tests"]
    impl = t1["attempts"][0]
    assert (
        impl["duration_s"] == 150.0 and impl["cost_usd"] == 0.5 and impl["tokens"] == 120 and impl["model"] == "gpt-x"
    )
    assert t1["attempts"][2]["duration_s"] is None and t1["attempts"][2]["outcome"] is None
    assert t1["cost_usd"] == 0.75 and t1["duration_s"] == 195.0
    assert {v["artifact"]: v["verdict"] for v in t1["verdicts"]} == {
        "plan.md": "VERDICT: PLANNED",
        "review-1-correctness.md": "VERDICT: PASS",
    }
    assert lanes["needs-owner"][0]["surfaces"] == ["security", "data"]
    totals = data["totals"]
    assert totals["tickets"] == 3 and totals["attempts"] == 3 and totals["cost_usd"] == 0.75
    assert {(r["runtime"], r["model"], r["attempts"]) for r in totals["by_runtime"]} == {
        ("claude", "default", 2),
        ("codex", "gpt-x", 1),
    }


def test_snapshot_without_state(repo: Path) -> None:
    data = snapshot(repo)
    assert data["has_state"] is False and data["totals"]["tickets"] == 0
    assert all(lane["tickets"] == [] for lane in data["phases"])


def test_board_reads_while_writer_holds_wal_and_never_writes(repo: Path) -> None:
    db = seed(repo)
    writer = sqlite3.connect(db)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE tickets SET title = 'uncommitted' WHERE id = 'T-2'")
    titles = {t["id"]: t["title"] for lane in snapshot(repo)["phases"] for t in lane["tickets"]}
    assert titles["T-2"] == "Waiting one"
    writer.rollback()
    writer.close()
    conn = open_db_readonly(db)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM tickets")
    conn.close()


@pytest.fixture
def server(repo: Path) -> Iterator[tuple[Path, int]]:
    seed(repo)
    srv = make_server(repo, 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield repo, srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def request(port: int, path: str, method: str = "GET", host: str | None = None) -> tuple[int, dict, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host} if host else {}
    conn.request(method, path, headers=headers)
    res = conn.getresponse()
    body = res.read()
    conn.close()
    return res.status, dict(res.getheaders()), body


def test_server_serves_self_contained_page(server: tuple[Path, int]) -> None:
    _, port = server
    status, headers, body = request(port, "/")
    html = body.decode("utf-8")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "Agent Factory board" in html
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html), "board must not load external assets"
    assert "innerHTML" not in html, "ticket text is untrusted: render with textContent only"


def test_server_api_returns_snapshot(server: tuple[Path, int]) -> None:
    _, port = server
    status, headers, body = request(port, "/api/board")
    data = json.loads(body)
    assert status == 200 and headers["Content-Type"] == "application/json"
    assert data["totals"]["tickets"] == 3


def test_server_rejects_foreign_host_unknown_paths_and_writes(server: tuple[Path, int]) -> None:
    _, port = server
    assert request(port, "/api/board", host="evil.example:80")[0] == 403
    assert request(port, "/../../etc/passwd")[0] == 404
    assert request(port, "/api/board", method="POST")[0] == 501
    assert request(port, "/api/board", host=f"localhost:{port}")[0] == 200


def test_server_listens_on_loopback_only(repo: Path) -> None:
    srv = make_server(repo, 0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


def test_board_cli_json(repo: Path) -> None:
    seed(repo)
    code, out, _ = run_cli([forge_board.register], ["--project", str(repo), "board", "--json"])
    assert code == 0 and json.loads(out)["totals"]["attempts"] == 3


def test_board_cli_port_in_use(repo: Path) -> None:
    holder = make_server(repo, 0)
    try:
        port = str(holder.server_address[1])
        code, _, err = run_cli([forge_board.register], ["--project", str(repo), "board", "--port", port])
    finally:
        holder.server_close()
    assert code == 2 and "cannot listen" in err


def test_snapshot_reads_core_store(repo: Path) -> None:
    state = pytest.importorskip("agent_factory.state", reason="[core] state module not merged yet")
    store = state.Store(repo)
    ticket = store.create_ticket("adhoc", "b-1", "Board check", "body")
    attempt = store.start_attempt(ticket.id, "triager", "claude", "sonnet")
    store.finish_attempt(attempt, 0, "ok", {"cost_usd": 0.1})
    data = snapshot(repo)
    cards = [t for lane in data["phases"] for t in lane["tickets"]]
    assert [c["id"] for c in cards] == [str(ticket.id)]
    run = cards[0]["attempts"][0]
    assert (run["role"], run["runtime"], run["model"], run["outcome"]) == ("triager", "claude", "sonnet", "ok")
    assert run["cost_usd"] == 0.1 and run["duration_s"] is not None

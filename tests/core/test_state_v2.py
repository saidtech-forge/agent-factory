# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""P0.3: schema v2 (extension columns and tables) and the in-place v1 -> v2 migration."""

from __future__ import annotations

import sqlite3

import pytest

from agent_factory import state
from agent_factory.state import Store

V2_TABLES = {"member_health", "group_cursor", "council_seats", "jev_decisions", "attempt_skills", "skills_index"}


def columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def make_v1_database(root) -> None:
    """A database exactly as a v0.1.0 forge left it: schema 1 with a ticket, events and a finished attempt."""
    path = state.state_dir(root)
    path.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path / "forge.db", isolation_level=None)
    for statement in state._split_sql(state._SCHEMA_V1):
        db.execute(statement)
    db.execute("PRAGMA user_version=1")
    now = "2026-11-01T10:00:00+00:00"
    db.execute(
        "INSERT INTO tickets (seq, id, source, source_ref, title, body, phase, phase_entered_at, max_cycles, risk,"
        " surfaces, created_at, updated_at) VALUES (1, 'T1', 'adhoc', '1', 'Old', 'body', 'review', ?, 3, 'low',"
        " '[\"ui\"]', ?, ?)",
        (now, now, now),
    )
    for kind in ("created", "move", "attempt-start"):
        db.execute("INSERT INTO events (ticket_id, ts, kind, data) VALUES ('T1', ?, ?, '{}')", (now, kind))
    db.execute(
        "INSERT INTO attempts (ticket_id, role, runtime, model, started_at, ended_at, exit_code, outcome, usage)"
        " VALUES ('T1', 'implementer', 'codex', NULL, ?, ?, 0, 'ok', '{\"cost_usd\": 0.5}')",
        (now, now),
    )
    db.close()


def test_a_new_database_is_created_at_schema_2(tmp_path):
    with Store(tmp_path, max_cycles=3) as store:
        db = store._db
        assert db.execute("PRAGMA user_version").fetchone()[0] == state.SCHEMA_VERSION == 2
        assert V2_TABLES <= tables(db)
        assert {"route", "budget"} <= columns(db, "tickets")
        assert {"member", "group_name", "failure_class", "cost_usd", "cost_source"} <= columns(db, "attempts")
        assert {"persona", "mandate", "veto_scope", "veto", "advisory", "independent"} <= columns(db, "council_seats")
        assert {"decision", "rule_id", "decided_by", "rules_sha256", "inputs_sha256"} <= columns(db, "jev_decisions")


def test_a_v1_database_migrates_in_place_and_keeps_every_event(tmp_path):
    make_v1_database(tmp_path)
    with Store(tmp_path, max_cycles=3) as store:
        assert store._db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert [e["kind"] for e in store.events("T1")][:3] == ["created", "move", "attempt-start"]
        ticket = store.get("T1")
        assert (ticket.phase, ticket.risk, ticket.surfaces, ticket.route, ticket.budget) == (
            "review",
            "low",
            ["ui"],
            None,
            None,
        )
        (attempt,) = store.attempts("T1")
        assert attempt["usage"] == {"cost_usd": 0.5} and attempt["member"] is None and attempt["cost_usd"] is None
        assert V2_TABLES <= tables(store._db)
        migrated = store.events(None, "schema.migrated")
        assert [e["data"] for e in migrated] == [{"from": 1, "to": 2}]
    with Store(tmp_path, max_cycles=3) as again:  # opening a migrated database changes nothing
        assert len(again.events(None, "schema.migrated")) == 1


@pytest.mark.parametrize("sql", ["UPDATE events SET kind = 'x'", "DELETE FROM events"])
def test_events_stay_append_only_after_migration(tmp_path, sql):
    make_v1_database(tmp_path)
    with Store(tmp_path, max_cycles=3) as store, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store._db.execute(sql)


def test_a_newer_database_is_refused_with_the_existing_message(tmp_path):
    path = state.state_dir(tmp_path)
    path.mkdir(parents=True)
    db = sqlite3.connect(path / "forge.db")
    db.execute("PRAGMA user_version=3")
    db.close()
    with pytest.raises(RuntimeError, match="has schema 3; this forge supports 2"):
        Store(tmp_path, max_cycles=3)


def test_route_and_budget_are_update_fields(tmp_path):
    assert {"route", "budget"} <= state.UPDATE_FIELDS
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Demo", "body")
        route = {"template": "lean", "sha256": "abc"}
        updated = store.update(ticket.id, route=route, budget={"usd": 1.0, "attempts": 12})
        assert updated.route == route and updated.budget == {"usd": 1.0, "attempts": 12}
        assert store.get(ticket.id).route == route
        assert store.last_event(ticket.id, "update")["data"]["route"] == route
        assert store.update(ticket.id, route=None).route is None
        with pytest.raises(ValueError, match="route must be a JSON object"):
            store.update(ticket.id, route="lean")
        with pytest.raises(ValueError, match="cannot set phase"):
            store.update(ticket.id, phase="land")


def test_attempts_record_the_member_and_group_when_given(tmp_path):
    with Store(tmp_path, max_cycles=3) as store:
        ticket = store.create_ticket("adhoc", "1", "Demo", "body")
        plain = store.start_attempt(ticket.id, "planner", "claude", None)
        grouped = store.start_attempt(ticket.id, "implementer", "codex", "gpt", member="codex-sol", group_name="coders")
        rows = {row["id"]: row for row in store.attempts(ticket.id)}
        assert (rows[plain]["member"], rows[plain]["group_name"]) == (None, None)
        assert (rows[grouped]["member"], rows[grouped]["group_name"]) == ("codex-sol", "coders")
        start = store.events(ticket.id, "attempt-start")
        assert "member" not in start[0]["data"] and start[1]["data"]["member"] == "codex-sol"

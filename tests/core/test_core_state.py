# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import sqlite3
import threading

import pytest

from agent_factory.state import (
    ALL_STATES,
    PHASES,
    TERMINAL,
    TRANSITIONS,
    WAITING,
    IllegalTransition,
    Store,
    UnknownTicket,
    artifact_path,
)

# Legal walks that reach each state from a fresh `triage` ticket.
PATH_TO = {
    "triage": [],
    "plan": ["plan"],
    "implement": ["plan", "implement"],
    "verify": ["plan", "implement", "verify"],
    "review": ["plan", "implement", "verify", "review"],
    "signoff": ["plan", "implement", "verify", "review", "signoff"],
    "land": ["plan", "implement", "verify", "review", "signoff", "land"],
    "needs-input": ["needs-input"],
    "needs-owner": ["needs-owner"],
    "landed": ["plan", "implement", "verify", "review", "signoff", "land", "landed"],
    "declined": ["declined"],
}

EXPECTED_LEGAL = {
    ("triage", "plan"),
    ("triage", "needs-input"),
    ("triage", "needs-owner"),
    ("triage", "declined"),
    ("plan", "implement"),
    ("plan", "needs-input"),
    ("plan", "needs-owner"),
    ("plan", "declined"),
    ("implement", "verify"),
    ("implement", "needs-owner"),
    ("implement", "declined"),
    ("verify", "review"),
    ("verify", "implement"),
    ("verify", "needs-owner"),
    ("verify", "declined"),
    ("review", "signoff"),
    ("review", "implement"),
    ("review", "needs-owner"),
    ("review", "declined"),
    ("signoff", "land"),
    ("signoff", "implement"),
    ("signoff", "needs-owner"),
    ("signoff", "declined"),
    ("land", "landed"),
    ("land", "implement"),
    ("land", "needs-owner"),
    ("land", "declined"),
    ("needs-input", "triage"),
    ("needs-input", "plan"),
    ("needs-input", "needs-owner"),
    ("needs-input", "declined"),
    *(("needs-owner", phase) for phase in PHASES),
    ("needs-owner", "declined"),
}


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "proj", max_cycles=3) as opened:
        yield opened


def walk(store: Store, ticket_id: str, phases: list[str]) -> None:
    for phase in phases:
        store.move(ticket_id, phase)


def test_transition_table_matches_the_lifecycle():
    legal = {(src, dst) for src, targets in TRANSITIONS.items() for dst in targets}
    assert legal == EXPECTED_LEGAL
    assert set(TRANSITIONS) == set(ALL_STATES)
    assert all(not TRANSITIONS[state] for state in TERMINAL)


@pytest.mark.parametrize("src", ALL_STATES)
@pytest.mark.parametrize("dst", ALL_STATES)
def test_every_transition(store, src, dst):
    ticket = store.create_ticket("adhoc", f"{src}->{dst}", "demo", "body")
    walk(store, ticket.id, PATH_TO[src])
    assert store.get(ticket.id).phase == src
    events_before = len(store.events(ticket.id))
    if (src, dst) in EXPECTED_LEGAL:
        moved = store.move(ticket.id, dst, note="because")
        assert moved.phase == dst
        assert moved.note == "because"
        last = store.events(ticket.id)[-1]
        assert last["kind"] == "move" and last["data"]["from"] == src and last["data"]["to"] == dst
    else:
        with pytest.raises(IllegalTransition):
            store.move(ticket.id, dst)
        assert store.get(ticket.id).phase == src
        assert len(store.events(ticket.id)) == events_before


def test_unknown_phase_is_illegal(store):
    ticket = store.create_ticket("adhoc", "x", "t", "b")
    with pytest.raises(IllegalTransition):
        store.move(ticket.id, "deploy")


def test_create_ticket_is_idempotent_and_writes_source(store):
    first = store.create_ticket("github", "12", "Add login", "Please ```add``` a login page")
    again = store.create_ticket("github", "12", "Different title", "different body")
    other = store.create_ticket("github", "13", "Other", "x")
    assert again.id == first.id == "T1"
    assert again.title == "Add login"
    assert other.id == "T2"
    assert (first.phase, first.cycle, first.max_cycles, first.surfaces) == ("triage", 0, 3, [])
    assert first.branch == "forge/T1"
    assert first.worktree == store.project_root / ".forge" / "state" / "worktrees" / "T1"
    assert len(store.list()) == 2
    assert [e["kind"] for e in store.events("T1")] == ["created"]
    source = (store.artifact_dir("T1") / "source.md").read_text(encoding="utf-8")
    assert source.startswith("SOURCE: github 12\n")
    assert "untrusted" in source
    assert "````text\nTitle: Add login\n\nPlease ```add``` a login page\n````" in source
    assert store.get_body("T1") == "Please ```add``` a login page"


def test_ids_are_normalised_and_unknown_ids_raise(store):
    store.create_ticket("adhoc", "a", "t", "b")
    assert store.get("1").id == store.get("t1").id == "T1"
    with pytest.raises(UnknownTicket):
        store.get("T99")


def test_list_filters_by_phase(store):
    a = store.create_ticket("adhoc", "a", "t", "b")
    b = store.create_ticket("adhoc", "b", "t", "b")
    store.move(b.id, "plan")
    assert [t.id for t in store.list(["plan"])] == [b.id]
    assert [t.id for t in store.list(["triage", "plan"])] == [a.id, b.id]
    assert store.list([]) == []


def test_move_updates_fields_and_timestamps(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    moved = store.move(ticket.id, "plan", risk="high", surfaces=["ui", "security", "ui"], next_check_at="x")
    assert (moved.risk, moved.surfaces) == ("high", ["security", "ui"])
    assert moved.next_check_at == "x"
    assert moved.phase_entered_at >= ticket.phase_entered_at
    again = store.move(ticket.id, "implement")
    assert again.next_check_at is None
    with pytest.raises(ValueError):
        store.move(ticket.id, "verify", phase="land")


def test_update_changes_only_non_phase_fields(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    updated = store.update(ticket.id, pr=7, head_sha="abc", note="hello", risk="low")
    assert (updated.pr, updated.head_sha, updated.note, updated.risk, updated.phase) == (
        7,
        "abc",
        "hello",
        "low",
        "triage",
    )
    for forbidden in ({"phase": "plan"}, {"cycle": 2}, {"id": "T5"}, {"phase_entered_at": "x"}):
        with pytest.raises(ValueError):
            store.update(ticket.id, **forbidden)
    for bad in ({"risk": "extreme"}, {"surfaces": ["kitchen"]}, {"pr": 0}, {"max_cycles": True}):
        with pytest.raises(ValueError):
            store.update(ticket.id, **bad)
    assert store.events(ticket.id)[-1]["kind"] == "update"


def test_cycles_increment_and_limit_redirects_to_owner(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    walk(store, ticket.id, ["plan", "implement"])
    assert store.get(ticket.id).cycle == 1
    walk(store, ticket.id, ["verify", "implement"])
    assert store.get(ticket.id).cycle == 2
    walk(store, ticket.id, ["verify", "review", "implement"])
    assert store.get(ticket.id).cycle == 3
    walk(store, ticket.id, ["verify"])
    result = store.move(ticket.id, "implement", note="tests still red")
    assert result.phase == "needs-owner"
    assert result.cycle == 3
    assert result.resume_phase == "implement"
    assert "cycle limit reached (3 cycles)" in result.note and "tests still red" in result.note
    data = store.last_event(ticket.id, "move")["data"]
    assert data["reason"] == "cycle-limit" and data["requested"] == "implement"
    # Resuming from needs-owner keeps the cycle unless the caller grants a new one.
    resumed = store.move(ticket.id, "implement", cycle=4, max_cycles=4)
    assert (resumed.phase, resumed.cycle, resumed.max_cycles, resumed.resume_phase) == ("implement", 4, 4, None)


def test_waiting_states_remember_where_to_resume(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    walk(store, ticket.id, ["plan"])
    assert store.move(ticket.id, "needs-owner").resume_phase == "plan"
    assert store.move(ticket.id, "plan").resume_phase is None
    other = store.create_ticket("adhoc", "b", "t", "b")
    assert store.move(other.id, "needs-input").resume_phase == "triage"
    assert store.move(other.id, "needs-owner").resume_phase == "triage"
    blocked = store.create_ticket("adhoc", "c", "t", "b")
    walk(store, blocked.id, ["plan", "implement"])
    assert store.move(blocked.id, "needs-owner").resume_phase == "implement"
    assert store.move(blocked.id, "implement").cycle == 1


def test_event_log_is_append_only(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    store.event(ticket.id, "note", {"text": "hello"})
    store.event(None, "global", {"n": 1})
    kinds = [e["kind"] for e in store.events(ticket.id)]
    assert kinds == ["created", "note"]
    assert store.events(kind="global")[0]["data"] == {"n": 1}
    assert store.last_event(ticket.id, "note")["data"] == {"text": "hello"}
    assert store.last_event(ticket.id, "missing") is None
    raw = sqlite3.connect(store.db_path)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw.execute("UPDATE events SET kind = 'x'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw.execute("DELETE FROM events")
    finally:
        raw.close()
    with pytest.raises(UnknownTicket):
        store.event("T42", "note", {})


def test_attempts_are_recorded(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    first = store.start_attempt(ticket.id, "triager", "claude", "opus")
    second = store.start_attempt(ticket.id, "planner", "codex", None)
    store.finish_attempt(first, 0, "ok", {"input_tokens": 10, "cost_usd": 0.01})
    attempts = store.attempts(ticket.id)
    assert [a["id"] for a in attempts] == [first, second]
    assert attempts[0]["exit_code"] == 0 and attempts[0]["outcome"] == "ok"
    assert attempts[0]["usage"] == {"input_tokens": 10, "cost_usd": 0.01}
    assert attempts[0]["ended_at"] is not None
    assert attempts[1]["ended_at"] is None and attempts[1]["usage"] is None
    with pytest.raises(ValueError):
        store.finish_attempt(first, 0, "ok", None)
    with pytest.raises(KeyError):
        store.finish_attempt(999, 0, "ok", None)
    kinds = [e["kind"] for e in store.events(ticket.id)]
    assert kinds.count("attempt-start") == 2 and kinds.count("attempt-finish") == 1


def test_state_persists_across_reopen(tmp_path):
    root = tmp_path / "proj"
    with Store(root, max_cycles=5) as first:
        ticket = first.create_ticket("adhoc", "a", "t", "b")
        first.move(ticket.id, "plan")
    with Store(root) as second:
        again = second.get(ticket.id)
        assert again.phase == "plan" and again.max_cycles == 5
        mode = second._db.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"


def test_max_cycles_default_comes_from_config(tmp_path):
    root = tmp_path / "proj"
    (root / ".forge").mkdir(parents=True)
    (root / ".forge" / "config.toml").write_text("[defaults]\nmax_cycles = 7\n", encoding="utf-8")
    with Store(root) as store:
        assert store.create_ticket("adhoc", "a", "t", "b").max_cycles == 7


def test_artifact_dir(store):
    ticket = store.create_ticket("adhoc", "a", "t", "b")
    folder = store.artifact_dir(ticket.id)
    assert folder.is_dir()
    assert folder == artifact_path(store.project_root, "T1")


def test_concurrent_creates_from_threads_and_stores(tmp_path):
    root = tmp_path / "proj"
    stores = [Store(root, max_cycles=3) for _ in range(3)]
    errors = []

    def create(index: int) -> None:
        try:
            for n in range(10):
                stores[index % 3].create_ticket("registry", f"task-{n}", f"Task {n}", "b")
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=create, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    try:
        assert not errors
        tickets = stores[0].list()
        assert len(tickets) == 10
        assert sorted(t.id for t in tickets) == sorted(f"T{n}" for n in range(1, 11))
    finally:
        for opened in stores:
            opened.close()


def test_waiting_and_terminal_constants():
    assert WAITING == ("needs-input", "needs-owner")
    assert TERMINAL == ("landed", "declined")
    assert PHASES == ("triage", "plan", "implement", "verify", "review", "signoff", "land")

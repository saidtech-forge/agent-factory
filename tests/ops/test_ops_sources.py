# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from __future__ import annotations

import json
from pathlib import Path

import pytest
from ops_support import make_cfg, open_store, run_cli

from agent_factory import sources as forge_sources
from agent_factory.sources import (
    SourceError,
    Task,
    add_adhoc,
    import_registry,
    load_tasks,
    marker,
    sync_github,
)

TASKS = {
    "meta": {"version": 2},
    "data": {
        "tasks": [
            {"key": "T1", "name": "Add login page", "details": "Users need to sign in.\nWith email."},
            {"key": "T2", "name": "Fix footer", "details": None},
            {"key": "T3", "name": "Write docs"},
        ]
    },
}


def write_registry(base: Path) -> Path:
    path = base / "task registry.json"
    path.write_text(json.dumps(TASKS), encoding="utf-8")
    return path


def registry_tasks(base: Path) -> list[Task]:
    tasks, _ = load_tasks(write_registry(base), "data.tasks", "key", "name", "details")
    return tasks


def created_issues(fake_gh) -> list[dict]:
    return fake_gh.state["issues"]


def test_load_json_with_items_path_and_custom_fields(tmp_path: Path) -> None:
    tasks, warnings = load_tasks(write_registry(tmp_path), "data.tasks", "key", "name", "details")
    assert [t.id for t in tasks] == ["T1", "T2", "T3"]
    assert tasks[0].body == "Users need to sign in.\nWith email." and tasks[1].body == "" and tasks[2].body == ""
    assert warnings == []


def test_load_json_single_list_object_and_plain_list(tmp_path: Path) -> None:
    obj = tmp_path / "one.json"
    obj.write_text(json.dumps({"items": [{"id": 1, "title": "a"}]}), encoding="utf-8")
    assert load_tasks(obj)[0] == [Task("1", "a", "")]
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps([{"id": "x", "title": "b", "body": "c"}]), encoding="utf-8")
    assert load_tasks(plain)[0] == [Task("x", "b", "c")]


def test_load_csv_with_bom(tmp_path: Path) -> None:
    path = tmp_path / "tasks.csv"
    path.write_bytes('\ufeffid,title,body\nA-1,First task,"line one\nline two"\nA-2,Second,\n'.encode())
    tasks, warnings = load_tasks(path)
    assert tasks == [Task("A-1", "First task", "line one\nline two"), Task("A-2", "Second", "")]
    assert warnings == []


def test_load_reports_bad_rows(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    rows = [
        {"id": "1", "title": "ok"},
        {"id": "", "title": "no id"},
        "text",
        {"id": "1", "title": "dup"},
        {"id": "x-->y", "title": "breaks marker"},
    ]
    path.write_text(json.dumps(rows), encoding="utf-8")
    tasks, warnings = load_tasks(path)
    assert [t.id for t in tasks] == ["1"]
    assert len(warnings) == 4


@pytest.mark.parametrize(
    ("content", "items_path", "message"),
    [
        ("{not json", None, "invalid JSON"),
        (json.dumps({"a": [], "b": []}), None, "--items-path"),
        (json.dumps({"a": {"b": 1}}), "a.c", "no key 'c'"),
        (json.dumps({"a": {"b": 1}}), "a", "expected a list"),
    ],
)
def test_load_errors(tmp_path: Path, content: str, items_path: str | None, message: str) -> None:
    path = tmp_path / "x.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(SourceError, match=message):
        load_tasks(path, items_path)


def test_import_to_github_creates_marked_issues_once(repo: Path, tmp_path: Path, fake_gh) -> None:
    tasks = registry_tasks(tmp_path)
    results = import_registry(repo, tasks)
    assert [(r.task_id, r.action, r.ref) for r in results] == [
        ("T1", "created", "#1"),
        ("T2", "created", "#2"),
        ("T3", "created", "#3"),
    ]
    issues = created_issues(fake_gh)
    assert issues[0]["title"] == "Add login page" and issues[0]["labels"] == ["forge"]
    assert issues[0]["body"].startswith("Users need to sign in.\nWith email.") and marker("T1") in issues[0]["body"]
    assert issues[1]["body"].strip() == marker("T2")
    again = import_registry(repo, tasks)
    assert [r.action for r in again] == ["exists"] * 3
    assert len(created_issues(fake_gh)) == 3


def test_import_counts_closed_issue_with_marker_as_existing(repo: Path, tmp_path: Path, fake_gh) -> None:
    fake_gh.update(issues=[{"number": 40, "title": "old", "body": f"done\n{marker('T2')}", "state": "closed"}])
    results = {r.task_id: r for r in import_registry(repo, registry_tasks(tmp_path))}
    assert results["T2"].action == "exists" and results["T2"].ref == "#40"
    assert results["T1"].action == "created"


def test_import_dry_run_and_limit(repo: Path, tmp_path: Path, fake_gh) -> None:
    tasks = registry_tasks(tmp_path)
    dry = import_registry(repo, tasks, dry_run=True, limit=2)
    assert [r.action for r in dry] == ["would-create", "would-create", "skipped"]
    assert created_issues(fake_gh) == []
    limited = import_registry(repo, tasks, limit=1)
    assert [r.action for r in limited] == ["created", "skipped", "skipped"]
    rest = import_registry(repo, tasks, limit=1)
    assert [r.action for r in rest] == ["exists", "created", "skipped"]


def test_import_surfaces_gh_failures(repo: Path, tmp_path: Path, fake_gh) -> None:
    fake_gh.update(fail=["issue create"])
    with pytest.raises(SourceError, match="T1"):
        import_registry(repo, registry_tasks(tmp_path))


def test_import_to_registry_is_idempotent(repo: Path, tmp_path: Path, fake_gh) -> None:
    store = open_store(repo)
    tasks = registry_tasks(tmp_path)
    first = import_registry(repo, tasks, to="registry", store=store)
    assert [r.action for r in first] == ["created"] * 3
    second = import_registry(repo, tasks, to="registry", store=store)
    assert [r.action for r in second] == ["exists"] * 3
    assert sorted(t.source_ref for t in store.list() if t.source == "registry") == ["T1", "T2", "T3"]
    assert fake_gh.calls == []


def test_import_rejects_unknown_target(repo: Path) -> None:
    with pytest.raises(SourceError):
        import_registry(repo, [], to="jira")


def test_add_adhoc_creates_distinct_tickets(repo: Path) -> None:
    store = open_store(repo)
    one = add_adhoc(store, "  Tidy the logs ", "body")
    two = add_adhoc(store, "Tidy the logs", "body")
    assert one.id != two.id and one.title == "Tidy the logs"
    assert {t.source for t in store.list()} == {"adhoc"}
    with pytest.raises(SourceError):
        add_adhoc(store, "  ", "")


class IssueFeed:
    """Stand-in for core's GitHub client: only `open_issues(label)` is used by sync_github."""

    def __init__(self, issues: list[dict]) -> None:
        self.issues, self.labels = issues, []

    def open_issues(self, label: str) -> list[dict]:
        self.labels.append(label)
        return self.issues


def test_sync_github_returns_only_new_tickets(repo: Path) -> None:
    store = open_store(repo)
    feed = IssueFeed([{"number": 7, "title": "Bug", "body": "it broke"}, {"number": 9, "title": "Feat", "body": ""}])
    cfg = make_cfg(repo, sources={"github": {"label": "queue"}})
    first = sync_github(cfg, store, feed)
    assert sorted(t.source_ref for t in first) == ["7", "9"] and feed.labels == ["queue"]
    assert sync_github(cfg, store, feed) == []
    feed.issues.append({"number": 11, "title": "New", "body": "x"})
    assert [t.source_ref for t in sync_github(cfg, store, feed)] == ["11"]


def test_sync_github_disabled(repo: Path) -> None:
    feed = IssueFeed([{"number": 1, "title": "x", "body": ""}])
    assert sync_github(make_cfg(repo, sources={"github": {"enabled": False}}), open_store(repo), feed) == []
    assert feed.labels == []


def test_import_cli_github(repo: Path, tmp_path: Path, fake_gh) -> None:
    path = write_registry(tmp_path)
    argv = [
        "--project",
        str(repo),
        "import",
        str(path),
        "--items-path",
        "data.tasks",
        "--id-field",
        "key",
        "--title-field",
        "name",
        "--body-field",
        "details",
    ]
    code, out, _ = run_cli([forge_sources.register], [*argv, "--dry-run"])
    assert code == 0 and "3 would-create" in out and created_issues(fake_gh) == []
    code, out, _ = run_cli([forge_sources.register], [*argv, "--limit", "2", "--label", "intake"])
    assert code == 0 and "2 created, 1 skipped" in out
    assert {i["labels"][0] for i in created_issues(fake_gh)} == {"intake"}


def test_import_cli_errors(repo: Path, tmp_path: Path, fake_gh) -> None:
    code, _, err = run_cli([forge_sources.register], ["--project", str(repo), "import"])
    assert code == 2 and "no registry file" in err
    missing = str(tmp_path / "missing.json")
    code, _, err = run_cli([forge_sources.register], ["--project", str(repo), "import", missing])
    assert code == 1 and "forge import" in err


def test_add_cli_with_real_store(repo: Path, tmp_path: Path) -> None:
    (repo / ".forge").mkdir()
    body = tmp_path / "req.md"
    body.write_text("Please add a dark mode.\n", encoding="utf-8")
    code, out, _ = run_cli(
        [forge_sources.register], ["--project", str(repo), "add", "Dark mode", "--body-file", str(body)]
    )
    assert code == 0 and "queued ticket" in out


def test_load_keeps_numeric_zero_ids(tmp_path: Path) -> None:
    path = tmp_path / "zero.json"
    path.write_text(json.dumps([{"id": 0, "title": "Zeroth"}, {"id": 1, "title": "First"}]), encoding="utf-8")
    tasks, warnings = load_tasks(path)
    assert [t.id for t in tasks] == ["0", "1"] and warnings == []


def test_import_lists_existing_issues_with_pagination(repo: Path, tmp_path: Path, fake_gh) -> None:
    fake_gh.update(issues=[{"number": 12000, "title": "old", "body": marker("T1"), "state": "closed"}])
    results = {r.task_id: r for r in import_registry(repo, registry_tasks(tmp_path))}
    assert results["T1"].action == "exists" and results["T1"].ref == "#12000"
    listing = [c for c in fake_gh.calls if c[:1] == ["api"]]
    assert listing and listing[0][:2] == ["api", "--paginate"], "issue listing must not be capped by --limit"
    assert not [c for c in fake_gh.calls if c[:2] == ["issue", "list"]]


def test_configured_registry_path_is_relative_to_the_project(repo: Path, tmp_path: Path, fake_gh, monkeypatch) -> None:
    (repo / ".forge").mkdir(exist_ok=True)
    (repo / ".forge" / "config.toml").write_text('[sources.registry]\npath = "tasks.json"\n', encoding="utf-8")
    (repo / "tasks.json").write_text(json.dumps([{"id": "P-1", "title": "Project task"}]), encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "tasks.json").write_text(json.dumps([{"id": "W-1", "title": "Wrong file"}]), encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    code, out, _ = run_cli([forge_sources.register], ["--project", str(repo), "import", "--dry-run"])
    assert code == 0 and "P-1" in out and "W-1" not in out


def test_intake_commands_refuse_to_create_state_outside_a_forge_project(repo: Path, tmp_path: Path) -> None:
    code, _, err = run_cli([forge_sources.register], ["--project", str(repo), "add", "Dark mode", "--body", "x"])
    assert code == 1 and "not a forge project" in err
    registry = tmp_path / "tasks.json"
    registry.write_text(json.dumps([{"id": "A", "title": "One"}]), encoding="utf-8")
    code, _, err = run_cli(
        [forge_sources.register], ["--project", str(repo), "import", str(registry), "--to", "registry"]
    )
    assert code == 1 and "not a forge project" in err
    assert not (repo / ".forge").exists(), "no state may be created before forge init"

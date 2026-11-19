# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Work intake: GitHub issues, task registry files (JSON/CSV) and ad-hoc requests."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import secrets
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_factory.opsutil import INTAKE_LABEL, gh, root_from_args

MARKER_PREFIX = "forge-task-id:"
MARKER_RE = re.compile(r"<!--\s*forge-task-id:\s*(.+?)\s*-->")
ISSUE_URL_RE = re.compile(r"/issues/(\d+)\s*$")


class SourceError(Exception):
    """The registry file or a GitHub call could not be used; the message says why."""


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    body: str


@dataclass
class ImportResult:
    task_id: str
    action: str  # created | exists | would-create | skipped
    ref: str = ""


def marker(task_id: str) -> str:
    return f"<!-- {MARKER_PREFIX} {task_id} -->"


def _dig(data: Any, items_path: str | None) -> Any:
    for part in [p for p in (items_path or "").split(".") if p]:
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            raise SourceError(f"items path {items_path!r}: no key {part!r}")
    return data


def _text(value: Any) -> str:
    """Field value as stripped text; falsy-but-valid values such as a numeric id 0 are kept."""
    return "" if value is None else str(value).strip()


def load_tasks(
    path: Path,
    items_path: str | None = None,
    id_field: str = "id",
    title_field: str = "title",
    body_field: str = "body",
) -> tuple[list[Task], list[str]]:
    """Parse a JSON or CSV registry. Returns (tasks, warnings); rows without an id or title become warnings."""
    text = Path(path).read_text(encoding="utf-8-sig")
    if Path(path).suffix.lower() == ".csv":
        rows: Any = list(csv.DictReader(io.StringIO(text)))
    else:
        try:
            rows = _dig(json.loads(text), items_path)
        except json.JSONDecodeError as exc:
            raise SourceError(f"{path}: invalid JSON ({exc})") from exc
        if isinstance(rows, dict) and not items_path:
            lists = [v for v in rows.values() if isinstance(v, list)]
            if len(lists) != 1:
                raise SourceError(f"{path}: top level is an object; pass --items-path to the task list")
            rows = lists[0]
    if not isinstance(rows, list):
        raise SourceError(f"{path}: the task list is a {type(rows).__name__}, expected a list")
    tasks, warnings, seen = [], [], set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            warnings.append(f"item {index}: not an object, skipped")
            continue
        task_id = _text(row.get(id_field))
        title = _text(row.get(title_field))
        if not task_id or not title:
            warnings.append(f"item {index}: missing {id_field!r} or {title_field!r}, skipped")
            continue
        if "-->" in task_id or "\n" in task_id:
            warnings.append(f"item {index}: id {task_id!r} cannot be stored in an HTML marker, skipped")
            continue
        if task_id in seen:
            warnings.append(f"item {index}: duplicate id {task_id!r}, skipped")
            continue
        seen.add(task_id)
        body = row.get(body_field)
        tasks.append(Task(task_id, title, "" if body is None else str(body)))
    return tasks, warnings


ISSUES_ENDPOINT = "repos/{owner}/{repo}/issues"
ISSUES_JQ = ".[] | select(.pull_request | not) | {number, body}"


def _existing_markers(root: Path) -> dict[str, int]:
    # Paginated REST listing: `gh issue list --limit N` silently truncates large repositories, and a truncated
    # listing would make re-imports create duplicate issues. Query fields go through -f (no `&` in argv, which
    # a Windows .cmd wrapper would treat as a command separator).
    listed = gh(
        root,
        "api",
        "--paginate",
        "-X",
        "GET",
        ISSUES_ENDPOINT,
        "-f",
        "state=all",
        "-f",
        "per_page=100",
        "--jq",
        ISSUES_JQ,
        timeout=600,
    )
    if listed.returncode != 0:
        raise SourceError(f"listing issues failed: {listed.stderr.strip() or listed.stdout.strip()}")
    found: dict[str, int] = {}
    for line in (listed.stdout or "").splitlines():
        if not line.strip():
            continue
        issue = json.loads(line)
        for task_id in MARKER_RE.findall(issue.get("body") or ""):
            found.setdefault(task_id, issue["number"])
    return found


def _create_issue(root: Path, task: Task, label: str) -> int:
    body = f"{task.body.rstrip()}\n\n{marker(task.id)}\n" if task.body.strip() else f"{marker(task.id)}\n"
    # The body travels on stdin: argv cannot carry newlines safely through Windows .cmd shims.
    made = gh(root, "issue", "create", "--title", task.title, "--label", label, "--body-file", "-", stdin=body)
    match = ISSUE_URL_RE.search(made.stdout.strip())
    if made.returncode != 0 or not match:
        raise SourceError(f"gh issue create for task {task.id!r} failed: {made.stderr.strip() or made.stdout.strip()}")
    return int(match.group(1))


def import_registry(
    root: Path,
    tasks: Iterable[Task],
    *,
    to: str = "github",
    label: str = INTAKE_LABEL,
    dry_run: bool = False,
    limit: int | None = None,
    store: Any = None,
) -> list[ImportResult]:
    """Create one GitHub issue (to="github") or one registry ticket (to="registry") per task, idempotently.

    `limit` caps how many new items are created; tasks already imported do not count against it.
    """
    if to not in ("github", "registry"):
        raise SourceError(f"unknown import target {to!r}")
    if to == "registry" and store is None and not dry_run:
        raise SourceError("registry import needs a state store")
    known: dict[str, str] = {}
    if to == "github":
        known = {k: f"#{v}" for k, v in _existing_markers(root).items()}
    elif store is not None:
        known = {t.source_ref: t.id for t in store.list() if t.source == "registry"}
    results, created = [], 0
    for task in tasks:
        if task.id in known:
            results.append(ImportResult(task.id, "exists", known[task.id]))
            continue
        if limit is not None and created >= limit:
            results.append(ImportResult(task.id, "skipped", "limit reached"))
            continue
        created += 1
        if dry_run:
            results.append(ImportResult(task.id, "would-create"))
        elif to == "github":
            results.append(ImportResult(task.id, "created", f"#{_create_issue(root, task, label)}"))
        else:
            ticket = store.create_ticket("registry", task.id, task.title, task.body)
            results.append(ImportResult(task.id, "created", str(ticket.id)))
    return results


def add_adhoc(store: Any, title: str, body: str) -> Any:
    """Queue an ad-hoc request as a new ticket. Each call is a distinct request, so the reference is unique."""
    if not title.strip():
        raise SourceError("title must not be empty")
    ref = f"{datetime.now(UTC):%Y%m%d%H%M%S}-{secrets.token_hex(3)}"
    return store.create_ticket("adhoc", ref, title.strip(), body)


def _issue_field(issue: Any, name: str) -> Any:
    return issue.get(name) if isinstance(issue, dict) else getattr(issue, name, None)


def sync_github(cfg: Any, store: Any, gh_client: Any) -> list[Any]:
    """Create tickets for open issues carrying the intake label. Returns only the tickets that are new."""
    settings = (cfg.sources or {}).get("github") or {}
    if settings.get("enabled", True) is False:
        return []
    label = settings.get("label", INTAKE_LABEL)
    known = {t.source_ref for t in store.list() if t.source == "github"}
    fresh = []
    for issue in gh_client.open_issues(label):
        ref = str(_issue_field(issue, "number"))
        if ref in known:
            continue
        known.add(ref)
        ticket = store.create_ticket(
            "github", ref, _issue_field(issue, "title") or "", _issue_field(issue, "body") or ""
        )
        labels = issue_labels(issue)
        if labels:
            # JEV facts (design 6.2) read the requester's labels from this event; they are untrusted
            store.event(ticket.id, "source.labels", {"labels": labels})
        fresh.append(ticket)
    return fresh


def issue_labels(issue: Any) -> list[str]:
    """Label names of an issue as `gh issue list --json labels` returns them (objects with a name, or strings)."""
    names = []
    for label in _issue_field(issue, "labels") or []:
        name = label.get("name") if isinstance(label, dict) else label
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return sorted(set(names))


def _store(root: Path) -> Any:
    """The project's ticket store; refuses (SourceError) outside an initialised forge project."""
    from agent_factory.state import Store

    if not (root / ".forge").is_dir():
        raise SourceError(f"{root} is not a forge project (run `forge init` or pass --project)")
    return Store(root)


def _source_settings(root: Path) -> dict[str, Any]:
    """[sources] from the project config; an unreadable config leaves the command-line flags in charge."""
    try:
        from agent_factory.config import load_config

        return dict(load_config(root).sources or {})
    except Exception:
        return {}


def _import_command(args: argparse.Namespace) -> int:
    root = root_from_args(args)
    settings = _source_settings(root)
    defaults = dict(settings.get("registry") or {})
    label = args.label or (settings.get("github") or {}).get("label") or INTAKE_LABEL
    if not str(args.file or defaults.get("path") or ""):
        print("forge import: no registry file given and [sources.registry] path is not set", file=sys.stderr)
        return 2
    # A path on the command line is relative to the current directory; a configured path to the project root.
    path = Path(args.file) if args.file else Path(defaults["path"])
    if not args.file and not path.is_absolute():
        path = root / path
    try:
        tasks, warnings = load_tasks(
            path,
            args.items_path if args.items_path is not None else defaults.get("items_path"),
            args.id_field or defaults.get("id_field", "id"),
            args.title_field or defaults.get("title_field", "title"),
            args.body_field or defaults.get("body_field", "body"),
        )
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        store = _store(root) if args.to == "registry" else None
        results = import_registry(
            root, tasks, to=args.to, label=label, dry_run=args.dry_run, limit=args.limit, store=store
        )
    except (OSError, SourceError, ImportError) as exc:
        print(f"forge import: {exc}", file=sys.stderr)
        return 1
    for result in results:
        print(f"{result.action:<12} {result.task_id}" + (f"  {result.ref}" if result.ref else ""))
    counts = {a: sum(r.action == a for r in results) for a in ("created", "would-create", "exists", "skipped")}
    print(", ".join(f"{n} {a}" for a, n in counts.items() if n) or "nothing to import")
    return 0


def _add_command(args: argparse.Namespace) -> int:
    if args.body_file:
        body = sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text(encoding="utf-8")
    else:
        body = args.body or ""
    try:
        ticket = add_adhoc(_store(root_from_args(args)), args.title, body)
    except (SourceError, ImportError) as exc:
        print(f"forge add: {exc}", file=sys.stderr)
        return 1
    print(f"queued ticket {ticket.id}: {ticket.title}")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    imp = subparsers.add_parser("import", help="import a JSON/CSV task registry as GitHub issues or tickets")
    imp.add_argument("file", nargs="?", help="registry file (default: [sources.registry] path)")
    imp.add_argument("--items-path", help="dotted path to the task list inside the JSON document, e.g. data.tasks")
    imp.add_argument("--id-field", help="field holding the task id (default: id)")
    imp.add_argument("--title-field", help="field holding the title (default: title)")
    imp.add_argument("--body-field", help="field holding the body (default: body)")
    imp.add_argument("--to", choices=("github", "registry"), default="github", help="issues (default) or tickets")
    imp.add_argument("--label", help="label for created issues (default: [sources.github] label, else forge)")
    imp.add_argument("--dry-run", action="store_true", help="show what would be created")
    imp.add_argument("--limit", type=int, help="create at most N new items")
    imp.set_defaults(func=_import_command)

    add = subparsers.add_parser("add", help="queue an ad-hoc request")
    add.add_argument("title")
    body = add.add_mutually_exclusive_group()
    body.add_argument("--body-file", help="markdown file with the request ('-' for stdin)")
    body.add_argument("--body", help="request text")
    add.set_defaults(func=_add_command)

#!/usr/bin/env python3
# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Render every factory diagram from docs/assets/factory-status.toml and the files present in the tree.

Status of a part (computed, never typed by hand):

* ``available``   every path in ``paths`` exists and every ``plan_tasks`` id is in ``done_tasks``;
* ``in PR #N``    not available and ``pr = N`` is set;
* ``in progress`` not available, no ``pr``, but some paths exist or some tasks are done;
* ``designed``    nothing built yet.

Outputs: one SVG per template in ``scripts/diagram_templates`` (``[svg.<name>]`` tables) and a status overlay for
every mermaid block between ``<!-- factory-diagram:<name>:start -->`` and ``<!-- factory-diagram:<name>:end -->``
markers in README.md, docs/**/*.md and plans/**/*.md. ``--check`` regenerates everything in memory and fails when a
committed file differs, so a PR that finishes a part cannot forget to update its diagrams.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))

from diagram_templates import TEMPLATES  # noqa: E402
from diagram_templates.svgkit import Status, combine  # noqa: E402

STATUS_FILE = "docs/assets/factory-status.toml"
MARKDOWN_GLOBS = ("README.md", "docs/**/*.md", "plans/**/*.md")
PART_KEYS = {"id", "title", "short", "paths", "pr", "plan_tasks", "done_tasks"}
TOP_KEYS = {"plan", "part", "svg", "mermaid"}
TASK_ROW = re.compile(r"^\|\s*([A-Z]+\d+(?:\.\d+)?)\s*\|", re.M)
MARKER = re.compile(
    r"(?P<start><!-- factory-diagram:(?P<name>[a-z0-9][a-z0-9-]*):start -->\n)(?P<body>.*?)"
    r"(?P<end><!-- factory-diagram:(?P=name):end -->)",
    re.S,
)
GEN_START = "%% factory-status:start (generated from docs/assets/factory-status.toml; do not edit)"
GEN_END = "%% factory-status:end"
MERMAID_CLASS = {"available": "available", "pr": "inpr", "progress": "progress", "designed": "designed"}
CLASS_DEFS = (
    "classDef available fill:#d1fae5,stroke:#10b981,color:#064e3b",
    "classDef inpr fill:#fef3c7,stroke:#d97706,color:#78350f",
    "classDef progress fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e",
    "classDef designed fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 5,color:#334155",
)
SEQ_PARTICIPANT = re.compile(
    r"^(?P<head>\s*(?:participant|actor)\s+(?P<id>[A-Za-z_][\w-]*)\s+as\s+)(?P<label>.*?)"
    r"(?:\s+\((?:available|in progress|designed|in PR #\d+)(?: · \d+/\d+ tasks)?\))?\s*$"
)
INSTRUCTIONS = (
    "Update docs/assets/factory-status.toml if this change finishes a part or plan task (remove `pr`, add "
    "`done_tasks`), then run `python scripts/render_factory_diagram.py` and commit the regenerated files."
)


class StatusError(Exception):
    """The status file is invalid; the message lists every problem found."""


@dataclass(frozen=True)
class Part:
    id: str
    title: str
    short: str
    paths: tuple[str, ...]
    pr: int | None
    plan_tasks: tuple[str, ...]
    done_tasks: tuple[str, ...]


class Context:
    """What a template sees: resolved slot statuses, every part with its status, and plan progress."""

    def __init__(self, model: Model, name: str, binds: dict[str, object], slots: tuple[str, ...]) -> None:
        self._model = model
        self._name = name
        self._binds = binds
        self._slots = slots
        self.parts = [(part, model.part_status[part.id]) for part in model.parts]
        self.plan_tasks = model.plan_tasks

    def status(self, slot: str) -> Status:
        if slot not in self._slots:
            raise KeyError(f"template {self._name} used undeclared slot {slot!r}")
        return self._model.resolve(self._binds.get(slot, slot))

    def plan_progress(self) -> tuple[int, int]:
        return (sum(len(p.done_tasks) for p in self._model.parts), len(self._model.plan_tasks))


class Model:
    def __init__(self, root: Path, data: dict) -> None:
        self.root = root
        errors: list[str] = []
        unknown = set(data) - TOP_KEYS
        if unknown:
            errors.append(f"unknown top-level keys: {', '.join(sorted(unknown))}")
        self.plan_path = data.get("plan")
        self.plan_tasks: tuple[str, ...] = ()
        if not isinstance(self.plan_path, str):
            errors.append("`plan` must name the plan markdown file")
        else:
            self.plan_tasks = _plan_task_ids(root / self.plan_path, self.plan_path, errors)
        self.parts = tuple(_parse_parts(data.get("part"), errors))
        self.part_by_id = {p.id: p for p in self.parts}
        self._check_tasks(errors)
        self.svg = data.get("svg", {})
        self.mermaid = data.get("mermaid", {})
        if not isinstance(self.svg, dict) or not isinstance(self.mermaid, dict):
            errors.append("`svg` and `mermaid` must be tables")
            self.svg, self.mermaid = {}, {}
        self._check_svg(errors)
        for name in sorted(self.mermaid):
            entry = self.mermaid[name]
            if not isinstance(entry, dict) or set(entry) - {"bind"} or not isinstance(entry.get("bind", {}), dict):
                errors.append(f"[mermaid.{name}] may only contain a `bind` table")
        if errors:
            raise StatusError("\n".join(f"- {e}" for e in errors))
        self.part_status = {p.id: self._part_status(p) for p in self.parts}
        self.task_owner = {task: p for p in self.parts for task in p.plan_tasks}

    def _check_tasks(self, errors: list[str]) -> None:
        known = set(self.plan_tasks)
        owner: dict[str, str] = {}
        for part in self.parts:
            for task in part.plan_tasks:
                if known and task not in known:
                    errors.append(f"part {part.id}: plan task {task} is not in {self.plan_path}")
                if task in owner:
                    errors.append(f"plan task {task} is listed by both {owner[task]} and {part.id}")
                owner.setdefault(task, part.id)
            extra = sorted(set(part.done_tasks) - set(part.plan_tasks))
            if extra:
                errors.append(f"part {part.id}: done_tasks {', '.join(extra)} are not in its plan_tasks")
        missing = [task for task in self.plan_tasks if task not in owner]
        if missing:
            errors.append(f"plan tasks not assigned to any part: {', '.join(missing)}")

    def _check_svg(self, errors: list[str]) -> None:
        for name in sorted(set(TEMPLATES) - set(self.svg)):
            errors.append(f"template {name} has no [svg.{name}] table")
        for name in sorted(self.svg):
            entry = self.svg[name]
            if name not in TEMPLATES:
                errors.append(f"[svg.{name}] has no template in scripts/diagram_templates")
                continue
            if not isinstance(entry, dict) or set(entry) - {"output", "bind"}:
                errors.append(f"[svg.{name}] may only set `output` and `bind`")
                continue
            if not _safe_path(entry.get("output")) or not entry["output"].endswith(".svg"):
                errors.append(f"[svg.{name}] output must be a relative .svg path")
            binds = entry.get("bind", {})
            slots = TEMPLATES[name].SLOTS
            for slot in sorted(set(binds) - set(slots)):
                errors.append(f"[svg.{name}.bind] {slot} is not a slot of the template ({', '.join(slots)})")
            for slot in slots:
                self.check_target(binds.get(slot, slot), f"[svg.{name}] slot {slot}", errors)

    def check_target(self, target: object, where: str, errors: list[str]) -> None:
        targets = target if isinstance(target, list) else [target]
        if not targets:
            errors.append(f"{where}: empty binding")
        for item in targets:
            if not isinstance(item, str) or (item not in self.part_by_id and item not in self.plan_tasks):
                errors.append(f"{where}: {item!r} is neither a part id nor a plan task id")

    def _part_status(self, part: Part) -> Status:
        present = [p for p in part.paths if (self.root / p).exists()]
        done = len(part.done_tasks)
        total = len(part.plan_tasks)
        tasks = f"{done}/{total} tasks" if total else ""
        if len(present) == len(part.paths) and done == total:
            return Status("available", "available", part.short, tasks)
        if part.pr is not None:
            return Status("pr", f"in PR #{part.pr}", part.short, tasks)
        if present or done:
            return Status("progress", "in progress", part.short, tasks)
        return Status("designed", "designed", part.short, tasks)

    def resolve(self, target: object) -> Status:
        if isinstance(target, list):
            return combine(tuple(self.resolve(item) for item in target))
        if target in self.part_status:
            return self.part_status[target]
        key = "available" if target in self.task_owner[target].done_tasks else "designed"
        return Status(key, key, target, f"task {target}")


def _plan_task_ids(path: Path, name: str, errors: list[str]) -> tuple[str, ...]:
    if not path.is_file():
        errors.append(f"plan file {name} does not exist")
        return ()
    text = path.read_text(encoding="utf-8")
    section = re.search(r"^## Task list\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not section:
        errors.append(f"{name} has no '## Task list' section")
        return ()
    ids = TASK_ROW.findall(section.group(1))
    if not ids:
        errors.append(f"{name}: the task list has no task rows")
    return tuple(dict.fromkeys(ids))


def _safe_path(value: object) -> bool:
    if not isinstance(value, str) or not value or "\\" in value:
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and ".." not in path.parts and ":" not in value


def _str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def _parse_parts(raw: object, errors: list[str]):
    if not isinstance(raw, list) or not raw:
        errors.append("at least one [[part]] table is required")
        return
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        where = f"part #{index + 1}"
        if not isinstance(entry, dict):
            errors.append(f"{where} must be a table")
            continue
        pid = entry.get("id")
        if isinstance(pid, str) and pid:
            where = f"part {pid}"
        else:
            errors.append(f"{where}: `id` is required")
            continue
        for key in sorted(set(entry) - PART_KEYS):
            errors.append(f"{where}: unknown key `{key}`")
        if pid in seen:
            errors.append(f"{where}: duplicate id")
        seen.add(pid)
        title = entry.get("title")
        if not isinstance(title, str) or not title:
            errors.append(f"{where}: `title` is required")
        short = entry.get("short", title)
        paths = entry.get("paths")
        if not _str_list(paths) or not paths:
            errors.append(f"{where}: `paths` must be a non-empty list of repository paths")
            paths = []
        for path in paths:
            if not _safe_path(path):
                errors.append(f"{where}: path {path!r} must be relative, use '/' and stay inside the repository")
        pr = entry.get("pr")
        if pr is not None and (not isinstance(pr, int) or isinstance(pr, bool) or pr < 1):
            errors.append(f"{where}: `pr` must be a positive PR number")
            pr = None
        lists = {}
        for key in ("plan_tasks", "done_tasks"):
            value = entry.get(key, [])
            if not isinstance(value, list) or (value and not _str_list(value)):
                errors.append(f"{where}: `{key}` must be a list of task ids")
                value = []
            dupes = sorted({v for v in value if value.count(v) > 1})
            if dupes:
                errors.append(f"{where}: `{key}` repeats {', '.join(dupes)}")
            lists[key] = tuple(dict.fromkeys(value))
        yield Part(
            pid,
            title or pid,
            short if isinstance(short, str) and short else pid,
            tuple(paths),
            pr,
            lists["plan_tasks"],
            lists["done_tasks"],
        )


def load(root: Path) -> Model:
    path = root / STATUS_FILE
    if not path.is_file():
        raise StatusError(f"- {STATUS_FILE} does not exist")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise StatusError(f"- {STATUS_FILE}: {exc}") from exc
    return Model(root, data)


# ---------------------------------------------------------------- mermaid


def _node_tokens(kind: str, body: list[str]) -> set[str]:
    tokens: set[str] = set()
    for line in body:
        text = re.sub(r'"[^"]*"|\|[^|]*\|', " ", line)
        if kind == "state":
            text = text.split(":", 1)[0]
        tokens.update(re.findall(r"[A-Za-z_][\w]*", text))
    return tokens


def _diagram_kind(body: list[str], where: str) -> str:
    first = next((line.strip() for line in body if line.strip() and not line.strip().startswith("%%")), "")
    if first.startswith(("flowchart", "graph")):
        return "flow"
    if first.startswith("stateDiagram"):
        return "state"
    if first.startswith("sequenceDiagram"):
        return "sequence"
    raise StatusError(f"- {where}: unsupported mermaid diagram type {first!r}")


def render_mermaid_block(model: Model, name: str, inner: str, rel_file: str) -> str:
    where = f"{rel_file} factory-diagram:{name}"
    lines = inner.split("\n")
    try:
        open_at = next(i for i, line in enumerate(lines) if line.strip() == "```mermaid")
        close_at = next(i for i in range(open_at + 1, len(lines)) if lines[i].strip() == "```")
    except StopIteration:
        raise StatusError(f"- {where}: markers must wrap one ```mermaid block") from None
    body: list[str] = []
    skipping = False
    for line in lines[open_at + 1 : close_at]:
        if line.strip().startswith("%% factory-status:start"):
            skipping = True
        elif line.strip() == GEN_END:
            skipping = False
        elif not skipping:
            body.append(line)
    while body and not body[-1].strip():
        body.pop()
    kind = _diagram_kind(body, where)
    entry = model.mermaid.get(name, {})
    binds = dict(entry.get("bind", {}))
    tokens = _node_tokens(kind, body)
    errors: list[str] = []
    for node in sorted(binds):
        if node not in tokens:
            errors.append(f"{where}: bound node {node} does not appear in the diagram")
        model.check_target(binds[node], f"{where} node {node}", errors)
    if kind != "sequence":
        for token in sorted(tokens):
            task = token.replace("_", ".")
            if token not in binds and task in model.plan_tasks and task != token:
                binds[token] = task
    if errors:
        raise StatusError("\n".join(f"- {e}" for e in errors))

    indent = "    "
    if kind == "sequence":
        out_body = []
        for line in body:
            match = SEQ_PARTICIPANT.match(line)
            if match and match["id"] in binds:
                badge = model.resolve(binds[match["id"]]).badge()
                line = f"{match['head']}{match['label']} ({badge})"
            out_body.append(line)
        generated: list[str] = []
        legend = "participant labels carry the live status of the code behind them"
    else:
        out_body = body
        by_class: dict[str, list[str]] = {}
        for node in sorted(binds):
            by_class.setdefault(MERMAID_CLASS[model.resolve(binds[node]).key], []).append(node)
        generated = [indent + GEN_START, *(indent + d for d in CLASS_DEFS)]
        for cls in MERMAID_CLASS.values():
            nodes = by_class.get(cls, [])
            if kind == "flow" and nodes:
                generated.append(f"{indent}class {','.join(nodes)} {cls}")
            else:
                generated.extend(f"{indent}class {node} {cls}" for node in nodes)
        generated.append(indent + GEN_END)
        legend = (
            "green = available on main · amber = built, in an open PR · blue = partly built · "
            "grey dashed = designed, not built yet"
        )
    status_link = os.path.relpath(STATUS_FILE, PurePosixPath(rel_file).parent.as_posix() or ".").replace("\\", "/")
    return "\n".join(
        [
            "```mermaid",
            *out_body,
            *generated,
            "```",
            "",
            f"<sub>Live status from [factory-status.toml]({status_link}): {legend}. "
            "Regenerate with <code>python scripts/render_factory_diagram.py</code>.</sub>",
            "",
        ]
    )


def markdown_files(root: Path) -> list[Path]:
    found = {p for pattern in MARKDOWN_GLOBS for p in root.glob(pattern) if p.is_file()}
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def render_markdown(model: Model, root: Path) -> tuple[dict[str, str], set[str]]:
    outputs: dict[str, str] = {}
    names: dict[str, str] = {}
    for path in markdown_files(root):
        rel = path.relative_to(root).as_posix()
        text = _read(path)
        if "factory-diagram:" not in text:
            continue

        def replace(match: re.Match, rel: str = rel) -> str:
            name = match["name"]
            if name in names:
                raise StatusError(f"- diagram name {name} is used in both {names[name]} and {rel}")
            names[name] = rel
            return match["start"] + render_mermaid_block(model, name, match["body"], rel) + match["end"]

        new = MARKER.sub(replace, text)
        if new != text or MARKER.search(text):
            outputs[rel] = new
    unused = sorted(set(model.mermaid) - set(names))
    if unused:
        raise StatusError(
            "\n".join(f"- [mermaid.{n}] has no factory-diagram:{n} markers in any markdown file" for n in unused)
        )
    return outputs, set(names)


# ---------------------------------------------------------------- driver


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def render_all(root: Path) -> dict[str, str]:
    model = load(root)
    outputs: dict[str, str] = {}
    for name in sorted(model.svg):
        entry = model.svg[name]
        module = TEMPLATES[name]
        outputs[entry["output"]] = module.render(Context(model, name, entry.get("bind", {}), module.SLOTS))
    markdown, _ = render_markdown(model, root)
    outputs.update(markdown)
    return outputs


def summary(root: Path) -> list[str]:
    model = load(root)
    return [f"{p.id:<11} {model.part_status[p.id].badge()}" for p in model.parts]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="fail if any generated file is out of date")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="repository root (default: the checkout containing this script)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        outputs = render_all(root)
    except StatusError as exc:
        print(f"{STATUS_FILE} is invalid:\n{exc}", file=sys.stderr)
        return 2
    stale = [
        rel for rel, content in sorted(outputs.items()) if not (root / rel).is_file() or _read(root / rel) != content
    ]
    if args.check:
        if stale:
            print("Factory diagrams are out of date: " + ", ".join(stale), file=sys.stderr)
            print(INSTRUCTIONS, file=sys.stderr)
            return 1
        print(f"Factory diagrams are up to date ({len(outputs)} files).")
        return 0
    for rel in stale:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(outputs[rel].encode("utf-8"))
        print(f"wrote {rel}")
    for line in summary(root):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

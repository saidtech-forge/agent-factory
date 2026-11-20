# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""`forge init`: opt a Git/GitHub project into Agent Factory without clobbering its customisations."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from agent_factory.opsutil import (
    INTAKE_LABEL,
    STATE_IGNORE_ENTRY,
    gh,
    git,
    labels_for,
    root_from_args,
)

INTEGRATIONS = {
    "claude": (Path(".claude/commands/forge.md"), "claude_forge.md"),
    "opencode": (Path(".opencode/commands/forge.md"), "opencode_forge.md"),
}

CONFIG_TEMPLATE = """\
# Agent Factory project configuration. Commit this file.
# Commented-out values are the built-in defaults: uncomment a line to change it.
# Check the result with `forge doctor` (add --run-checks to execute the verify commands).
version = 1

[project]
base_branch = {base_branch}

[defaults]
runtime = "claude"       # claude | codex | hermes | opencode | command | a [runtimes.<name>] entry
# model = "sonnet"       # omit to use the runtime's own default model
# profile = "reviewer"   # Hermes bot profile, for the hermes runtime
# timeout_minutes = 30   # per agent attempt
# concurrency = 1        # tickets advanced in parallel by `forge run`
# max_cycles = 3         # implement -> review loops before the ticket needs the owner

[verify]
# Non-interactive checks, read from the base branch so a ticket cannot weaken them. No auto-fix flags.
# commands = ["ruff check .", "pytest -q"]
commands = []
# Modifying or deleting these paths fails verify; adding new files does not.
protected = [".forge/**", ".github/workflows/**"]
# shell = "bash"         # on Windows, Git for Windows bash is used when unset

[land]
# auto = false           # true: merge (normal merge commit) once every landing condition holds
# wait_minutes = 60      # waiting longer than this escalates to the owner
# required_checks = "required"   # required | all | none

# Optional external review gate:
# [land.review_bot]
# login = "chatgpt-codex-connector[bot]"
# request = "@codex review"

# Per-role runtime/model. Roles: triager, planner, implementer, reviewer-correctness,
# reviewer-tests, reviewer-security, reviewer-experience, signer.
# [roles.implementer]
# runtime = "codex"
# model = "gpt-5-codex"
# [roles.signer]
# runtime = "hermes"
# profile = "solution-architect"   # a Hermes bot profile

# A user-defined runtime (placeholders: {{prompt_file}} {{cwd}} {{model}} {{output_file}}):
# [runtimes.mytool]
# kind = "command"
# argv = ["mytool", "--prompt-file", "{{prompt_file}}", "--out", "{{output_file}}"]

# Prompt order. "shared-prefix" sends the shared ticket data first and the role/persona last, so parallel reviewers
# and council seats can reuse a cached prefix; measure it first with `forge ab prompts --runtime <name>`.
# [prompts]
# layout = "persona-first"   # persona-first | shared-prefix

[sources.github]
enabled = true
label = {label}          # only collaborators with triage/write access can apply it

# [sources.registry]
# path = "tasks.json"
# items_path = "tasks"
# id_field = "id"
# title_field = "title"
# body_field = "body"
"""

ROLES_README = """\
# Role prompt overrides

Agent Factory ships a built-in prompt for every role. To replace one for this project, add
`<role>.md` in this directory, for example `implementer.md` or `reviewer-security.md`.

Roles: triager, planner, implementer, reviewer-correctness, reviewer-tests, reviewer-security,
reviewer-experience, signer.

An override replaces the whole built-in prompt, so keep its required final verdict line intact.
Overrides are read from the base branch; a ticket cannot change the prompts used to judge it.
"""


@dataclass
class InitOptions:
    offline: bool = False
    force: bool = False
    integrations: list[str] = field(default_factory=list)
    base_branch: str | None = None
    label: str = INTAKE_LABEL


def _asset(name: str) -> str:
    return resources.files("agent_factory").joinpath("ops_assets", name).read_text(encoding="utf-8")


def _normalise(text: str) -> str:
    return text.replace("\r\n", "\n")


def _detect_base_branch(root: Path) -> str:
    head = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head.returncode == 0 and "/" in head.stdout.strip():
        return head.stdout.strip().split("/", 1)[1]
    current = git(root, "branch", "--show-current")
    return current.stdout.strip() or "main"


def _write_managed(root: Path, rel: Path, content: str, force: bool) -> str:
    target = root / rel
    if target.exists():
        existing = _normalise(target.read_text(encoding="utf-8", errors="replace"))
        if existing == content:
            return "unchanged"
        if not force:
            return "kept (customised; use --force to replace)"
        backup = target.with_name(target.name + ".bak")
        backup.write_bytes(target.read_bytes())
        target.write_bytes(content.encode("utf-8"))
        return f"replaced (previous copy in {backup.name})"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))
    return "created"


def _ensure_gitignore(root: Path) -> str:
    path = root / ".gitignore"
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    accepted = {STATE_IGNORE_ENTRY, STATE_IGNORE_ENTRY.rstrip("/"), "/" + STATE_IGNORE_ENTRY, "/.forge/state"}
    if any(line.strip() in accepted for line in text.splitlines()):
        return "unchanged"
    prefix = "" if not text or text.endswith("\n") else "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{prefix}# Agent Factory runtime state\n{STATE_IGNORE_ENTRY}\n")
    return "updated"


def ensure_labels(root: Path, intake_label: str) -> tuple[bool, list[str]]:
    """Create missing labels; existing labels keep their colour and description. Returns (ok, messages)."""
    listed = gh(root, "label", "list", "--json", "name", "--limit", "1000")
    if listed.returncode != 0:
        return False, [f"cannot list labels: {listed.stderr.strip() or listed.stdout.strip()}"]
    try:
        existing = {item["name"] for item in json.loads(listed.stdout or "[]")}
    except (ValueError, KeyError, TypeError) as exc:
        return False, [f"unexpected `gh label list` output: {exc}"]
    ok, messages = True, []
    for name, (colour, description) in labels_for(intake_label).items():
        if name in existing:
            messages.append(f"label {name}: unchanged")
            continue
        made = gh(root, "label", "create", name, "--color", colour, "--description", description)
        ok = ok and made.returncode == 0
        messages.append(f"label {name}: " + ("created" if made.returncode == 0 else f"FAILED {made.stderr.strip()}"))
    return ok, messages


def init_project(root: Path, options: InitOptions) -> int:
    """0 = done, 1 = partially done (labels could not be created), 2 = not a git repository / bad options."""
    root = Path(root)
    top = git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        print(f"forge init: {root} is not inside a git repository", file=sys.stderr)
        return 2
    unknown = sorted(set(options.integrations) - INTEGRATIONS.keys())
    if unknown:
        print(f"forge init: unknown integration(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    root = Path(top.stdout.strip()).resolve()
    base = options.base_branch or _detect_base_branch(root)
    files = {
        Path(".forge/config.toml"): CONFIG_TEMPLATE.format(
            base_branch=json.dumps(base), label=json.dumps(options.label)
        ),
        Path(".forge/roles/README.md"): ROLES_README,
    }
    for name in dict.fromkeys(options.integrations):
        rel, asset = INTEGRATIONS[name]
        files[rel] = _normalise(_asset(asset))
    for rel, content in files.items():
        print(f"{rel.as_posix()}: {_write_managed(root, rel, content, options.force)}")
    print(f".gitignore ({STATE_IGNORE_ENTRY}): {_ensure_gitignore(root)}")
    if options.offline:
        print("labels: skipped (--offline)")
        return 0
    ok, messages = ensure_labels(root, options.label)
    for message in messages:
        print(message)
    if not ok:
        print("forge init: GitHub labels incomplete; fix `gh auth status` or rerun with --offline", file=sys.stderr)
        return 1
    return 0


def _command(args: argparse.Namespace) -> int:
    options = InitOptions(
        offline=args.offline,
        force=args.force,
        integrations=list(args.with_ or []),
        base_branch=args.base_branch,
        label=args.label,
    )
    return init_project(root_from_args(args), options)


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("init", help="opt this repository into Agent Factory (.forge/, labels, wrappers)")
    parser.add_argument("--offline", action="store_true", help="skip GitHub label creation")
    parser.add_argument("--force", action="store_true", help="replace customised managed files (keeps a .bak copy)")
    parser.add_argument(
        "--with",
        dest="with_",
        action="append",
        choices=sorted(INTEGRATIONS),
        metavar="{" + ",".join(sorted(INTEGRATIONS)) + "}",
        help="add an agent integration wrapper (repeatable)",
    )
    parser.add_argument("--base-branch", help="base branch to land on (default: origin's HEAD branch)")
    parser.add_argument("--label", default=INTAKE_LABEL, help="intake label for GitHub issues (default: forge)")
    parser.set_defaults(func=_command)

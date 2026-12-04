# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Project configuration: `.forge/config.toml` loaded with tomllib and validated into a frozen `Config`.

Schema (every table and key is optional unless noted):

    version = 1
    [project]   base_branch = "main"
    [defaults]  runtime = "claude"; model = "..."; timeout_minutes = 30; concurrency = 1; max_cycles = 3
    [verify]    commands = ["..."]; protected = [".forge/**", ".github/workflows/**"]; shell = "bash"
    [land]      auto = false; wait_minutes = 60; required_checks = "required" | "all" | "none"
                poll_seconds = 30; poll_max_seconds = 300; watch_seconds = 0   (adaptive landing check, P1.6)
    [land.review_bot]  login = "..."; request = "@codex review"
    [roles.<role>]     runtime = "..."; model = "..."; profile = "..."; timeout_minutes = 30
    [roles.defaults]   same keys as [roles.<role>]; refines [defaults] for every role
    [roles.signer.alternate]  runtime = "..."; model = "..."; profile = "..."   (independent signer for high risk)
    [roles.panel]      low|medium|high|security|ui|data|infra = ["reviewer-...", ...]  (review panel overrides)
    [roles.weight_timeouts]  light|standard|heavy = <seconds>  (fast-fail cap for read-only steps; 0 = none)
    [preflight] enabled = true; tools = ["..."]; lock_wait_seconds = 5  (checks before every paid attempt, P1.1)
    [runtimes.<name>]  adapter overrides: kind, binary, model, argv*, extra_args, ... (see RUNTIME_*_KEYS); agent
                       environment variables are listed in `.forge/env.toml` instead (agent_factory.envlist)
    [sources.<name>]   source settings (free-form, interpreted by the sources layer)
    [prompts]   layout = "persona-first" | "shared-prefix"  (prompt order, design 7.3.3; owner decision W8)
    [roles.<role>]     group = "<group>"   (instead of runtime/model/profile; see agent_factory.ext.settings)
    [groups.*] [group_policy] [skills] [jev] [council] [budget] [connectors.*]
                       extension tables, validated by agent_factory.ext.settings.parse_extensions()

Unknown tables or keys in the fixed sections are rejected so that typos never silently change behaviour.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_factory.ext.settings import (
    BudgetSettings,
    CouncilSettings,
    GroupPolicy,
    GroupSettings,
    JevSettings,
    MahmoudOSConnector,
    SkillsSettings,
    parse_extensions,
)

CONFIG_RELPATH = Path(".forge") / "config.toml"

BUILTIN_ROLES = (
    "triager",
    "planner",
    "implementer",
    "reviewer-correctness",
    "reviewer-tests",
    "reviewer-security",
    "reviewer-experience",
    "signer",
    "council",
    "router",
    "skill-ranker",
)
BUILTIN_RUNTIMES = ("claude", "codex", "hermes", "opencode", "command")
REQUIRED_CHECKS_MODES = ("required", "all", "none")
DEFAULT_PROTECTED = (".forge/**", ".github/workflows/**")
PROMPT_LAYOUTS = ("persona-first", "shared-prefix")
WEIGHTS = ("light", "standard", "heavy")
DEFAULT_WEIGHT_TIMEOUTS = {"light": 120}

_TOP_LEVEL = {
    "version",
    "project",
    "defaults",
    "verify",
    "land",
    "roles",
    "runtimes",
    "sources",
    "groups",
    "group_policy",
    "skills",
    "jev",
    "council",
    "budget",
    "connectors",
    "prompts",
    "preflight",
}
_SECTION_KEYS = {
    "project": {"base_branch"},
    "defaults": {"runtime", "model", "profile", "timeout_minutes", "concurrency", "max_cycles"},
    "verify": {"commands", "protected", "shell"},
    "land": {
        "auto",
        "wait_minutes",
        "required_checks",
        "review_bot",
        "poll_seconds",
        "poll_max_seconds",
        "watch_seconds",
    },
    "prompts": {"layout"},
    "preflight": {"enabled", "tools", "lock_wait_seconds"},
}
_ROLE_KEYS = {"runtime", "model", "profile", "timeout_minutes"}
_ROLE_GROUP_EXCLUSIVE = ("runtime", "model", "profile")
_ALTERNATE_KEYS = {"runtime", "model", "profile"}
PANEL_KEYS = ("low", "medium", "high", "ui", "security", "data", "infra")
_REVIEW_BOT_KEYS = {"login", "request"}


class ConfigError(Exception):
    """Invalid or unreadable configuration. `path` is the offending file, `message` the reason."""

    def __init__(self, path: Path, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


@dataclass(frozen=True)
class Config:
    project_root: Path
    base_branch: str
    concurrency: int
    max_cycles: int
    verify_commands: list[str]
    protected: list[str]
    shell: str | None
    land_auto: bool
    land_wait_minutes: int
    required_checks: str
    review_bot: dict | None
    roles: dict[str, dict]
    runtimes: dict[str, dict]
    sources: dict[str, dict]
    review_panel: dict[str, list[str]] = field(default_factory=dict)
    signer_alternate: dict | None = None
    groups: dict[str, GroupSettings] = field(default_factory=dict)
    group_policy: GroupPolicy = field(default_factory=GroupPolicy)
    skills: SkillsSettings = field(default_factory=SkillsSettings)
    jev: JevSettings = field(default_factory=JevSettings)
    council: CouncilSettings | None = None
    budget: BudgetSettings = field(default_factory=BudgetSettings)
    connectors: dict[str, MahmoudOSConnector] = field(default_factory=dict)
    prompt_layout: str = "persona-first"
    weight_timeouts: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHT_TIMEOUTS))
    preflight_enabled: bool = True
    preflight_tools: list[str] = field(default_factory=list)
    preflight_lock_wait_seconds: int = 5
    land_poll_seconds: int = 30
    land_poll_max_seconds: int = 300
    land_watch_seconds: int = 0


class _Reader:
    def __init__(self, path: Path) -> None:
        self.path = path

    def fail(self, message: str) -> ConfigError:
        return ConfigError(self.path, message)

    def table(self, data: dict, key: str, where: str) -> dict:
        value = data.get(key, {})
        if not isinstance(value, dict):
            raise self.fail(f"{where}{key} must be a table")
        return value

    def only_keys(self, data: dict, allowed: set[str], where: str) -> None:
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise self.fail(f"unknown key(s) in {where}: {', '.join(unknown)}")

    def string(self, data: dict, key: str, where: str, default: str | None) -> str | None:
        value = data.get(key, default)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise self.fail(f"{where}.{key} must be a non-empty string")
        return value

    def integer(self, data: dict, key: str, where: str, default: int, minimum: int) -> int:
        value = data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise self.fail(f"{where}.{key} must be an integer")
        if value < minimum:
            raise self.fail(f"{where}.{key} must be >= {minimum}")
        return value

    def boolean(self, data: dict, key: str, where: str, default: bool) -> bool:
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise self.fail(f"{where}.{key} must be true or false")
        return value

    def string_list(self, data: dict, key: str, where: str, default: list[str]) -> list[str]:
        value = data.get(key, default)
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise self.fail(f"{where}.{key} must be a list of non-empty strings")
        return list(value)


# [runtimes.<name>] adapter overrides, by value type (interpreted by agent_factory.runtimes).
RUNTIME_STRING_KEYS = frozenset(
    {"kind", "binary", "model", "prompt", "output", "usage", "prompt_via", "read_only_agent", "write_agent", "commit"}
)
RUNTIME_LIST_KEYS = frozenset(
    {
        "argv",
        "argv_read_only",
        "argv_write",
        "extra_args",
        "read_only_args",
        "write_args",
        "version_argv",
        "add_dirs",
        "auth_argv",
    }
)
RUNTIME_INT_KEYS = frozenset({"max_turns"})
# Native skill delivery (design 8.5), off by default: Hermes `--skills`, Claude `--disable-slash-commands`.
RUNTIME_BOOL_KEYS = frozenset({"native_skills", "exclusive_skills"})
RUNTIME_KINDS = ("claude", "codex", "hermes", "opencode", "command")


# Tool selection belongs to forge (E-1): `--tools` gets each role's list, so configured arguments may not name tools.
TOOL_FLAGS = ("--tools", "--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools")
TOOL_ARG_KEYS = ("read_only_args", "write_args", "extra_args")
# E-1: configured args may not add tools (tool servers, settings with permission rules) or skip permission checks.
WIDENING_FLAGS = ("--mcp-config", "--settings")
BYPASS_FLAGS = ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions")


def tool_arg_problem(args: list[str]) -> str | None:
    """Why a configured argument list would change a role's tools or permissions, or None."""
    for index, arg in enumerate(args):
        name, inline, value = arg.partition("=")
        if name in TOOL_FLAGS:
            return f"{name} is set by forge from each role's tools in .forge/env.toml; remove it here"
        if name in WIDENING_FLAGS:
            return f"{name} would add tools or permissions beyond the role's list in .forge/env.toml (E-1)"
        if name in BYPASS_FLAGS:
            return f"{name} is not allowed: it skips the permission checks that hold a role to its tools (E-1)"
        if name == "--permission-mode":
            mode = value if inline else (args[index + 1] if index + 1 < len(args) else "")
            if mode.strip().lower() == "bypasspermissions":
                return "--permission-mode bypassPermissions is not allowed: it skips every permission check (E-1)"
    return None


def _check_runtime_overrides(reader: _Reader, name: str, overrides: dict) -> None:
    where = f"runtimes.{name}"
    if "env" in overrides:
        raise reader.fail(
            f"[{where}] env is not supported: list each variable, with its reason, per runtime and role in"
            " .forge/env.toml on the base branch"
        )
    allowed = RUNTIME_STRING_KEYS | RUNTIME_LIST_KEYS | RUNTIME_INT_KEYS | RUNTIME_BOOL_KEYS
    reader.only_keys(overrides, set(allowed), f"[{where}]")
    for key in overrides:
        if key in RUNTIME_STRING_KEYS:
            reader.string(overrides, key, where, None)
        elif key in RUNTIME_LIST_KEYS:
            reader.string_list(overrides, key, where, [])
        elif key in RUNTIME_INT_KEYS:
            reader.integer(overrides, key, where, 1, 1)
        elif key in RUNTIME_BOOL_KEYS:
            reader.boolean(overrides, key, where, False)
    for key in TOOL_ARG_KEYS:
        problem = tool_arg_problem([str(a) for a in overrides.get(key, [])])
        if problem:
            raise reader.fail(f"{where}.{key}: {problem}")
    if overrides.get("commit") not in (None, "agent", "tool"):
        raise reader.fail(f'{where}.commit must be "agent" or "tool"')
    kind = overrides.get("kind")
    if kind is not None and kind not in RUNTIME_KINDS:
        raise reader.fail(f"{where}.kind must be one of {', '.join(RUNTIME_KINDS)}")
    if kind == "command" and not any(k in overrides for k in ("argv", "argv_read_only", "argv_write")):
        raise reader.fail(f'{where}: kind = "command" needs argv (or argv_read_only and argv_write)')
    if (kind or name) == "claude":
        from agent_factory.runtimes.claude import unsafe_arg

        for key in ("read_only_args", "write_args", "extra_args"):
            problem = unsafe_arg(overrides.get(key, []))
            if problem:
                raise reader.fail(f"{where}.{key}: {problem}")


def parse_config(project_root: Path, text: str, path: Path | None = None) -> Config:
    """Validate TOML text as a forge config. `path` is only used in error messages."""
    path = path or project_root / CONFIG_RELPATH
    reader = _Reader(path)
    try:
        data: dict[str, Any] = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise reader.fail(f"invalid TOML: {exc}") from exc

    reader.only_keys(data, _TOP_LEVEL, "the top level")
    if "version" in data:
        reader.integer(data, "version", "config", 1, 1)
    sections = {name: reader.table(data, name, "") for name in _SECTION_KEYS}
    for name, section in sections.items():
        reader.only_keys(section, _SECTION_KEYS[name], f"[{name}]")

    project, defaults, verify, land = (sections[name] for name in ("project", "defaults", "verify", "land"))
    base_branch = reader.string(project, "base_branch", "project", "main")

    raw_roles = dict(reader.table(data, "roles", ""))
    # [roles.defaults] refines [defaults] for every role (same keys as a [roles.<role>] table).
    role_defaults = raw_roles.pop("defaults", {})
    if not isinstance(role_defaults, dict):
        raise reader.fail("[roles.defaults] must be a table")
    reader.only_keys(role_defaults, _ROLE_KEYS, "[roles.defaults]")
    defaults = {**defaults, **role_defaults}
    where_defaults = "roles.defaults" if role_defaults else "defaults"

    default_runtime = reader.string(defaults, "runtime", where_defaults, "claude")
    default_model = reader.string(defaults, "model", where_defaults, None)
    default_profile = reader.string(defaults, "profile", where_defaults, None)
    default_timeout = reader.integer(defaults, "timeout_minutes", where_defaults, 30, 1)

    runtimes = reader.table(data, "runtimes", "")
    for name, overrides in runtimes.items():
        if not isinstance(overrides, dict):
            raise reader.fail(f"[runtimes.{name}] must be a table")
        _check_runtime_overrides(reader, name, overrides)
    known_runtimes = set(BUILTIN_RUNTIMES) | set(runtimes)
    if default_runtime not in known_runtimes:
        raise reader.fail(f"{where_defaults}.runtime: unknown runtime {default_runtime!r}")

    review_panel: dict[str, list[str]] = {}
    panel = raw_roles.pop("panel", {})
    if not isinstance(panel, dict):
        raise reader.fail("[roles.panel] must be a table")
    reader.only_keys(panel, set(PANEL_KEYS), "[roles.panel]")
    reviewers = {role for role in BUILTIN_ROLES if role.startswith("reviewer-")}
    for key in panel:
        names = reader.string_list(panel, key, "roles.panel", [])
        unknown = sorted(set(names) - reviewers)
        if unknown:
            raise reader.fail(f"roles.panel.{key}: unknown reviewer(s) {', '.join(unknown)}")
        if key in ("low", "medium", "high") and not names:
            raise reader.fail(f"roles.panel.{key}: a risk level needs at least one reviewer")
        review_panel[key] = names
    weight_timeouts = dict(DEFAULT_WEIGHT_TIMEOUTS)
    timeouts = raw_roles.pop("weight_timeouts", {})
    if not isinstance(timeouts, dict):
        raise reader.fail("[roles.weight_timeouts] must be a table")
    reader.only_keys(timeouts, set(WEIGHTS), "[roles.weight_timeouts]")
    weight_timeouts.update({key: reader.integer(timeouts, key, "roles.weight_timeouts", 0, 0) for key in timeouts})
    signer_alternate = None
    signer_table = raw_roles.get("signer")
    if isinstance(signer_table, dict) and "alternate" in signer_table:
        signer_table = dict(signer_table)
        alternate = signer_table.pop("alternate")
        raw_roles["signer"] = signer_table
        if not isinstance(alternate, dict):
            raise reader.fail("[roles.signer.alternate] must be a table")
        reader.only_keys(alternate, _ALTERNATE_KEYS, "[roles.signer.alternate]")
        signer_alternate = {
            key: reader.string(alternate, key, "roles.signer.alternate", None) for key in _ALTERNATE_KEYS
        }
        if not signer_alternate["runtime"]:
            raise reader.fail("roles.signer.alternate.runtime is required")
        if signer_alternate["runtime"] not in known_runtimes:
            raise reader.fail(f"roles.signer.alternate.runtime: unknown runtime {signer_alternate['runtime']!r}")
    max_cycles = reader.integer(defaults, "max_cycles", "defaults", 3, 1)
    ext = parse_extensions(
        reader,
        data,
        roles=BUILTIN_ROLES,
        known_runtimes=known_runtimes,
        max_cycles=max_cycles,
        project_root=project_root,
    )
    if ext.jev.enabled or ext.jev.decisions:
        from agent_factory.ext import engine

        try:  # the project's decision tables merged with the built-in ones (design 6.9.2)
            engine.resolve(ext)
        except engine.EngineError as exc:
            raise reader.fail(str(exc)) from exc
    roles: dict[str, dict] = {}
    for role in BUILTIN_ROLES:
        roles[role] = {
            "runtime": default_runtime,
            "model": default_model,
            "profile": default_profile,
            "timeout_minutes": default_timeout,
        }
    for role, settings in raw_roles.items():
        where = f"roles.{role}"
        if role not in BUILTIN_ROLES:
            raise reader.fail(f"unknown role {role!r} (known: {', '.join(BUILTIN_ROLES)})")
        if not isinstance(settings, dict):
            raise reader.fail(f"[{where}] must be a table")
        reader.only_keys(settings, _ROLE_KEYS | {"group"}, f"[{where}]")
        group = reader.string(settings, "group", where, None)
        if group is not None:
            if group not in ext.groups:
                raise reader.fail(f"{where}.group: unknown group {group!r}")
            clash = [key for key in _ROLE_GROUP_EXCLUSIVE if key in settings]
            if clash:
                raise reader.fail(f"{where} sets group and {', '.join(clash)}; a role uses a group or one runtime")
        runtime = reader.string(settings, "runtime", where, default_runtime)
        if runtime not in known_runtimes:
            raise reader.fail(f"{where}.runtime: unknown runtime {runtime!r}")
        roles[role] = {
            "runtime": runtime,
            "model": reader.string(settings, "model", where, default_model),
            "profile": reader.string(settings, "profile", where, default_profile),
            "timeout_minutes": reader.integer(settings, "timeout_minutes", where, default_timeout, 1),
        }
        if group is not None:
            roles[role]["group"] = group

    required_checks = reader.string(land, "required_checks", "land", "required")
    if required_checks not in REQUIRED_CHECKS_MODES:
        raise reader.fail(f"land.required_checks must be one of {', '.join(REQUIRED_CHECKS_MODES)}")

    review_bot = None
    if "review_bot" in land:
        bot = land["review_bot"]
        if not isinstance(bot, dict):
            raise reader.fail("land.review_bot must be a table with login and request")
        reader.only_keys(bot, _REVIEW_BOT_KEYS, "[land.review_bot]")
        for key in sorted(_REVIEW_BOT_KEYS):
            if key not in bot:
                raise reader.fail(f"land.review_bot.{key} is required")
        review_bot = {
            "login": reader.string(bot, "login", "land.review_bot", None),
            "request": reader.string(bot, "request", "land.review_bot", None),
        }

    preflight = sections["preflight"]
    poll_seconds = reader.integer(land, "poll_seconds", "land", 30, 1)
    poll_max_seconds = reader.integer(land, "poll_max_seconds", "land", 300, 1)
    if poll_max_seconds < poll_seconds:
        raise reader.fail("land.poll_max_seconds must be >= land.poll_seconds")

    prompt_layout = reader.string(sections["prompts"], "layout", "prompts", "persona-first")
    if prompt_layout not in PROMPT_LAYOUTS:
        raise reader.fail(f"prompts.layout must be one of {', '.join(PROMPT_LAYOUTS)}")

    sources = reader.table(data, "sources", "")
    for name, settings in sources.items():
        if not isinstance(settings, dict):
            raise reader.fail(f"[sources.{name}] must be a table")

    return Config(
        project_root=project_root,
        base_branch=base_branch,
        concurrency=reader.integer(defaults, "concurrency", "defaults", 1, 1),
        max_cycles=max_cycles,
        verify_commands=reader.string_list(verify, "commands", "verify", []),
        protected=reader.string_list(verify, "protected", "verify", list(DEFAULT_PROTECTED)),
        shell=reader.string(verify, "shell", "verify", None),
        land_auto=reader.boolean(land, "auto", "land", False),
        land_wait_minutes=reader.integer(land, "wait_minutes", "land", 60, 1),
        required_checks=required_checks,
        review_bot=review_bot,
        roles=roles,
        runtimes={name: dict(overrides) for name, overrides in runtimes.items()},
        sources={name: dict(settings) for name, settings in sources.items()},
        review_panel=review_panel,
        signer_alternate=signer_alternate,
        groups=ext.groups,
        group_policy=ext.group_policy,
        skills=ext.skills,
        jev=ext.jev,
        council=ext.council,
        budget=ext.budget,
        connectors=ext.connectors,
        prompt_layout=prompt_layout,
        weight_timeouts=weight_timeouts,
        preflight_enabled=reader.boolean(preflight, "enabled", "preflight", True),
        preflight_tools=reader.string_list(preflight, "tools", "preflight", []),
        preflight_lock_wait_seconds=reader.integer(preflight, "lock_wait_seconds", "preflight", 5, 0),
        land_poll_seconds=poll_seconds,
        land_poll_max_seconds=poll_max_seconds,
        land_watch_seconds=reader.integer(land, "watch_seconds", "land", 0, 0),
    )


def load_config(project_root: Path) -> Config:
    project_root = Path(project_root).resolve()
    path = project_root / CONFIG_RELPATH
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(path, "not found; run `forge init` first") from exc
    except OSError as exc:
        raise ConfigError(path, f"cannot read: {exc}") from exc
    return parse_config(project_root, text, path)

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Claude Code adapter: `claude -p` with the prompt on stdin and a single JSON result object on stdout."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from itertools import takewhile
from pathlib import Path

from agent_factory.runtimes.base import (
    READ_ONLY,
    WRITE,
    Adapter,
    Invocation,
    ProcessOutcome,
    RuntimeConfigError,
    int_or_none,
)

# Every run gets `--tools` (the built-in tools that exist at all): the capability's set below, narrowed by the role's
# `tools` in .forge/env.toml, never widened. Removing tools is what actually holds: an allow-list alone was bypassed
# on this host by user-level settings, see docs/RUNTIMES-facts.md. Config may not name tool flags (config.TOOL_FLAGS);
# forge passes `--tools=<list>` (the `=` form: the option is variadic, so a following bare word would join the list).
READ_ONLY_TOOLS = ("Read", "Grep", "Glob")
WRITE_TOOLS = ("Read", "Grep", "Glob", "Edit", "Write", "NotebookEdit", "Bash")
READ_ONLY_ARGS = [
    "--permission-mode",
    "dontAsk",
    "--disallowedTools",
    "Edit,Write,NotebookEdit,Bash,PowerShell",
    "--strict-mcp-config",
]
# The implementer is hermetic too: user-level MCP servers (e.g. ones that keep a cache directory in the project)
# would leave untracked files in the ticket worktree. Add servers explicitly via write_args if a project needs one.
WRITE_ARGS = [
    "--permission-mode",
    "acceptEdits",
    "--allowedTools",
    ",".join(WRITE_TOOLS),
    "--strict-mcp-config",
]
# E-2, on every run and not replaceable by read_only_args/write_args: nothing in the worktree configures the agent.
# `--setting-sources user` skips the project and local sources: `.claude/settings*.json` (permission rules, hooks,
# env, output style), CLAUDE.md, .claude/CLAUDE.md, CLAUDE.local.md, .claude/rules, and project skills, commands,
# subagents and output styles; `--strict-mcp-config` skips `.mcp.json`. User settings still load, so the owner's own
# hooks (a guard asking before a push to main) keep running; `--safe-mode` is not used because it turns those off.
# Verified with planted files on 2.1.302, see docs/RUNTIMES-facts.md.
# They go right after `-p`, before any configured arg: a configured `--` or a trailing option that takes a value
# would otherwise turn them into prompt text or into that option's value.
CONTROLLED_SOURCES_ARGS = ["--setting-sources", "user", "--strict-mcp-config"]
# Auto memory (`~/.claude/projects/<repo>/memory/`, shared by every worktree of the repository) still loads under
# `--setting-sources user`, and an agent can write to it, so a later reviewer would read what an implementer "learnt".
CONTROLLED_SOURCES_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
# Configured args may not reopen a source: these are forge's to set, and a relative path would resolve inside the
# branch-controlled checkout the agent runs in.
FORBIDDEN_ARGS = ("--setting-sources", "--settings", "--safe-mode", "--bare")
PATH_ARGS = (
    "--mcp-config",
    "--plugin-dir",
    "--add-dir",
    "--agents",
    "--system-prompt-file",
    "--append-system-prompt-file",
)
# Before 2.1.211 path-scoped and nested `.claude/rules` loaded even with the project source excluded; before 2.1.314
# a settings file excluded by `--setting-sources` still supplied some settings (auto mode rules, saved consents).
E2_MIN_VERSION = (2, 1, 314)
JSON_ARGS = ("--mcp-config", "--agents")  # these also take inline JSON instead of a path
# The env forms of the refused flags, and env that adds instruction files.
FORBIDDEN_ENV = ("CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD")


def unsafe_arg(args: Sequence[str]) -> str | None:
    """Why a configured Claude argument list would undo E-2, or None when it is safe."""
    for index, arg in enumerate(args):
        if arg == "--":
            return "a bare -- is not allowed: it would turn the arguments after it into prompt text (E-2)"
        name, inline, value = arg.partition("=")
        if name in FORBIDDEN_ARGS:
            return f"{name} is not allowed: forge sets the settings sources itself (E-2)"
        if name in PATH_ARGS:
            values = [value] if inline else list(takewhile(lambda a: not a.startswith("-"), args[index + 1 :]))
            for item in values:
                if not ((name in JSON_ARGS and item.lstrip().startswith("{")) or Path(item).is_absolute()):
                    return f"{name} {item!r} is a relative path, which would resolve inside the ticket checkout (E-2)"
    return None


def parse_version(text: str) -> tuple[int, int, int] | None:
    """`2.1.302 (Claude Code)` -> (2, 1, 302); None when the text holds no version."""
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def unsafe_env(env: Mapping[str, str]) -> str | None:
    """Why a configured Claude env would undo E-2, or None when it is safe."""
    for name in FORBIDDEN_ENV:
        if name in env:
            return f"{name} is not allowed: it changes which settings or instruction files load (E-2)"
    config_dir = env.get("CLAUDE_CONFIG_DIR")
    if config_dir is not None and not Path(config_dir).is_absolute():
        return f"CLAUDE_CONFIG_DIR {config_dir!r} is a relative path, which would resolve inside the ticket checkout"
    memory = env.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")
    if memory is not None and memory != "1":
        return "CLAUDE_CODE_DISABLE_AUTO_MEMORY may only be 1: auto memory is shared by every worktree (E-2)"
    return None


def parse_result_json(stdout: str) -> dict | None:
    text = stdout.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("type") == "result":
            return data
    return None


class ClaudeRuntime(Adapter):
    name = "claude"
    binary = "claude"
    # `usage.input_tokens` excludes cache reads and writes (recorded: 2 + 4,816 + 8,289 = 13,107 prompt tokens), and
    # `output_tokens` includes thinking (`output_tokens_details.thinking_tokens` is a part of it).
    input_includes_cache = False
    restricts_tools = True
    env_names = {
        "CLAUDE_CONFIG_DIR": "claude: where its config and sign-in live",
        "ANTHROPIC_API_KEY": "claude: model login by API key",
        "CLAUDE_CODE_OAUTH_TOKEN": "claude: model login by token",
        "CLAUDE_CODE_GIT_BASH_PATH": "claude on Windows: the Git Bash it needs to start",
    }

    def tools(self, capability: str) -> tuple[str, ...]:
        allowed = READ_ONLY_TOOLS if capability == READ_ONLY else WRITE_TOOLS
        listed = self.policy.tools if self.policy is not None else None
        return allowed if listed is None else tuple(t for t in listed if t in allowed)

    def default_capability_args(self, capability: str) -> list[str]:
        return list(READ_ONLY_ARGS if capability == READ_ONLY else WRITE_ARGS)

    def forced_env(self) -> dict[str, str]:
        return dict(CONTROLLED_SOURCES_ENV)

    def env_problem(self, env: Mapping[str, str]) -> str | None:
        return unsafe_env(env)

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        configured = self.capability_args(capability)
        problem = unsafe_arg([*configured, *map(str, self.overrides.get("extra_args", []))])
        if problem:  # config load rejects these; a Config built another way must not get past them either
            raise RuntimeConfigError(f"runtime {self.name!r}: {problem}")
        argv = [exe, "-p", *CONTROLLED_SOURCES_ARGS]
        if capability == WRITE and self.overrides.get("exclusive_skills"):
            # P2, opt-in: only the skills forge put in the prompt apply (verified: no Skill-tool skills remain)
            argv.append("--disable-slash-commands")
        argv += ["--output-format", "json", "--no-session-persistence"]
        argv += [arg for arg in configured if arg != "--strict-mcp-config"]
        argv.append(f"--tools={','.join(self.tools(capability))}")
        if model:
            argv += ["--model", model]
        return Invocation(argv=argv, stdin_path=prompt_path)

    def parse(self, outcome: ProcessOutcome, inv: Invocation) -> tuple[int, str, dict | None]:
        data = parse_result_json(outcome.stdout)
        if data is None:
            return (outcome.exit_code or 1), "", None
        exit_code = outcome.exit_code
        if data.get("is_error") and exit_code == 0:
            exit_code = 1
        raw = data.get("usage") or {}
        models = list((data.get("modelUsage") or {}).keys())
        usage = {
            "input_tokens": int_or_none(raw.get("input_tokens")),
            "output_tokens": int_or_none(raw.get("output_tokens")),
            "cache_read_tokens": int_or_none(raw.get("cache_read_input_tokens")),
            "cache_write_tokens": int_or_none(raw.get("cache_creation_input_tokens")),
            "cost_usd": data.get("total_cost_usd"),
            "model": models[0] if models else None,
            "turns": int_or_none(data.get("num_turns")),
        }
        return exit_code, str(data.get("result") or ""), usage

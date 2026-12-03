# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Claude Code adapter: `claude -p` with the prompt on stdin and a single JSON result object on stdout."""

from __future__ import annotations

import json
from collections.abc import Sequence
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

# Read-only roles get only file-reading tools. Removing tools (--tools) is what actually holds: an allow-list alone
# was bypassed on this host by user-level settings, see docs/RUNTIMES-facts.md.
READ_ONLY_ARGS = [
    "--permission-mode",
    "dontAsk",
    "--tools",
    "Read,Grep,Glob",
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
    "Read,Grep,Glob,Edit,Write,NotebookEdit,Bash",
    "--strict-mcp-config",
]
# E-2, on every run and not replaceable by read_only_args/write_args: nothing in the worktree configures the agent.
# `--setting-sources user` skips the project and local sources: `.claude/settings*.json` (permission rules, hooks,
# env, output style), CLAUDE.md, .claude/CLAUDE.md, CLAUDE.local.md, .claude/rules, and project skills, commands,
# subagents and output styles; `--strict-mcp-config` skips `.mcp.json`. User settings still load, so the owner's own
# hooks (a guard asking before a push to main) keep running; `--safe-mode` is not used because it turns those off.
# Verified with planted files on 2.1.302, see docs/RUNTIMES-facts.md.
CONTROLLED_SOURCES_ARGS = ["--setting-sources", "user", "--strict-mcp-config"]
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


def unsafe_arg(args: Sequence[str]) -> str | None:
    """Why a configured Claude argument list would undo E-2, or None when it is safe."""
    for index, arg in enumerate(args):
        name, inline, value = arg.partition("=")
        if name in FORBIDDEN_ARGS:
            return f"{name} is not allowed: forge sets the settings sources itself (E-2)"
        if name in PATH_ARGS:
            values = [value] if inline else list(takewhile(lambda a: not a.startswith("-"), args[index + 1 :]))
            for item in values:
                if not (item.lstrip().startswith("{") or Path(item).is_absolute()):
                    return f"{name} {item!r} is a relative path, which would resolve inside the ticket checkout (E-2)"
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

    def default_capability_args(self, capability: str) -> list[str]:
        return list(READ_ONLY_ARGS if capability == READ_ONLY else WRITE_ARGS)

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        argv = [exe, "-p", "--output-format", "json", "--no-session-persistence", *self.capability_args(capability)]
        argv += [arg for arg in CONTROLLED_SOURCES_ARGS if arg != "--strict-mcp-config" or arg not in argv]
        problem = unsafe_arg([*self.capability_args(capability), *map(str, self.overrides.get("extra_args", []))])
        if problem:  # config load rejects these; a Config built another way must not get past them either
            raise RuntimeConfigError(f"runtime {self.name!r}: {problem}")
        if model:
            argv += ["--model", model]
        if capability == WRITE and self.overrides.get("exclusive_skills"):
            # P2, opt-in: only the skills forge put in the prompt apply (verified: no Skill-tool skills remain)
            argv.append("--disable-slash-commands")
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

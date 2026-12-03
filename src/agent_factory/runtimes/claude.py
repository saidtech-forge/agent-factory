# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Claude Code adapter: `claude -p` with the prompt on stdin and a single JSON result object on stdout."""

from __future__ import annotations

import json

from agent_factory.runtimes.base import READ_ONLY, WRITE, Adapter, Invocation, ProcessOutcome, int_or_none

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
# `--setting-sources user` skips the project and local settings files (`.claude/settings*.json`: permission rules,
# hooks, env); `--safe-mode` skips CLAUDE.md and rules files, skills, subagents, commands, hooks and MCP servers.
# Verified with planted files on 2.1.302, see docs/RUNTIMES-facts.md.
CONTROLLED_SOURCES_ARGS = ["--safe-mode", "--setting-sources", "user", "--strict-mcp-config"]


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

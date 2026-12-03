# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Claude Code adapter: `claude -p` with the prompt on stdin and a single JSON result object on stdout."""

from __future__ import annotations

import json

from agent_factory.runtimes.base import READ_ONLY, WRITE, Adapter, Invocation, ProcessOutcome, int_or_none

# Every run gets `--tools` (the built-in tools that exist at all): the capability's set below, narrowed by the role's
# `tools` in .forge/env.toml, never widened. Removing tools is what actually holds: an allow-list alone was bypassed
# on this host by user-level settings, see docs/RUNTIMES-facts.md. `--tools` in configured args (capability args,
# extra_args) is dropped.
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


def without_tools(args: list[str]) -> list[str]:
    """`args` without any `--tools <list>` or `--tools=<list>`: the role's list is the only one passed."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--tools":
            skip = True
        elif not arg.startswith("--tools="):
            out.append(arg)
    return out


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

    def extra_args(self) -> list[str]:
        return without_tools(super().extra_args())

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        argv = [exe, "-p", "--output-format", "json", "--no-session-persistence"]
        argv += [*without_tools(self.capability_args(capability)), "--tools", ",".join(self.tools(capability))]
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

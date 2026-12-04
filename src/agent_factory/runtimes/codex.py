# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Codex CLI adapter: `codex exec -` (prompt on stdin), last message via -o, usage from --json events."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

from agent_factory.gitops import HOOKS_OFF, git_env
from agent_factory.runtimes.base import READ_ONLY, Adapter, Invocation, ProcessOutcome, int_or_none, read_text

# approval_policy=never matters: with the user's default on-request policy an escalation request from inside the
# read-only sandbox was auto-approved and the write happened (verified, see docs/RUNTIMES-facts.md).
# --ignore-user-config keeps runs hermetic: the user's MCP servers and plugin hooks run outside the sandbox (an e2e
# run had a user-level Serena server create .serena/ in the project, failing the read-only check). Auth still comes
# from CODEX_HOME, and the few user settings a run needs are carried over explicitly (CARRIED_SETTINGS).
READ_ONLY_ARGS = ["-s", "read-only", "-c", "approval_policy=never", "--ignore-user-config"]
WRITE_ARGS = ["-s", "workspace-write", "-c", "approval_policy=never", "--ignore-user-config"]

# Carried from the user's config.toml when --ignore-user-config is in effect: the default model and effort, and the
# Windows sandbox mode (without `windows.sandbox = "elevated"` the workspace-write sandbox reported a read-only
# filesystem on the e2e host and the implementer could not write).
CARRIED_SETTINGS = (("model",), ("model_reasoning_effort",), ("windows", "sandbox"))

USAGE_FIELDS = {
    "input_tokens": "input_tokens",
    "output_tokens": "output_tokens",
    "cached_input_tokens": "cache_read_tokens",
    "cache_write_input_tokens": "cache_write_tokens",
    "reasoning_output_tokens": "reasoning_tokens",
}


def user_config_path() -> Path:
    home = os.environ.get("CODEX_HOME")
    return Path(home) / "config.toml" if home else Path.home() / ".codex" / "config.toml"


def carried_settings(path: Path | None = None) -> list[str]:
    """`-c key=value` overrides for CARRIED_SETTINGS found in the user's codex config (strings only)."""
    try:
        data = tomllib.loads((path or user_config_path()).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    args: list[str] = []
    for keys in CARRIED_SETTINGS:
        value: object = data
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, str) and value:
            args += ["-c", f"{'.'.join(keys)}={json.dumps(value)}"]
    return args


def git_common_dir(cwd: Path) -> str | None:
    proc = subprocess.run(
        ["git", *HOOKS_OFF, "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
        env=git_env(["rev-parse"]),
    )
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def write_access_args(cwd: Path, extra_dirs: list[str]) -> list[str]:
    """What the implementer needs beyond its worktree: the repository's git dir (a linked worktree keeps its index
    and objects there, so committing was denied without it), any configured `add_dirs` (e.g. a package cache), and
    network access for installing test dependencies."""
    dirs = [d for d in [git_common_dir(cwd), *extra_dirs] if d]
    args = [arg for d in dict.fromkeys(dirs) for arg in ("--add-dir", d)]
    return [*args, "-c", "sandbox_workspace_write.network_access=true"]


def parse_events(stdout: str) -> tuple[str, dict | None, bool]:
    """Return (last agent message, summed usage, saw_failure) from the JSONL event stream."""
    last_message = ""
    totals: dict[str, int] = {}
    failed = False
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        item = event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            last_message = str(item.get("text") or "")
        elif kind == "turn.completed":
            for src, dst in USAGE_FIELDS.items():
                value = int_or_none((event.get("usage") or {}).get(src))
                if value is not None:
                    totals[dst] = totals.get(dst, 0) + value
        elif kind in {"turn.failed", "error"}:
            failed = True
    return last_message, (totals or None), failed


class CodexRuntime(Adapter):
    name = "codex"
    binary = "codex"
    env_names = {
        "CODEX_HOME": "codex: where its config and sign-in live",
        "OPENAI_API_KEY": "codex: model login by API key",
    }
    # `input_tokens` includes `cached_input_tokens` (recorded: 86,994 input of which 64,000 cached), and
    # `output_tokens` includes `reasoning_output_tokens` (OpenAI usage convention).
    input_includes_cache = True
    # The workspace-write sandbox keeps .git read-only even with --add-dir (e2e: index.lock permission denied).
    commits_by_tool_default = True

    def default_capability_args(self, capability: str) -> list[str]:
        return list(READ_ONLY_ARGS if capability == READ_ONLY else WRITE_ARGS)

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        output_path = prompt_path.with_name(prompt_path.name.replace(".prompt.md", ".last.md"))
        output_path.unlink(missing_ok=True)
        argv = [
            exe,
            "exec",
            "--json",
            "--skip-git-repo-check",
            "-C",
            str(cwd),
            "-o",
            str(output_path),
            *self.capability_args(capability),
        ]
        if "--ignore-user-config" in argv:
            argv += carried_settings()
        if capability != READ_ONLY:
            argv += write_access_args(Path(cwd), [str(d) for d in self.overrides.get("add_dirs", [])])
        if model:
            argv += ["-m", model]
        if profile:
            argv += ["-p", profile]
        argv.append("-")
        return Invocation(argv=argv, stdin_path=prompt_path, output_path=output_path)

    def parse(self, outcome: ProcessOutcome, inv: Invocation) -> tuple[int, str, dict | None]:
        last_message, usage, failed = parse_events(outcome.stdout)
        final = read_text(inv.output_path)
        if final is None or not final.strip():
            final = last_message
        exit_code = outcome.exit_code
        if failed and exit_code == 0 and not final.strip():
            exit_code = 1
        return exit_code, final, usage

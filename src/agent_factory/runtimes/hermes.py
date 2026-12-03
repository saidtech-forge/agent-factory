# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Hermes adapter.

Two verified headless forms exist:
- one-shot `hermes [-p PROFILE] --usage-file U --in DIR -z PROMPT`: prompt is an argv value, usage JSON is written;
- `hermes [-p PROFILE] chat --oneshot -Q --query-file F --in DIR`: prompt from a file, no usage report.
The adapter uses the one-shot form when the prompt can travel safely as argv (real executable, not a cmd.exe shim,
and under the Windows command-line limit), otherwise the query-file form. Hermes has no read-only switch, so
read-only roles rely on the before/after snapshot check in agent.py. With `[runtimes.hermes] native_skills = true`
skills from the `hermes` source are preloaded with `--skills` instead of being copied into the prompt.
"""

from __future__ import annotations

import json
import re

from agent_factory.runtimes.base import (
    IS_WINDOWS,
    Adapter,
    Invocation,
    ProcessOutcome,
    int_or_none,
    is_batch_shim,
    read_text,
)

# Windows caps the whole command line at 32,767 UTF-16 units; Linux caps one argument at 131,072 bytes.
WINDOWS_ARGV_LIMIT, POSIX_ARGV_LIMIT = 24_000, 120_000


def argv_fits(prompt: str) -> bool:
    """Whether the prompt fits in one argv entry, measured the way the OS counts it."""
    if IS_WINDOWS:
        return len(prompt.encode("utf-16-le")) // 2 <= WINDOWS_ARGV_LIMIT
    return len(prompt.encode("utf-8")) <= POSIX_ARGV_LIMIT


SESSION_LINE = re.compile(r"^\s*session_id:\s*\S+\s*$")


def strip_session_lines(stdout: str) -> str:
    return "\n".join(line for line in stdout.splitlines() if not SESSION_LINE.match(line))


class HermesRuntime(Adapter):
    name = "hermes"
    binary = "hermes"
    env_names = {"HERMES_HOME": "hermes: where its config, profiles and sign-in live"}
    # The usage file's `input_tokens` includes cache reads and writes (recorded: 71,594 = 8 fresh + 46,259 read +
    # 25,327 write; `total_tokens` = input + output, so reasoning is inside `output_tokens`).
    input_includes_cache = True

    def default_capability_args(self, capability: str) -> list[str]:
        return []

    def use_argv_prompt(self, exe: str, prompt: str) -> bool:
        mode = self.overrides.get("prompt_via", "auto")
        if mode in {"argv", "file"}:
            return mode == "argv"
        return not is_batch_shim(exe) and argv_fits(prompt) and "\x00" not in prompt and not prompt.startswith("-")

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        head = [exe]
        if profile:
            head += ["-p", profile]
        tail = [*self.capability_args(capability)]
        if model:
            tail += ["-m", model]
        if self.native_skills:
            # verified 2026-11-19: `--skills a,b` preloads them; an unknown name exits 1 with `unknown_skill`
            tail += ["--skills", ",".join(self.native_skills)]
        if self.use_argv_prompt(exe, prompt):
            usage_path = prompt_path.with_name(prompt_path.name.replace(".prompt.md", ".usage.json"))
            usage_path.unlink(missing_ok=True)
            argv = [*head, "--usage-file", str(usage_path), "--in", str(cwd), *tail, "-z", prompt]
            return Invocation(argv=argv, usage_path=usage_path)
        max_turns = str(self.overrides.get("max_turns", 200))
        argv = [
            *head,
            "chat",
            "--oneshot",
            "-Q",
            "--source",
            "tool",
            "--query-file",
            str(prompt_path),
            "--in",
            str(cwd),
            "--max-turns",
            max_turns,
            *tail,
        ]
        return Invocation(argv=argv)

    def parse(self, outcome: ProcessOutcome, inv: Invocation) -> tuple[int, str, dict | None]:
        final = strip_session_lines(outcome.stdout)
        usage = None
        exit_code = outcome.exit_code
        raw_text = read_text(inv.usage_path)
        if raw_text:
            try:
                raw = json.loads(raw_text)
            except json.JSONDecodeError:
                raw = {}
            known_cost = raw.get("cost_status") not in (None, "unknown")
            usage = {
                "input_tokens": int_or_none(raw.get("input_tokens")),
                "output_tokens": int_or_none(raw.get("output_tokens")),
                "cache_read_tokens": int_or_none(raw.get("cache_read_tokens")),
                "cache_write_tokens": int_or_none(raw.get("cache_write_tokens")),
                "reasoning_tokens": int_or_none(raw.get("reasoning_tokens")),
                "cost_usd": raw.get("estimated_cost_usd") if known_cost else None,
                "model": raw.get("model"),
                "provider": raw.get("provider"),
            }
            if raw.get("failed") and exit_code == 0:
                exit_code = 1
        return exit_code, final, usage

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""OpenCode adapter: `opencode run --format json` with the prompt on stdin; text and usage from the JSONL events.

Read-only uses the built-in `plan` agent (edit permission denied); write uses `build`. Both can be renamed through
config (`read_only_agent` / `write_agent`).
"""

from __future__ import annotations

import json

from agent_factory.runtimes.base import READ_ONLY, Adapter, Invocation, ProcessOutcome, int_or_none


def parse_events(stdout: str) -> tuple[str, dict | None, bool]:
    texts: dict[str, list[str]] = {}
    order: list[str] = []
    totals: dict[str, float] = {}
    failed = False
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = event.get("part") or {}
        kind = event.get("type")
        if kind == "text" and part.get("text"):
            message_id = str(part.get("messageID") or "")
            if message_id not in texts:
                texts[message_id] = []
                order.append(message_id)
            texts[message_id].append(str(part["text"]))
        elif kind == "step_finish":
            tokens = part.get("tokens") or {}
            cache = tokens.get("cache") or {}
            for key, value in (
                ("input_tokens", tokens.get("input")),
                ("output_tokens", tokens.get("output")),
                ("reasoning_tokens", tokens.get("reasoning")),
                ("cache_read_tokens", cache.get("read")),
                ("cache_write_tokens", cache.get("write")),
            ):
                if int_or_none(value) is not None:
                    totals[key] = totals.get(key, 0) + value
            if isinstance(part.get("cost"), int | float):
                totals["cost_usd"] = totals.get("cost_usd", 0) + part["cost"]
        elif kind == "error":
            failed = True
    final = "".join(texts[order[-1]]) if order else ""
    return final, (totals or None), failed


class OpenCodeRuntime(Adapter):
    name = "opencode"
    binary = "opencode"
    env_names = {
        "OPENCODE_CONFIG": "opencode: its config file",
        "OPENCODE_CONFIG_DIR": "opencode: its config directory",
    }
    # `tokens.input` excludes the cache and `tokens.output` excludes reasoning: recorded step_finish `total` 29,455 =
    # 27,553 input + 83 output + 27 reasoning + 1,792 cache read + 0 cache write.
    input_includes_cache = False
    reasoning_in_output = False

    def default_capability_args(self, capability: str) -> list[str]:
        if capability == READ_ONLY:
            return ["--agent", str(self.overrides.get("read_only_agent", "plan"))]
        return ["--agent", str(self.overrides.get("write_agent", "build"))]

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        argv = [exe, "run", "--format", "json", "--dir", str(cwd), *self.capability_args(capability)]
        if model:
            argv += ["-m", model]
        return Invocation(argv=argv, stdin_path=prompt_path)

    def parse(self, outcome: ProcessOutcome, inv: Invocation) -> tuple[int, str, dict | None]:
        final, usage, failed = parse_events(outcome.stdout)
        exit_code = outcome.exit_code
        if failed and exit_code == 0:
            exit_code = 1
        return exit_code, final, usage

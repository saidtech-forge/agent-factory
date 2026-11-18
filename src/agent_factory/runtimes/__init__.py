# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Agent CLI adapters. See runtimes/base.py for the contract and docs/RUNTIMES-facts.md for verified flags."""

from agent_factory.runtimes.base import (
    CAPABILITIES,
    READ_ONLY,
    WRITE,
    AgentResult,
    Runtime,
    RuntimeConfigError,
    get_runtime,
)
from agent_factory.runtimes.claude import ClaudeRuntime
from agent_factory.runtimes.codex import CodexRuntime
from agent_factory.runtimes.hermes import HermesRuntime
from agent_factory.runtimes.opencode import OpenCodeRuntime

BUILTINS = {
    "claude": ClaudeRuntime,
    "codex": CodexRuntime,
    "hermes": HermesRuntime,
    "opencode": OpenCodeRuntime,
}

__all__ = [
    "BUILTINS",
    "CAPABILITIES",
    "READ_ONLY",
    "WRITE",
    "AgentResult",
    "Runtime",
    "RuntimeConfigError",
    "get_runtime",
]

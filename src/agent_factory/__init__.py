# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Agent Factory: AI agents as a gated software delivery pipeline."""

__version__ = "0.2.0"

# Enhancements present in this build, by id, for callers that must check them at run time (`forge status --json`,
# `forge --version`). E-1: each agent's environment is built from empty per `.forge/env.toml`, and each role gets only
# its listed tools. E-2: settings, hooks, tool servers and instruction files never come from the ticket worktree;
# read-only roles run in a throwaway checkout.
FEATURES: tuple[str, ...] = ("E-1", "E-2")

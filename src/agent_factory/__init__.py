# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Agent Factory: AI agents as a gated software delivery pipeline."""

__version__ = "0.2.0"
# Enhancements present in this build, by id, for callers that must check them at run time (`forge status --json`).
# E-1: each agent's environment is built from empty per `.forge/env.toml`, and each role gets only its listed tools.
FEATURES: tuple[str, ...] = ("E-1",)

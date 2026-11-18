---
description: Run Agent Factory (forge) commands for this repository
argument-hint: "[status | doctor | show <ticket> | answer <ticket> \"text\" | ...]"
allowed-tools: Bash(forge:*)
---
<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->

You are a thin wrapper around the Agent Factory command-line tool `forge`. Do not do the pipeline's work yourself.

Requested arguments: `$ARGUMENTS`

1. With no arguments, run `forge status`. Otherwise run `forge $ARGUMENTS` from the repository root.
2. Show the command output, then summarise it in at most five lines: tickets waiting on a human first
   (`needs-input`, `needs-owner`), then failures, then progress.
3. `forge run` without `--once` keeps running until the queue is empty; start it in the background and tell the user
   how to follow it (`forge status`, `forge board`), never block on it.
4. Never edit files under `.forge/state/`, never merge pull requests yourself and never invent an answer for
   `forge answer`, `forge feedback` or `forge decline`: those carry the owner's words, so ask the user for the exact
   text first.
5. If `forge` is not installed, say so and point to `uv tool install git+https://github.com/saidtech-forge/agent-factory`.

<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Runtimes

Each agent CLI is driven through an adapter (`agent_factory.runtimes`). This page records, per CLI, the exact
invocation the adapter uses and the facts it relies on. Every fact must be checked against the CLI's own `--help`
output (and a real run) for the version listed, as required by SPEC §5.

> **Status: skeleton.** All sections below are **pending verification** by the runtime implementer. Nothing in a
> pending section may be relied on until it is replaced with verified facts, the verifying command and the CLI version.

## What every adapter must define

| Field | Meaning |
|-------|---------|
| Binary | Executable name, and how it is resolved on Windows (`.exe` vs npm `.cmd` shim) |
| Version verified | Output of `<binary> --version` the facts were checked against |
| Read-only argv | Arguments for reviewer/triager/planner/signer roles (no file modification allowed) |
| Write argv | Arguments for the implementer (may modify files in its worktree only) |
| Prompt input | stdin, a file path, or an argument |
| Final message | stdout, an output file, or a JSON field |
| Model selection | Flag or config key; how `model` from config is passed |
| Profile | Only where the CLI has profiles (Hermes) |
| Usage / cost | Where token usage or cost can be read, if at all |
| Non-interactive guarantees | Flags that prevent prompts (approvals, trust dialogs, login) |
| Native sandbox | What the CLI itself enforces for read-only runs; the tool's snapshot check applies regardless |
| Auth check | Command `forge doctor` can run to confirm the CLI is logged in |
| Known pitfalls | Windows quoting, exit codes, output buffering, timeouts |

**Preflight auth check (`auth_argv`).** Before every attempt forge checks that the runtime answers its version
probe. Set `[runtimes.<name>] auth_argv` to also run a cheap login check (no model call); a non-zero exit refuses the
attempt with failure class `auth` (a group member is blocked until `forge groups reset`). Commands verified locally
(exit 0 when logged in): `["codex", "login", "status"]` (codex-cli, "Logged in using ChatGPT") and
`["claude", "auth", "status"]` (Claude Code, JSON with `"loggedIn": true`). Off by default: a CLI logged in through an
API-key environment variable may report "not logged in" and still work.

## claude (Claude Code)

**Status: pending verification.**

| Field | Value |
|-------|-------|
| Binary | pending verification |
| Version verified | pending verification |
| Read-only argv | pending verification |
| Write argv | pending verification |
| Prompt input | pending verification |
| Final message | pending verification |
| Model selection | pending verification |
| Usage / cost | pending verification |
| Non-interactive guarantees | pending verification |
| Native sandbox | pending verification |
| Auth check | pending verification |
| Known pitfalls | pending verification |

## codex (Codex CLI)

**Status: pending verification.**

| Field | Value |
|-------|-------|
| Binary | pending verification |
| Version verified | pending verification |
| Read-only argv | pending verification |
| Write argv | pending verification |
| Prompt input | pending verification |
| Final message | pending verification |
| Model selection | pending verification |
| Usage / cost | pending verification |
| Non-interactive guarantees | pending verification |
| Native sandbox | pending verification |
| Auth check | pending verification |
| Known pitfalls | pending verification |

## hermes (Hermes Agent)

**Status: pending verification.**

| Field | Value |
|-------|-------|
| Binary | pending verification |
| Version verified | pending verification |
| Read-only argv | pending verification |
| Write argv | pending verification |
| Prompt input | pending verification |
| Final message | pending verification |
| Model selection | pending verification |
| Profile | pending verification (role `profile` setting maps to a Hermes profile) |
| Usage / cost | pending verification |
| Non-interactive guarantees | pending verification |
| Native sandbox | pending verification |
| Auth check | pending verification |
| Known pitfalls | pending verification |

## opencode (OpenCode)

**Status: pending verification.** Not installed on the reference development host at the time of writing; verify on
a machine with `npm install -g opencode-ai`.

| Field | Value |
|-------|-------|
| Binary | pending verification |
| Version verified | pending verification |
| Read-only argv | pending verification |
| Write argv | pending verification |
| Prompt input | pending verification |
| Final message | pending verification |
| Model selection | pending verification |
| Usage / cost | pending verification |
| Non-interactive guarantees | pending verification |
| Native sandbox | pending verification |
| Auth check | pending verification |
| Known pitfalls | pending verification |

## command (user-defined)

**Status: pending verification** of the final config schema.

A user-defined argv template. Placeholders (SPEC §5): `{prompt_file}`, `{cwd}`, `{model}`, `{output_file}`. Each
placeholder is substituted into its own argv item; the template is never joined into a shell string.

| Field | Value |
|-------|-------|
| Config table | pending verification |
| Read-only vs write argv | pending verification |
| Final message source | pending verification |
| Timeout | pending verification |

## Runtime matrix

| Runtime | Read-only enforcement | Write capability | Usage reporting | Verified |
|---------|-----------------------|------------------|-----------------|----------|
| claude | pending | pending | pending | no |
| codex | pending | pending | pending | no |
| hermes | pending | pending | pending | no |
| opencode | pending | pending | pending | no |
| command | snapshot check only | per template | none | no |

Regardless of the native sandbox, `forge` snapshots HEAD and `git status --porcelain` of the worktree and the project
checkout before and after every read-only attempt and fails the attempt if anything changed.

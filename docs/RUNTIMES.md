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

## Environment and tools per role

Agent processes do not inherit forge's environment. Each starts from empty and receives:

1. the operating system's own variables (`PATH`, `SYSTEMROOT`, `TEMP`, `HOME`/`USERPROFILE`, `APPDATA`, locale, ...)
   and git's identity and config variables (`GIT_CONFIG_GLOBAL`, `GIT_AUTHOR_NAME`, ...), see
   `agent_factory.envlist`;
2. what its adapter needs to start and sign in (`env_names`: claude `CLAUDE_CONFIG_DIR`, `ANTHROPIC_API_KEY`,
   `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_GIT_BASH_PATH`; codex `CODEX_HOME`, `OPENAI_API_KEY`; hermes
   `HERMES_HOME`; opencode `OPENCODE_CONFIG`, `OPENCODE_CONFIG_DIR`; command templates nothing);
3. the variables `.forge/env.toml` lists for its runtime and role, each with a reason;
4. `NO_COLOR=1`.

A name the parent does not have is not passed. Verify commands get 1 and the `[verify]` list, never an agent's list;
forge's own git commands in ticket worktrees get 1 only, except `fetch`, `push`, `pull`, `clone` and `ls-remote`.
`[runtimes.<name>] env` in config is not accepted.

The list is read from the base commit: `refs/remotes/origin/<base>` (else `refs/heads/<base>`) resolved once per
attempt and per verify run. Each attempt records the list's git blob id (`env_list_blob`, `absent` without a file) and
that commit (`env_list_base`). An agent that changes tags, remote-tracking refs, branches named like the base or the
shared `.git/config` has the change undone and its attempt fails (`git.tampered`).

```toml
# .forge/env.toml, read from the base branch only; no ticket may add, modify or delete it
version = 1

[runtimes.claude.defaults]           # every role on runtime `claude` (the runtime name as configured)
env = { HTTPS_PROXY = "the model API is reached through the office proxy" }

[runtimes.claude.implementer]
env = { PIP_INDEX_URL = "package index for installing test dependencies" }
tools = ["Read", "Grep", "Glob", "Edit", "Write", "Bash"]

[verify]
env = { TEST_DATABASE_URL = "local test database of the integration tests" }
```

A list may hold the runtime's own model login and local or test credentials, never a production, store or signing
credential. The check is default-deny by name: a name containing `TOKEN`, `SECRET`, `PASSWORD`, `PASS`, `KEY`,
`CREDENTIAL`, `AUTH`, `PRIVATE` or `PROD`, the word `PAT`, or starting with a signing, store, cloud or registry prefix
(`CSC_`, `APPLE_`, `AWS_`, `KEYCHAIN`, `ANDROID_KEY`, `DOCKER_`, `CI_JOB_TOKEN`, `GL_TOKEN`, `NPM_`, `GITHUB_`,
`GOOGLE_APPLICATION_`, ...) makes the list invalid. The exceptions are the runtime's own login variables (item 2,
under that runtime only) and names starting `TEST_`, `LOCAL_` or `DEV_`. An invalid list refuses every attempt and
fails verify. The check reads names, not values.

Tools: Claude Code gets `--tools=<list>` on every run, the capability's set (`Read,Grep,Glob` read-only;
`Read,Grep,Glob,Edit,Write,NotebookEdit,Bash` write) narrowed by the role's `tools` (and the runtime's `defaults`
`tools`), never widened. Tool flags in configured args fail config load. Codex, Hermes,
OpenCode and command templates have no per-tool switch; `forge doctor` says so (`tools <name>`), and read-only roles
on them rely on the CLI's sandbox and forge's snapshot check. `forge doctor` also lists, by name only, the variables of
its environment that reach no agent or verify command: check it when a build or verify command starts failing after
an upgrade, and list what it needs.

Verified on Windows with Claude Code 2.1.302: with `E1_CANARY=planted` in forge's environment, an implementer whose
list allows `Read,Bash` ran `echo "canary=${E1_CANARY:-absent}"` and printed `canary=absent`, reported that it has no
Write tool and created no file; a reviewer reported that it has no Bash tool (only Read, Grep, Glob).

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

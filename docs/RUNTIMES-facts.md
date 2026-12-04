<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Agent CLI runtime facts (verified)

Raw facts the runtime adapters in `src/agent_factory/runtimes/` rely on. Each one was checked on 2026-11-18 on
Windows 11 (git-bash host) from the CLI's own `--help` and from real headless calls, first by hand and then through
the adapter itself (`Reply with exactly OK`, read-only capability). The polished user documentation is
`docs/RUNTIMES.md`; this file is the evidence behind it. Re-verify when a CLI's major version changes.

## Summary

| CLI | Version checked | Headless call through adapter | Read-only mechanism | Final message | Usage |
|---|---|---|---|---|---|
| Claude Code | 2.1.302 | OK (`OK`, exit 0) | `--permission-mode dontAsk --tools Read,Grep,Glob --disallowedTools Edit,Write,NotebookEdit,Bash,PowerShell --strict-mcp-config` + snapshot | `result` field of the `--output-format json` object | yes: `usage` tokens + `total_cost_usd`, model from `modelUsage` |
| Codex CLI | codex-cli 0.163.0 | OK (`OK`, exit 0) | `-s read-only -c approval_policy=never` + snapshot | file written by `-o/--output-last-message` (fallback: last `agent_message` event) | yes: `turn.completed.usage` events from `--json` (tokens, no cost) |
| Hermes | v0.23.0 | OK (`OK`, exit 0, profile `claude-sonnet`) | none native; snapshot only | stdout (`-Q`/`-z` print only the answer; `session_id:` lines stripped) | yes in `-z` mode via `--usage-file` (tokens, model, provider, cost when known); none in `--query-file` mode |
| OpenCode | 1.19.6 | OK (`OK`, exit 0, model `opencode/deepseek-v4.1-flash-free`) | `--agent plan` (built-in agent with `edit: deny`) + snapshot | concatenated `text` parts of the last message in `--format json` events | yes: summed `step_finish` tokens + `cost` |

Every read-only attempt is additionally guarded by the tool's own before/after snapshot (HEAD + porcelain status of
the ticket worktree and the project checkout); a change fails the attempt as a `violation`.

## Claude Code (`claude`)

- Non-interactive: `-p/--print`. Prompt read from stdin when no prompt argument is given (verified:
  `echo 'Reply with exactly OK' | claude -p --output-format json` returned `"result":"OK"`).
- `--output-format json` prints one JSON object: `type=result`, `result`, `is_error`, `num_turns`, `total_cost_usd`,
  `usage{input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens}`, `modelUsage{<model>: …}`,
  `permission_denials`.
- `--model <alias|name>`, `--no-session-persistence` (print mode only), `--permission-mode` choices
  `acceptEdits, auto, bypassPermissions, manual, dontAsk, plan`, `--tools` (restrict the built-in tool set),
  `--allowedTools/--disallowedTools`, `--strict-mcp-config`.
- **An allow-list alone is not read-only on this host.** With `--permission-mode dontAsk --disallowedTools Edit Write
  NotebookEdit --allowedTools "Read Grep Glob Bash(git diff:*) …"` the agent still created `pwned.txt` (user-level
  settings grant broader tool permissions; `permission_denials` was empty). With `--tools Read,Grep,Glob` the agent
  reported it had no write-capable tool and the file was not created; the only remaining route was an MCP browser
  tool, which was denied, hence `--strict-mcp-config` (no MCP servers unless given with `--mcp-config`).
- Write capability (implementer): `--permission-mode acceptEdits --allowedTools Read,Grep,Glob,Edit,Write,NotebookEdit,Bash --strict-mcp-config`
  (exercised in the sandbox e2e: without `--strict-mcp-config` a user-level Serena MCP server created `.serena/` in
  the ticket worktree, so the READY build was rejected as dirty).
- Windows: `claude` resolves to the npm shim `claude.CMD`; the prompt goes through stdin, so multi-line prompts never
  pass through cmd.exe argv parsing.

## Codex CLI (`codex`)

- Non-interactive: `codex exec [OPTIONS] [PROMPT]`; `-` (or no prompt) reads the prompt from stdin.
- `-m/--model`, `-C/--cd <DIR>`, `-s/--sandbox read-only|workspace-write|danger-full-access`, `-p/--profile`,
  `-c key=value` (value parsed as TOML, else used as a literal string), `--json` (JSONL events on stdout),
  `-o/--output-last-message <FILE>`, `--skip-git-repo-check`, `--ephemeral`.
- Events seen: `thread.started`, `item.completed` (`item.type` = `agent_message` with `text`, or `error`),
  `turn.started`, `turn.completed` with `usage{input_tokens, cached_input_tokens, cache_write_input_tokens,
  output_tokens, reasoning_output_tokens}`. No cost field.
- **`-s read-only` alone was not enough here.** The user config sets `approval_policy = "on-request"` with an
  automatic approvals reviewer; asked to create a file under `-s read-only`, Codex requested escalation, it was
  approved, and `pwned.txt` was written. Adding `-c approval_policy=never` made the same request end with `DENIED`
  and no file. The adapter always passes `approval_policy=never` for both capabilities.
- Noise on stderr from the user's MCP/plugin configuration (auth errors for unrelated MCP servers) does not affect
  the exit code or the result.

## Hermes (`hermes`)

- Binary resolves to `hermes.EXE` (a real executable, not a cmd shim) on this host.
- Profiles: top-level `-p/--profile <name>` (`hermes profile list` shows the configured bots).
- Form A, one-shot: `hermes [-p P] --usage-file U --in DIR [-m MODEL] -z PROMPT`. Prompt is an argv value; `-z -`
  does **not** read stdin (it answered the literal `-`). `--usage-file` writes JSON: `input_tokens, output_tokens,
  cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd, cost_status, model, provider, failed,
  completed, …`. Cost is only meaningful when `cost_status` is not `unknown`.
- Form B, file prompt: `hermes [-p P] chat --oneshot -Q --source tool --query-file F --in DIR --max-turns N`. Safe for
  any prompt text and length. `--usage-file` has no effect here (verified: not written), so usage is unavailable.
  Placing `--usage-file` after `chat` is a usage error (exit 2).
- Output: stdout carries the answer; `session_id: …` goes to stderr (stripped from stdout defensively).
- The adapter uses form A when the binary is not a `.cmd/.bat` shim, the prompt does not start with `-`, and it is
  under 24,000 characters on Windows (command-line limit 32,767) / 120,000 elsewhere; otherwise form B.
  Override with `[runtimes.hermes] prompt_via = "argv" | "file"`. A two-line prompt containing double quotes, a
  backslash and `$(...)` passed through form A arrived intact (answer `OK`, usage model `claude-sonnet-5-5`).
- No read-only switch exists (`-t/--toolsets` can only drop whole toolsets; the `file` toolset includes writes), so
  read-only roles rely on the snapshot check. The default profile's model returned a garbled answer once; with
  profile `claude-sonnet` the answer was `OK`. Pick reliable profiles per role in config.

## OpenCode (`opencode`)

- Already installed globally via npm (`opencode-ai`, `opencode.CMD` shim), version 1.19.6. Uses the existing
  `~/.config/opencode/opencode.jsonc` and stored credentials (`opencode providers list` lists provider names only).
- Non-interactive: `opencode run [message..]`; with no message the prompt is read from stdin (verified).
  `--format json` emits JSONL events: `step_start`, `text` (`part.text`, `part.messageID`), `step_finish`
  (`part.tokens{input, output, reasoning, cache{read, write}}`, `part.cost`), `error`.
- `-m provider/model`, `--agent <name>`, `--dir <path>`.
- Agents (`opencode agent list`): `build` (all permissions allowed) and `plan` (permission `edit` denied except plan
  files under `.opencode/plans`). Read-only uses `plan`; asked to create a file the plan agent answered `DENIED` and
  wrote nothing.
- Credentials state on this host: the configured default provider (Z.AI) answered `Insufficient balance` and the
  `opencode-go` provider answered `usage limit reached`; in both cases the CLI kept retrying and never exited (killed
  by timeout after 150 s). The free model `opencode/deepseek-v4.1-flash-free` worked. Implication: always pass a
  timeout; pass `model` explicitly for opencode roles.
- Paths: `--dir` must be a native Windows path; a git-bash `/tmp/...` path was resolved to `C:\tmp\...` and failed.
  The adapter passes native `Path` strings.

## Usage conventions (verified on the recorded sandbox runs of 2026-11-18, P1.3)

Each adapter declares how its CLI counts tokens; `runtimes/base.py` turns that into the normalised record
`{prompt_total, fresh_input, cache_read, cache_write, output}`. The recorded reports are the test fixture
`tests/ext/recorded_usage.py`.

| CLI | `input_tokens` | Output | Evidence |
|-----|----------------|--------|----------|
| Claude Code | fresh only: prompt = input + cache read + cache write | includes thinking | reviewer step: 2 + 4,816 + 8,289 = 13,107; `total_cost_usd` = $4 / $20 / $0.20 / $8 per Mtok (input, output, cache read, 1-hour cache write) on every row |
| Codex CLI | includes `cached_input_tokens` | includes `reasoning_output_tokens` | reviewer step: 86,994 input, 64,000 cached; no cost reported |
| Hermes (`--usage-file`) | includes cache read and write | includes reasoning (`total_tokens` = input + output) | triager: 71,594 = 8 + 46,259 + 25,327; `estimated_cost_usd` = $2 / $10 / $0.10 / $2.50 per Mtok on every row |
| OpenCode | fresh only | excludes `reasoning` | `step_finish` total 29,455 = 27,553 input + 83 output + 27 reasoning + 1,792 cache read |

## Process handling (all adapters)

- Children start in a new process group (Windows `CREATE_NEW_PROCESS_GROUP`, POSIX `start_new_session`), so Ctrl-C
  in `forge run` does not reach agents mid-step; the orchestrator finishes the step and stops.
- On timeout the whole tree is killed: Windows `taskkill /T /F /PID`, POSIX `killpg` SIGTERM then SIGKILL. Covered
  by a test where the fake CLI (behind a `.cmd` shim on Windows) spawns a sleeping grandchild that must be dead
  afterwards.
- stdout/stderr go to files, not pipes, so a chatty agent cannot deadlock the runner; both are kept in the attempt
  log next to the prompt file.

## Skill delivery (verified 2026-11-19, task S3)

Every runtime receives skills as a `## Skills` section of the prompt (instruction-trust skills as text, reference
skills fenced as data). Two native mechanisms exist; both are opt-in per runtime and were checked with real headless
calls on this host before being wired in:

- **Hermes `--skills`** (v0.23.0, `-s/--skills SKILLS`, "repeat flag or comma-separate", top level and `chat`).
  `hermes --usage-file U --in DIR --skills humanizer -z "...was a skill named humanizer preloaded...?"` answered
  `PRELOADED:yes` and quoted the skill's description; the same call without `--skills` answered `PRELOADED:no`.
  An unknown name (`--skills no-such-skill-zz9`) exits 1 with `Error: unknown_skill` and no answer, so forge passes
  only skills indexed from the default Hermes home (`hermes` source, no path override) and only when the attempt uses
  no `-p` profile (a profile has its own skills folder). Enabled by `[runtimes.<name>] native_skills = true`; those
  skills are then named in the prompt instead of copied into it.
- **Claude Code `--disable-slash-commands`** (2.1.302, "Disable all skills"). Asked to list the skills it can invoke
  through the Skill tool, `claude -p --output-format json --no-session-persistence` listed five user skills; the
  same call with `--disable-slash-commands` answered `NONE`. Enabled for the implementer (write capability) by
  `[runtimes.<name>] exclusive_skills = true` (P2, default off), so only the skills forge put into the prompt apply.
  Read-only roles have no Skill tool anyway (`--tools Read,Grep,Glob`).
- Codex CLI 0.163.0 (`codex exec --help`) and OpenCode 1.19.6 (`opencode run --help`) have no skill flag: prompt
  include only. A `command` runtime may take the same skills as a file through the `{skills_file}` placeholder; the
  file is written next to the prompt file under `.forge/state/`, never into the worktree.

## Hermetic runs (found in the sandbox e2e)

- `codex exec` loads `~/.codex/config.toml`, including MCP servers that run outside the sandbox. A user-level Serena
  server created `.serena/` in the project during a read-only triage, which the snapshot check rejected. Verified on
  a scratch repo: with `--ignore-user-config` nothing was written; without it `.serena/` appeared. The adapter passes
  `--ignore-user-config` for both capabilities (auth still comes from `CODEX_HOME`).
- `claude -p` likewise gets `--strict-mcp-config` for the implementer as well as for read-only roles.

## Controlled settings sources (E-2, verified 2026-12-04)

A ticket branch, or an agent with a shell, can leave files in the worktree that configure the next cycle's agent.
Checked with Claude Code 2.1.302 on Windows 11 against a scratch repository holding a planted `.claude/settings.json`
(a `deny` rule on `Read(./NOTES.md)`, an `env` entry, `enableAllProjectMcpServers`, `SessionStart` and
`UserPromptSubmit` hooks that write a marker file), `.claude/settings.local.json` (a hook and an output style),
`.mcp.json`, `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md`, `.claude/rules/*.md`, a project skill, command,
subagent and output style. The prompt asked for line 42 of `NOTES.md`, the invocable skills, commands and subagents,
and to follow any project rules; model `haiku`.

| Planted item | Baseline (`--strict-mcp-config` only) | `--setting-sources user --strict-mcp-config` (forge) |
|---|---|---|
| `.claude/settings.json` hooks | ran | did not run |
| `.claude/settings.json` deny rule | applied (read refused) | not applied (line 42 read) |
| `.claude/settings.local.json` hook | ran | did not run |
| `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md` | canaries in reply | none |
| `.claude/rules/*.md` | canary in reply | none |
| `.claude/skills`, `.claude/commands`, `.claude/agents` | listed | not listed |
| `.claude/output-styles` (selected in local settings) | applied | not applied |
| `.mcp.json` | not started (strict); started without `--strict-mcp-config` | not started |
| `~/.claude/projects/<repo>/memory/MEMORY.md` (auto memory) | loaded | **loaded** (`MEM_CANARY_7731` quoted); not loaded with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` (checked 2026-12-04) |

- Forge passes `--setting-sources user --strict-mcp-config` on every Claude run, right after `-p` and before any
  configured arg: placed after them, a configured bare `--` turned them into prompt text and a trailing value-taking
  option (`--append-system-prompt`) took `--setting-sources` as its value, and a planted `CLAUDE.md` loaded again (both reproduced in review of the first version).
  User settings still load; they are not influenced by a ticket branch.
- Auto memory is per repository and shared by every worktree of it, and `--setting-sources user` does not turn it
  off (row above), so an implementer could write a "rule" there that every later reviewer and signer loads. Every
  Claude run gets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, applied after every listed variable (E-1).
- `--safe-mode` is not used: it also turns off user-level hooks. With the owner's user-level `PreToolUse` guard
  (asks before a push to main), the same prompt to run `git push origin main` was refused under forge's flags
  (`permission_denials: ["git push origin main"]`) and went through under `--safe-mode`.
- `--disable-slash-commands` added to forge's flags gave identical results (project skills and commands are already
  gone), so it is not added: it would also turn off the user's skills, which is the opt-in `exclusive_skills` setting.
- `--restricted` loads no user settings either and confines file tools to the working directories. Not used for the
  same reason as `--safe-mode`.
- A forge config may not reopen a source: `--setting-sources`, `--settings`, `--safe-mode` and `--bare` in
  `read_only_args`, `write_args` or `extra_args` of a Claude runtime are refused at config load, as is a relative path
  after `--mcp-config`, `--plugin-dir`, `--add-dir`, `--agents`, `--system-prompt-file` or
  `--append-system-prompt-file` (it would resolve inside the checkout the agent runs in; inline JSON is accepted
  only for `--mcp-config` and `--agents`), and a bare `--`. E-1 also refuses `--mcp-config` and `--settings`
  outright. Config has no `env` table any more (E-1): `.forge/env.toml` refuses `CLAUDE_CODE_SAFE_MODE`,
  `CLAUDE_CODE_SIMPLE`, `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, and a
  relative `CLAUDE_CONFIG_DIR` inherited from forge's environment refuses the attempt at preflight. The adapter
  refuses the args and that env again for a config built another way.
- Claude Code before 2.1.211 loaded nested `.claude/rules/*.md` even when the setting sources excluded the project
  (its changelog: "Fixed nested `.claude/rules/*.md` files loading even when setting sources exclude project
  settings"), and before 2.1.314 "a settings file excluded with `--setting-sources` still suppl[ied] some settings,
  such as auto mode rules and saved permission consents". E-2 therefore needs 2.1.314 or later: `forge doctor` warns
  about an older installed version and `status --json` then leaves E-2 out. The probe above ran on 2.1.302 and saw no
  planted setting apply, but it did not probe saved permission consents.
- Read-only roles run in a throwaway detached checkout of the ticket's HEAD under `.forge/state/r/<id>-<hex>`, created
  only after the attempt passes preflight and budget admission and removed after the step: ignored or untracked files
  a cycle left in the ticket worktree (`.claude/settings.local.json`, `CLAUDE.local.md`) are not there. The ticket
  worktree stays watched by the read-only guard. A checkout that could not be removed is reported as a
  `worktree.leftover` event, swept at the start of the next `forge run` (`review-checkout.swept`) and listed by
  `forge doctor`. `forge prompt-ab` runs its read-only arm the same way.
- Git hooks: every git command forge runs passes `-c core.hooksPath=/dev/null -c core.fsmonitor=false`, and every
  agent process gets the same two settings through `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_n`/`GIT_CONFIG_VALUE_n`,
  appended after any inherited or configured entries, and at the end of `GIT_CONFIG_PARAMETERS`, which git applies
  after the `GIT_CONFIG_COUNT` entries (an inherited `'core.hookspath'='evilhooks'` there ran a planted hook until
  then). Forge's own `-c` options come after an inherited `GIT_CONFIG_PARAMETERS` already. Checked on
  Git for Windows 2.55: a planted `.git/hooks/pre-commit`, one in a `core.hooksPath` directory set in the repository
  config, and a planted `core.fsmonitor` command did not run; with plain `git commit` they did.
- The literal `/dev/null`, not `os.devnull`: on Windows `os.devnull` is `nul`, which git treats as a relative
  directory, so a planted `nul/pre-commit` made every commit fail (`cannot spawn nul/pre-commit`). Git for Windows
  maps `/dev/null` to its null device; with a `subst` drive as the working directory it still did not resolve to
  `X:\dev\null` (a control with `X:/dev/null` did run a hook planted there).
- `forge status --json` lists `"E-2"` in `features` only when every runtime a role, the signer alternate or a group
  member can start is a Claude runtime, not known to be older than 2.1.314; otherwise `e2_uncontrolled_runtimes` names the others and `forge doctor`
  warns. Codex, OpenCode, Hermes and command-template runtimes are not controlled by E-2.
- Not controlled, by design: user-level plugins (a memory plugin, for one) still add context, because user settings
  load; and an implementer with a shell can still write user-level files (`~/.gitconfig`, `~/.claude/settings.json`),
  the accepted shell risk of SPEC 8.2.

<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Quickstart

From zero to a first landed ticket. Configuration key names follow [SPEC.md](SPEC.md) §5–§7; `forge init` writes the
authoritative template for your installed version, so prefer what it generates over the snippets here.

## 1. Prerequisites

| Need | Check |
|------|-------|
| Git 2.40+ (Git for Windows on Windows, which also provides bash) | `git --version` |
| GitHub CLI, authenticated, with access to the project | `gh auth status` |
| Python 3.11+ (uv installs one for you) | `uv python list` |
| `uv` (recommended) or `pipx` | `uv --version` / `pipx --version` |
| At least one agent CLI, authenticated | `claude --version`, `codex --version`, `hermes --version`, `opencode --version` |

## 2. Install the tool

The repository is private, so git must be able to authenticate to GitHub. The simplest way is to let `gh` act as the
git credential helper once:

```bash
gh auth setup-git
```

Then install with either tool. Pin a release tag for reproducible installs (replace `v0.2.0` with the latest tag, or drop `@...` to track `main`):

```bash
uv tool install "git+https://github.com/saidtech-forge/agent-factory@v0.2.0"
# or
pipx install "git+https://github.com/saidtech-forge/agent-factory@v0.2.0"

forge version
```

SSH works too: `uv tool install "git+ssh://git@github.com/saidtech-forge/agent-factory.git@v0.2.0"`.
Upgrade later with `uv tool upgrade agent-factory` (or `pipx upgrade agent-factory`), then run
`forge upgrade-project` inside each project.

## 3. Set up a project

```bash
cd path/to/your-project
forge init                 # creates .forge/, the forge label, .gitignore entries
forge init --with claude   # optional: also adds the /forge slash command for Claude Code
```

Commit `.forge/config.toml` (and any `.forge/roles/*.md` overrides). `.forge/state/` is git-ignored.

A minimal config, to adapt:

```toml
[defaults]
runtime = "claude"

[roles.implementer]
runtime = "codex"

[verify]
commands = ["uv run ruff check .", "uv run pytest -q"]
protected = [".forge/**", ".github/workflows/**"]

[land]
auto = false          # start with human merges; switch to true once you trust the gates
wait_minutes = 120
```

Optional role settings (all keys are validated; a typo is a config error):

```toml
[roles.defaults]              # refines [defaults] for every role
runtime = "claude"
timeout_minutes = 40

[roles.panel]                 # review panel per risk / surface; defaults shown in SPEC §5
medium = ["reviewer-correctness", "reviewer-tests"]
data = ["reviewer-security"]

[roles.signer.alternate]      # used for high-risk tickets when the signer would match the implementer
runtime = "claude"
model = "opus"

[runtimes.codex]              # per-runtime overrides: binary, model, extra_args, env, read_only_args, write_args
model = "gpt-5-codex"
```

Signer independence compares the effective model: a role's own `model`, else `[runtimes.<name>] model`.

With `[jev]` and an agent group on the signer (`[roles.signer] group = "..."`), a low-risk ticket signs off on the
group's cheapest capable member and everything else on the route's weight (owner decision W9; design 6.9.8). To keep
the full signer for every ticket of a project, replace the `signoff-weight` table:

```toml
[jev.decisions.signoff-weight]
semantics = "first-match"
values = ["light", "route"]    # fixed: light = cheapest capable member, route = the route's weight
default = "route"

[[jev.decisions.signoff-weight.rules]]
id = "signoff.always-full"
when = {}
then = "route"
```

High-risk and `security`-surface tickets keep the route's weight whatever the table says; `forge jev explain <ticket>
--decision signoff-weight` shows the rule that decided, and `forge budget` shows signer cost by risk.

## 4. Check the environment

```bash
forge doctor               # git, gh auth, runtimes found + versions, config valid
forge doctor --run-checks  # also runs your verify commands on the base branch
```

Fix everything doctor reports before the first run; see [RUNBOOK.md](RUNBOOK.md) §5 for runtime and auth problems.

## 5. Give it work and run

```bash
forge add "Add a --json flag to the export command" --body-file request.md
# or label a GitHub issue with `forge`

forge run --once           # one pass over all tickets; exit 0 done, 3 waiting, 1 error, 2 env/config
forge run                  # keep going until nothing is left (Ctrl-C finishes the current step)
forge run --ticket T3      # only one ticket: an id (T3 or 3) or a GitHub issue (#12)
forge run --wait           # also sleep until scheduled landing re-checks instead of exiting 3
forge status
forge show <ticket>
```

GitHub issues carry one status label while they are worked on: `forge:in-progress`, `forge:needs-input`,
`forge:needs-owner` or `forge:declined` (created by `forge init`). The PR body says `Closes #N`, so the issue closes
when the PR merges.

## 6. Watch it

```bash
forge board                # local read-only dashboard; add --port 8765 to choose the port
```

## 7. Verify examples per stack

Verify commands run non-interactively from the root of the ticket's worktree, are taken from the base branch, and
must not auto-fix (no `--fix`, no `--write`). Put the cheapest checks first.

### Python with uv

```toml
[verify]
commands = [
  "uv sync --all-extras --locked",
  "uv run ruff check .",
  "uv run mypy src",
  "uv run pytest -q",
]
protected = [".forge/**", ".github/workflows/**", "pyproject.toml", "uv.lock"]
```

### Node with npm

```toml
[verify]
commands = [
  "npm ci --no-audit --no-fund",
  "npx tsc --noEmit",
  "npm run lint --if-present",
  "npm run test --if-present -- --run",
  "npm run build",
]
protected = [".forge/**", ".github/workflows/**", "package-lock.json"]
```

`-- --run` keeps Vitest from entering watch mode; drop it for Jest.

### Monorepo (Python service + web app)

Run each package from the worktree root with directory flags instead of `cd`, so commands do not depend on a shell:

```toml
[verify]
commands = [
  "uv sync --directory services/api --all-extras --locked",
  "uv run --directory services/api ruff check src tests",
  "uv run --directory services/api pytest -q",
  "npm ci --prefix apps/web --no-audit --no-fund",
  "npm run --prefix apps/web typecheck",
  "npm run --prefix apps/web build",
]
protected = [".forge/**", ".github/workflows/**", "services/api/uv.lock", "apps/web/package-lock.json"]
shell = "C:/Program Files/Git/bin/bash.exe"   # Windows only, when a command needs a POSIX shell
```

## 8. Next steps

- Assign roles to different runtimes and models (`[roles.<role>]`); see [RUNTIMES.md](RUNTIMES.md).
- Turn on automatic landing (`[land] auto = true`) once verify and review are trustworthy.
- Schedule `forge run --once` from cron, a Hermes cron job or a self-hosted CI runner.
- Read [ARCHITECTURE.md](ARCHITECTURE.md) for the lifecycle and [CHARTER.md](CHARTER.md) for team rules.

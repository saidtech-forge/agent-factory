<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Changelog

All notable changes to Agent Factory (`forge`). Versions follow [Semantic Versioning](https://semver.org/); entries
list the merged pull requests of each release.

## [Unreleased]

### Agent environments built from empty, tools per role (E-1)

- Every agent process starts from an empty environment. It receives only the operating system's own variables, git's
  identity and config variables, what its runtime needs to start and sign in (for Claude Code `CLAUDE_CONFIG_DIR`,
  `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_GIT_BASH_PATH`), and the variables its runtime and
  role list in `.forge/env.toml`, each with a reason. The sign-in probe of preflight uses the same environment.
- **Breaking:** `[runtimes.<name>] env` is removed; config with it fails to load and points to `.forge/env.toml`.
- Verify commands also start from empty and get only the `[verify]` list of the same file, never an agent's list.
- Every git command forge runs gets the same built-in defaults plus `GIT_NO_REPLACE_OBJECTS=1` and
  `GIT_GRAFT_FILE=/dev/null` and `-c core.commitGraph=false`, so `git replace` refs, `info/grafts` and a forged
  commit-graph cannot show forge a different base tree, env list or protected-path diff. Inherited `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, object directories and
  `GIT_CONFIG_*` entries are never passed. `fetch`, `push`, `pull`, `clone` and `ls-remote` (also after global options
  such as `-c k=v`) add only what reaching the remote needs: the ssh agent, askpass programs, Git Credential Manager
  (`GCM_*`), proxies, CA bundles and the `gh` credential helper's `GH_TOKEN`/`GITHUB_TOKEN`. Forge's fetches take no
  tags, and a ticket branch is pushed from the project, never from its worktree. Forge's `gh` calls get the same
  network environment (plus `GH_PROMPT_DISABLED`, `GH_NO_UPDATE_NOTIFIER`, `GH_REPO`, `GH_PAGER`, `NO_COLOR`).
- `.forge/env.toml` and `.forge/config.toml` are read from the base commit through one `git cat-file --batch`: the
  commit, the root tree, every subtree on the path and the blob are each hashed again (SHA-1 or SHA-256) and forge
  walks the path from its own parse of those trees. Verify's post-sync check lists both trees the same way, and both
  protected checks compare `.forge/env.toml` at the merge base and the head through verified trees. An object
  rewritten in place (same id, other content) refuses the attempt or fails verify.
- After the sync before landing, verify also compares trees without history: `.forge/env.toml` at the ticket's HEAD
  must be the base's own blob (absent on both counts), and configured protected paths that exist on the base must be
  unchanged.
- `.forge/env.toml` is read from the base commit only, so a ticket branch that edits it changes nothing for that
  ticket. Adding, modifying or deleting it fails verify, whatever `[verify] protected` says (additions included).
- The base is always a fully qualified ref (`refs/remotes/origin/<base>`, else `refs/heads/<base>`), resolved to a
  commit once per verify run; the list, the base config and the protected-path diff are read from that commit. An
  attempt reads the list from the base commit the shared git state check recorded and accepted, never from the ref
  as it is now. A branch or tag named `origin/<base>` cannot shadow it. `forge run` fetches the base once per run.
- Shared git state is recorded once at `forge run` start, before any agent, and checked (never restored) after
  every agent attempt, after every verify run, and before and after every network git command: the effective values
  of the repository, global and system config (includes followed) and the files they come from, per-worktree config,
  `info/attributes`, `info/exclude`, `info/grafts`, `objects/info/alternates`, `shallow`, hooks, each linked
  worktree's `gitdir`, `commondir` and `.git` link, the global ignore and attributes files (and
  `core.excludesFile`/`core.attributesFile`), `refs/replace/*`, the remote-tracking base ref, and refs named like
  the base (the local base branch only when there is no remote-tracking base). A change fails closed: a
  `git.tampered` event names what changed (names only), the run starts no new attempt, no push or fetch runs, and
  `.forge/state/git-tampered.json` makes `forge doctor` fail (`git state`, with the names) so `forge run` does not
  start again until the owner has looked and removed it. The attempt is a `violation` only when no other agent or
  verify run was running since the last clean check and the change can run code or redirect forge (hooks, config
  such as `core.*`, `url.*`, `credential.*`, `remote.*`, files, refs other than the local base); otherwise it is
  `git-hold` and nobody is blamed. Not recorded: local config keys that run nothing (`branch.*.merge`,
  `branch.*.vscode-merge-base`, `gc.*`, `maintenance.*`); `remote.*.fetch` is recorded, since a refspec can steer a
  fetch into the base. Accepted as forge's own: the base ref `fetch_base` moved, to the commit that fetch reported,
  and the worktree admin directories forge's own `git worktree add/remove/prune` created or removed (review
  checkouts under `extensions.worktreeConfig` included); both are saved to the recorded baseline `forge doctor`
  reads. When the only change is the remote-tracking base (an owner's fetch or pull, an editor's auto-fetch), it is
  accepted if `git ls-remote origin` shows it is origin's tip, and otherwise holds the run without blame. The global
  ignore and attributes files are found the way git finds them (`$XDG_CONFIG_HOME/git`, else `$HOME/.config/git`;
  on Windows `HOME`, then `HOMEDRIVE`+`HOMEPATH`, then `USERPROFILE`).
- The name check is default-deny and matches whole words of the name: `TOKEN`, `SECRET`, `PASSWORD`, `PASS`,
  `KEY`, `CREDENTIAL`, `AUTH`, `PAT`, `PRIVATE`, `PROD`, `DSN` and similar, words that contain an unambiguous one
  (`KEYSTOREPASS`), signing, store, cloud and registry prefixes (`CSC_`, `APPLE_`, `AWS_`, `KEYCHAIN`, `ANDROID_KEY`,
  `DOCKER_`, `NPM_`, `GITHUB_`, ...), credential files and sessions (`KUBECONFIG`, `NETRC`, `BW_SESSION`,
  `CLOUDSDK_CONFIG`), vendor and key-file phrases anywhere in the name (`LIVE_STRIPE`, `RELEASE_STORE_FILE`,
  `GOOGLE_SERVICE_ACCOUNT_JSON`, `GCLOUD_KEYFILE_JSON`, `PLAY_STORE_JSON`), and URLs, URIs, DSNs or connection
  strings of a datastore or webhook (`DATABASE_URL`, `REDIS_URL`, `SLACK_WEBHOOK_URL`). Well-known harmless names (`SSH_AUTH_SOCK`, `DOCKER_HOST`, `NPM_CONFIG_REGISTRY`,
  `TOKENIZERS_PARALLELISM`, `GIT_ASKPASS`, ...) are allowed. A `TEST_`, `LOCAL_` or `DEV_` name passes unless it
  holds `PROD`, `LIVE`, `SECRET`, `PRIVATE` or a credential prefix; a runtime's own model login passes only in that
  runtime's tables. Names that change how the agent CLI, git or a shell starts are refused (`CLAUDE_CODE_SIMPLE`,
  `CLAUDE_CODE_SAFE_MODE`, `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY`,
  `LD_PRELOAD`, `DYLD_*`, `BASH_ENV`, `ENV`, `PYTHONSTARTUP`, `GIT_*` other than the identity names,
  `PS4`, `PROMPT_COMMAND`); `NODE_OPTIONS`, `PYTHONPATH`, `JAVA_TOOL_OPTIONS`, `PERL5OPT`, `RUBYOPT`, `PYTHONHOME`
  and `LD_LIBRARY_PATH` only in `[verify]`, `ANTHROPIC_BASE_URL` only in Claude's tables; camelCase names are split
  into words (`signingKey`); `NEXT_PUBLIC_*` and `EXPO_PUBLIC_*` (public by design) pass. An invalid list on the base refuses every attempt
  (`preflight.failed`, check `env-list`) and fails verify. The check reads names only. `version` must be the integer 1.
- Claude Code runs always get `--tools=<list>`: `Read,Grep,Glob` for read-only roles, `Read,Grep,Glob,Edit,Write,
  NotebookEdit,Bash` for the implementer (it had only an `--allowedTools` permission list before), narrowed by the
  role's `tools` list, never widened; a role's list also narrows the runtime's `defaults` list. `--tools`,
  `--allowedTools`, `--disallowedTools`, `--mcp-config`, `--settings`, `--dangerously-skip-permissions`,
  `--allow-dangerously-skip-permissions` and `--permission-mode bypassPermissions` in configured `read_only_args`,
  `write_args` or `extra_args` fail config load.
- The `attempt-start` event records `env_list_blob` (the git blob id of `.forge/env.toml` at the base commit, or
  `absent`) and `env_list_base` (that commit); the verify report names both.
- `forge status --json` lists `"E-1"` in `features`, and `forge --version` (or `forge version`) prints a second line
  `features: E-1,E-2` (the enhancements in the build), so a caller can check at run time that this build has them.
- `forge doctor` reports the list (`env list`, FAIL when invalid), per used runtime whether it can restrict tools
  (`tools <name>`; codex, hermes, opencode and command templates cannot), and the names of the variables in its own
  environment that reach no agent or verify command (`env not passed`, names only, never values), counted from the
  effective lists of the configured runtimes and roles. It warns about runtimes the list names that no role uses.
- **Upgrade note:** verify commands and agents no longer see `JAVA_HOME`, `ANDROID_HOME`, `VIRTUAL_ENV`,
  `NODE_OPTIONS`, proxies (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`) or CA bundles (`SSL_CERT_FILE`,
  `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`) unless `.forge/env.toml` lists them (`NODE_OPTIONS` and `PYTHONPATH`
  in `[verify]` only). Run `forge doctor`: `env not passed` names every variable that is now held back. Changing
  the repository's git config, hooks or the global git config while `forge run` runs now pauses the run.
### Settings, hooks and instructions never come from the ticket worktree (E-2)

- Every Claude Code run gets `--setting-sources user --strict-mcp-config`, after the capability args, so
  `read_only_args`/`write_args` cannot drop them: project and local settings files (permission rules, hooks, env,
  output style), `.mcp.json`, `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md`, `.claude/rules`, project skills,
  commands, subagents and output styles in the worktree no longer configure the agent. The owner's user-level hooks
  still run. The flags come right after `-p`, before any configured arg. Verified with planted files against Claude
  Code 2.1.302 (docs/RUNTIMES-facts.md).
- Every Claude run gets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`: auto memory is shared by every worktree of the
  repository and still loaded under `--setting-sources user`.
- A Claude runtime's `read_only_args`, `write_args` or `extra_args` with `--setting-sources`, `--settings`,
  `--safe-mode`, `--bare`, a bare `--`, or a relative `--mcp-config`/`--plugin-dir`/`--add-dir`/`--agents`/system-prompt
  file are refused at config load. `CLAUDE_CODE_SAFE_MODE`, `CLAUDE_CODE_SIMPLE`,
  `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY` are refused in
  `.forge/env.toml` (E-1), and a relative `CLAUDE_CONFIG_DIR` inherited from forge's environment refuses the attempt.
- No git hook or fsmonitor command runs: forge's own git commands pass `-c core.hooksPath=/dev/null
  -c core.fsmonitor=false`, and every agent process gets the same settings through `GIT_CONFIG_COUNT`, appended after
  inherited or configured entries, and at the end of `GIT_CONFIG_PARAMETERS` (which git applies after them), so a hook planted in `.git/hooks`, in a `core.hooksPath` directory on the branch
  (husky) or in a `nul/` directory does not run on forge's or the agent's commits, merges, checkouts or pushes. The
  change summary for reviewers is built with `--no-ext-diff --no-textconv`.
- Read-only roles (triager once a worktree exists, planner, reviewers, signer, council) and `forge prompt-ab` run in a
  throwaway detached checkout of the ticket's HEAD under `.forge/state/r/<id>-<hex>`, created after preflight and
  budget admission and removed after the step; ignored or untracked files a cycle left behind are not there. The
  ticket worktree stays watched by the read-only guard. A checkout that could not be removed is a `worktree.leftover`
  event, is swept at the start of the next `forge run` and is listed by `forge doctor`.
- `forge status --json` lists `"E-2"` in `features` only when every configured runtime is controlled (a Claude older
  than 2.1.314 is not: before it, a settings file excluded by `--setting-sources` still supplied some settings);
  otherwise `e2_uncontrolled_runtimes` names the others and `forge doctor` warns.

### Preflight and fast-fail before paid attempts (context economy P1.1)

- Every attempt is preflighted before budget is reserved or a runtime starts: for the implementer, a writable worktree
  and git dir, no `index.lock` (never removed while a git process is alive; the refusal names the process ids; a stale
  lock with no git process running is removed and logged as `preflight.lock-removed`) and every program a verify command
  cannot succeed without (plus `[preflight] tools`) present in the verify shell; for every role, a reachable runtime
  and, with `[runtimes.<name>] auth_argv`, a passing login check. No model call. A refusal starts no attempt and costs
  nothing; it is recorded as `preflight.failed`. A runtime refusal is the member's infra failure (`unavailable` /
  `auth`), so a group moves to its next member; other refusals end the step as `refused` (needs-owner). `[preflight]
  enabled = false` turns it off.
- `[roles.weight_timeouts]` caps read-only steps by task weight (light: 120 s by default).
- `forge budget` (and `--json`: `waste`, `run_waste`) reports the wasted-attempt share: attempts that made no
  progress over all attempts, overall and for the current run, plus the attempts preflight refused. On the sandbox
  run of 2026-11-18 it reports 9 of 41 (22.0%).
- `forge doctor` warns when a required verify program is missing (`verify tools`, the same check preflight runs; a
  warning, so `forge run` still starts and only implementer attempts are refused).

### Adaptive landing check (context economy P1.6)

- Landing re-checks back off from `[land] poll_seconds` (30 s) doubling to `poll_max_seconds` (5 min) on the same
  head, instead of a fixed 5 minutes; a new head or a new entry into `land` restarts at 30 s. The `land` event of a
  WAIT records `next_check_s`.
- `[land] watch_seconds > 0` first watches pending checks with `gh pr checks --watch` (bounded by the wait deadline,
  event `land.watch`), so a landing can proceed as soon as CI finishes.

### Lowest-floor runtime for light read-only steps (context economy P1.2)

- `forge budget --by-member [--json]`: per group member (or runtime, without a group) the finished attempts, average
  prompt tokens over all and over read-only attempts, cache-read share, USD, p50 seconds and, for members with a
  price, the largest meter-vs-reported difference, from the normalised usage records.
- `forge doctor` warns (`prompt floor`) when a light read-only role (the triager, reviewers set `light` in
  `[jev.weight]`, a W9 light signer) runs on the member with the highest measured prompt floor. It reads the database
  read-only, older schemas included. Guidance: SPEC section 14 and RUNBOOK section 11.

### Normalised usage and cache-aware pricing (context economy P1.3)

- Every built-in adapter adds `usage.normalised = {prompt_total, fresh_input, cache_read, cache_write, output}` to an
  attempt, from its CLI's own convention (verified on recorded runs: Claude and OpenCode report `input_tokens`
  without the cache, Codex and Hermes with it; OpenCode reports reasoning outside `output`). The record is kept in
  `attempts.usage` and on the `attempt-finish` event; older attempts are normalised on read, no schema change.
- A member `price` now charges cache reads and writes at their own rates: new keys `cache_read_per_mtok` and
  `cache_write_per_mtok`, defaulting to 0.1x and 1.25x `input_per_mtok`. Before, cached tokens were charged at the
  full input rate (83% of Codex prompt tokens were cache reads). With the recorded rates the meter equals the
  CLI-reported cost on every recorded Claude and Hermes attempt.
- `forge ab prompts` reads the same normalised record.

### Prompt layout and A/B harness (context economy P2.1, owner decision W8)

- `[prompts] layout = "persona-first" | "shared-prefix"` (default `persona-first`, today's order). `shared-prefix`
  puts a fixed preamble, the project rules and the shared ticket pack (facts, request, triage, plan, build, verify,
  change) first and the role line, role template, persona, skills and a restated output format last, so the reviewers
  of a cycle and the council seats of a round send byte-identical prefixes the runtimes' prompt caches can reuse.
- The data-block nonce is now HMAC-SHA256 over the ticket id and cycle with a local secret
  (`.forge/state/prompt-nonce.key`, created on first use) instead of a fresh random value per call. Every copy of the
  nonce inside fenced data is redacted and data lines that imitate `FORGE-ROLE:` are quoted, so a leaked nonce cannot
  open or close a block.
- In `shared-prefix`, council round 2 reads each round-1 ballot as a summary (verdict line and at most five points).
- `forge ab prompts --tickets N --runtime R [--source fixtures|recorded --from <project>]` replays tickets through both
  layouts and writes `prompt-ab.csv` and `prompt-ab.md` (normalised prompt / cache-read / cache-write / output tokens,
  USD, latency, verdict agreement). Attempt events record the layout used. Like a production reviewer, every replayed
  call is checked for read-only: a call after which the ticket worktree or the scratch project differs is recorded as
  `read-only-violation` (no verdict, left out of agreement and cost), the checkout is restored before the next call,
  and a second violation stops that ticket. A recorded ticket is replayed at the commit its review saw (the newest
  line of the `Commits on the branch` log of the review prompt, required to be on the ticket's branch; otherwise the
  ticket is skipped), in a clone of the source project put on its configured base branch.
- Design 7.3.3 records owner decision W8 and the guards that replace "persona before data".

### Low-risk sign-off (JEV, owner decision W9)

- W9 (owner decision 2026-11-20): cheaper signer for low-risk sign-off. A new safety decision `signoff-weight`
  (built-in table in `jev_rules.toml`, frozen in the route snapshot, replayable with `forge jev replay`) runs the
  signer of a low-risk ticket at the `light` weight, i.e. the cheapest capable member of its group. Medium and high
  risk, the `security` surface, `security`/`safety` labels and sign-offs with a council keep the route's weight; a
  high-risk or security ticket keeps it whatever a project's table says (`signoff.floor`). A light signer whose answer
  is invalid, times out or is ESCALATE is re-run once at the route weight, with the reason recorded
  (`signoff.escalated`, `signoff-light.md`). Sign-off is never skipped. Projects override the table with
  `[jev.decisions.signoff-weight]`.
- Telemetry: attempt events record the task `weight` a group member was chosen for; `forge budget [--json]` shows
  signer attempts and USD by ticket risk and weight (`signer_by_risk`).
- Behaviour change: with `[jev]` and a signer group, low-risk tickets no longer sign off on the strongest member by
  default. Add the catch-all override in [docs/QUICKSTART.md](docs/QUICKSTART.md) to keep the previous behaviour.

## [0.2.0] - 2026-11-19

Builds the whole plan in [plans/council-skills-groups-jev-plan.md](plans/council-skills-groups-jev-plan.md): all 45
tasks are done (P0 interfaces, agent groups, skill search, JEV 12/12, Council by role, Mahmoud OS connector). Every
extension is opt-in: a project config without the new tables behaves as in 0.1.0.

### Upgrade notes

- The state database moves to schema v2. A 0.1.0 database migrates in place on first open; events are kept and a
  `schema.migrated` event is logged.
- With a `[council]` table, routes that need a council now convene it at `signoff` instead of going to
  `needs-owner`. Without `[council]`, council routes still fail closed.

### Interfaces and settings (P0.1-P0.6)

- Extension interfaces and settings: validated `[groups]`, `[group_policy]`, `[skills]`, `[jev]`, `[council]`,
  `[budget]` and `[connectors.mahmoud-os]` tables, state schema v2, the `Router` / `SkillSource` / `MemberDirectory` /
  `BudgetLedger` / `Mirror` protocols and the read-only `council`, `router` and `skill-ranker` roles (#12).

### Agent groups (G1-G6)

- Agent groups with member fallback and signer diversity: member selection (priority, round-robin, cheapest, sticky),
  failure classification, member health with cooling and `forge groups reset`, fallback to the next member without
  using a validity retry, signer independence judged on the attempt that ran, `forge groups` and board and doctor
  views (#13).

### Skill search (S1-S6)

- Skill search: skill index, deterministic ranker with recorded reasons, per-runtime delivery (prompt section, opt-in
  native Hermes and Claude flags, skills file for `command` runtimes), per-attempt recording, optional model re-rank and
  `.forge/skills.lock`; `forge skills index|search|show|lock` (#14).

### JEV routing and decisions (J1-J12, 12/12)

- Cost-aware routing: ticket facts, template matching, a frozen route snapshot, upgrade at verify by diff size, ticket /
  run / day budgets with `forge budget`, optional router classifier, `forge route` and `forge reroute` (#15).
- Decision engine: rule tables (no model call when a rule decides, safety decisions never use a model), decision points
  across the lifecycle, constrained model fallback with cost caps, `forge jev replay|report|explain`, board JEV panel
  and doctor checks (#16).

### Council by role (P4.1-P4.9)

- Persona library (ten built-in personas, project overrides read from the base branch), roster rules, seat assignment
  with an independence guard, and a quorum tally with scoped vetoes (#17).
- Council runner at `signoff` (`replace-signer`, `in-addition`, `after-signer`, signer-ESCALATE appeal, split panel at
  the cycle limit), seat runs with one recorded ballot each, per-seat cost plan and trims, `forge council` CLI, board
  card and doctor checks; a crash between ballots and tally resumes the same sitting (#19).

### Mahmoud OS connector (M1-M6)

- Optional Mahmoud OS connector: lazy-loaded client with per-call token, redacted log, circuit breaker and an offline
  event outbox; JEV route adapter (stricter templates only), project skills as reference skills, council mirror and
  escalations, allowance reserve and release, `forge connector test|status|sync`, doctor and board panel. With the
  server down the factory behaves exactly like a disabled connector (#18).

### Documentation and maintenance

- Council seats by persona and topic, same provider allowed (#8).
- Remove a stray `uv.lock` (#11).

## [0.1.0] - 2026-11-18

First release: ticket state machine, git/GitHub operations, verify and landing (#3); `forge init`, `doctor`, sources,
board and integrations (#2); agent runtimes, role prompts and orchestrator (#5); CI suite and docs (#1, #6, #7, #9,
#10); feature-discovery skill and feature-analyst agent (#4).

[0.2.0]: https://github.com/saidtech-forge/agent-factory/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/saidtech-forge/agent-factory/releases/tag/v0.1.0

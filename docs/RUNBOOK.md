<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Runbook

Symptom → diagnose → fix, for the situations an operator of `forge` meets most often. Run every command from the
project root (the directory that contains `.forge/`). Commands are written for bash; on Windows use Git Bash.

General rules while operating:

- Read state through `forge status`, `forge show <ticket>` and the board. Do not edit `.forge/state/forge.db` by
  hand: every write must go through `agent_factory.state` so the audit log stays complete.
- Never rebase or force-push a `forge/<ticket>` branch. Bring a branch up to date with a normal merge.
- Never merge a forge PR with admin override. If you merge by hand (`land.auto = false`), merge the head that
  `forge show` reports.

Useful read-only queries (Python is always available because `forge` needs it; `sqlite3` may not be on Windows):

```bash
forge status                       # every ticket, phase, cycle, next check
forge status --json                # same, machine-readable
forge show <ticket>                # phase history, attempts, artifacts, PR, head SHA
python -c "import sqlite3; c=sqlite3.connect('.forge/state/forge.db'); [print(r) for r in c.execute('SELECT * FROM locks')]"
python -c "import sqlite3; c=sqlite3.connect('.forge/state/forge.db'); [print(r) for r in c.execute('SELECT * FROM attempts ORDER BY rowid DESC LIMIT 10')]"
python -c "import sqlite3; c=sqlite3.connect('.forge/state/forge.db'); [print(r) for r in c.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 20')]"
```

---

## 1. Agent appears stalled

**Symptom.** A ticket sits in the same phase for a long time; the board shows an attempt with a start time and no end.

**Diagnose.**

```bash
forge show <ticket>                                  # current attempt: role, runtime, model, started
ls -lt .forge/state/tickets/<ticket>/                # newest artifact / log
tail -n 50 <attempt log path from forge show>
ps -ef | grep -E 'claude|codex|hermes|opencode'      # Windows: tasklist | findstr /I "claude codex hermes node"
```

Typical causes: the CLI is waiting on an interactive prompt (login, trust-this-folder, permission approval), a
network/provider outage, or a genuinely long task with a timeout set too high.

**Fix.**

- Stall detection is automatic: when the attempt exceeds its role timeout, `forge` kills the whole process tree,
  records the attempt, retries once and then moves the ticket to `needs-owner`. Usually waiting is enough.
- If the CLI was blocked on a prompt, run that CLI once interactively in the same project to accept the prompt or log
  in (see §5), then `forge retry <ticket>`.
- If the role needs more time, raise `timeout_minutes` for that role in `.forge/config.toml`
  (`[roles.<role>]`), commit, and `forge retry <ticket>`.
- If the role keeps stalling on one runtime, move it to another: change `runtime`/`model` under `[roles.<role>]`.

## 2. Ticket waiting on CI (WAIT)

**Symptom.** Ticket stays in `land`; `forge status` shows a `next_check_at` in the future; exit code of
`forge run --once` is `3`.

**Diagnose.**

```bash
forge show <ticket>                      # PR number, head SHA, last land.md reason
gh pr checks <pr>                        # which checks are still pending
gh pr view <pr> --json headRefOid,statusCheckRollup,reviewDecision
gh run list --branch forge/<ticket> --limit 5
```

**Fix.**

- WAIT is normal while checks run. `forge land <ticket>` re-evaluates immediately instead of waiting for
  `next_check_at`; `forge run --wait` keeps the runner alive and re-checks at `next_check_at` without busy-looping.
- A merge that GitHub queues (merge queue) is not counted as landed until the PR reports `MERGED`.
- Checks never start: confirm the workflows trigger for `pull_request` on the base branch, and that draft PRs are not
  filtered out (`if: github.event.pull_request.draft == false` keeps checks from ever reporting on a draft).
- A required check that no longer exists keeps the PR pending forever: fix branch protection or set
  `required_checks` in config to match reality.
- External review bot pending: it is requested once per head; if the bot is down, either wait or merge manually after
  your own review (`land.auto = false` path).
- After `land.wait_minutes` the ticket escalates to `needs-owner` by itself; read `land.md` for the reason.

## 3. Verify keeps failing (implement ↔ verify loop)

**Symptom.** `cycle` increases each round; `verify-<n>.md` is red each time; eventually the ticket lands in
`needs-owner` with "cycle limit reached".

**Diagnose.**

```bash
forge show <ticket>
less .forge/state/tickets/<ticket>/verify-<cycle>.log
cd .forge/state/worktrees/<ticket> && <the failing verify command>     # reproduce exactly
git -C .forge/state/worktrees/<ticket> diff --stat origin/main...HEAD
```

Ask: does the same command fail on the base branch? (`git switch main` in a clean checkout and run it.) Did the
ticket touch a protected path? (`verify-<n>.md` names it.)

**Fix.**

- Red on the base branch too: fix main first (separate PR), then `forge retry <ticket>`. The ticket cannot fix checks
  for you because verify always uses the base branch's commands.
- Protected path modified: the change is not allowed through forge. Either drop it via `forge feedback <ticket>
  "do not modify <path>"` or make that change yourself in a normal PR.
- Flaky test: quarantine or fix it on main; do not raise `max_cycles` to hide it.
- Needs a human hint: `forge feedback <ticket> "the failure is X; do Y"` starts a new cycle with your text in
  `feedback-<n>.md`.

## 4. Merge conflicts with the base branch

**Symptom.** `land.md` or the event log reports that syncing with the base failed; the ticket returns to `implement`
or goes to `needs-owner`.

**Diagnose.**

```bash
cd .forge/state/worktrees/<ticket>
git fetch origin
git status
git merge --no-commit --no-ff origin/main; git diff --name-only --diff-filter=U; git merge --abort
```

Fetching (or pulling, or letting an editor auto-fetch) while `forge run` is running is fine: when it moves
`origin/main`, forge checks it against `git ls-remote origin` and accepts it if it is origin's tip. A remote-tracking
base that does not match origin (for example a local `git update-ref`) pauses the run (`git-hold`) without blaming an
agent; see `forge doctor`.

**Fix.**

- Let the implementer resolve it: the sync aborts cleanly on conflict and the ticket returns to `implement`; if it
  went to `needs-owner` instead, `forge feedback <ticket> "merge origin/main and resolve the conflicts in <files>"`.
- Resolve it yourself when the conflict needs judgement:

  ```bash
  cd .forge/state/worktrees/<ticket>
  git merge origin/main          # normal merge, never rebase
  # edit the conflicted files, then
  git add <files> && git commit  # keep the default merge message
  cd - && forge retry <ticket>   # forge pushes the branch and re-runs verify after sync
  ```

- Never `git push --force` and never rebase a pushed `forge/*` branch: landing requires a normal-merge history.

## 5. Runtime missing or not authenticated

**Symptom.** `forge doctor` reports a runtime as unavailable, or attempts fail instantly with an auth error in the
attempt log; `forge run` exits `2` at preflight.

**Diagnose (all runtimes).**

```bash
forge doctor
which <binary> || where <binary>         # Windows: npm installs .cmd shims; `where claude` shows claude.cmd
gh auth status                            # forge itself needs gh for GitHub sources and landing
```

| Runtime | Check | Fix |
|---------|-------|-----|
| `claude` (Claude Code) | `claude --version`; `claude auth status` | `claude auth login` (interactive) or `claude setup-token` for unattended machines; an API key in the environment also works. |
| `codex` (Codex CLI) | `codex --version`; `codex login status` | `codex login`; `codex doctor` checks config and auth. |
| `hermes` | `hermes --version`; `hermes status`; `hermes profile list` (role `profile` must exist) | `hermes setup` or `hermes auth add`; create the missing profile with `hermes profile create`. |
| `opencode` | `opencode --version` | Install with `npm install -g opencode-ai`, then `opencode auth login`. |
| `command` | run the configured argv by hand with a sample prompt file | Fix the argv template in `[runtimes.<name>]`; placeholders are `{prompt_file}`, `{cwd}`, `{model}`, `{output_file}`. |

Exact flags per CLI are recorded in [RUNTIMES.md](RUNTIMES.md). After fixing, re-run `forge doctor` and then
`forge retry <ticket>` for any ticket that failed.

Unattended hosts (cron, CI runners, Hermes gateways) need credentials that do not expire mid-run: prefer long-lived
tokens over interactive browser logins, and never commit them.

## 6. Resuming after a crash or reboot

**Symptom.** The machine rebooted, the terminal closed, or `forge run` was killed.

**Diagnose.**

```bash
forge status
python -c "import sqlite3; c=sqlite3.connect('.forge/state/forge.db'); [print(r) for r in c.execute('SELECT * FROM locks')]"
git worktree list
```

**Fix.**

- Run `forge run` again. Each step is a transaction boundary, so an interrupted step is repeated rather than lost or
  duplicated; ticket creation is idempotent on `(source, source_ref)`.
- An attempt left without an end time belongs to the dead run; the next `forge run` closes it with outcome
  `interrupted` (visible in `forge show <ticket>`) and attempts the role again.
- If the run was killed but its agent process survived (only the parent was killed), stop that agent before
  restarting, or it keeps editing the worktree: kill `forge run` as a tree (`taskkill /T /F /PID <pid>` on Windows,
  `kill -- -<pgid>` elsewhere).
- If a worktree directory was deleted by hand, run `git worktree prune`; the worktree for `forge/<ticket>` is
  created again when the ticket next needs it. If the branch only existed locally and was lost,
  `forge retry <ticket>` restarts the step.
- `git worktree prune` is safe if `git worktree list` shows entries whose directories no longer exist.

## 7. Stale run lock

**Symptom.** `forge run` refuses to start because another run holds the lock, but nothing seems to be running.

**Diagnose.**

```bash
python -c "import sqlite3; c=sqlite3.connect('.forge/state/forge.db'); [print(r) for r in c.execute('SELECT * FROM locks')]"
ps -p <pid>                       # Windows: tasklist /FI "PID eq <pid>"
```

**Fix.**

- If the PID is alive and is really `forge`, another run is active (perhaps from cron or a Hermes job). Stop that one
  first (§9) or let it finish.
- If the PID is gone or belongs to an unrelated process, start `forge run` again: a lock whose heartbeat is stale is
  taken over automatically. Wait one heartbeat interval if the takeover is refused right after the crash.
- Do not delete rows from `locks` by hand. If takeover still fails with a dead PID and an old heartbeat, that is a
  bug: save the query output above and the `forge run` output and open an issue.

## 8. Windows shell issues

| Symptom | Diagnose | Fix |
|---------|----------|-----|
| A verify command works in Git Bash but fails under `forge` with "not recognized" or path errors | `forge doctor --run-checks`; check `shell` in config | Set `[verify] shell` to Git for Windows bash (e.g. `C:/Program Files/Git/bin/bash.exe`) for POSIX-style commands. |
| Agent CLI "not found" although it runs in a terminal | `where claude` shows `claude.cmd` | npm-installed CLIs are `.cmd` shims; make sure the npm global bin directory is on the `PATH` seen by the process that launches `forge` (Task Scheduler and services get a different `PATH`). |
| Every line of a file changes after an agent edits it | `git diff --stat` shows whole-file changes; `git config core.autocrlf` | Commit a `.gitattributes` with `* text=auto eol=lf`; set `core.autocrlf=false` for the worktrees. |
| Paths with spaces break a custom runtime | the attempt log shows a split argv | Use the `{prompt_file}`/`{cwd}` placeholders as separate argv items; do not build a single command string. |
| `UnicodeEncodeError` / mojibake in logs | console code page is not UTF-8 | Set `PYTHONUTF8=1` in the environment that launches `forge`. |
| `git worktree remove` fails with "Permission denied" | a process holds a file in the worktree | Close editors/terminals in that directory; exclude `.forge/state/` from real-time antivirus scanning; retry. |
| "Filename too long" during checkout | deep `node_modules` inside a worktree | `git config --global core.longpaths true`. |
| Killed attempt leaves child processes | Task Manager shows orphan `node.exe` | Report it: `forge` must kill the whole tree. Kill only the specific PIDs you identified, never by image name. |

## 9. Pausing and stopping

| Goal | How |
|------|-----|
| Stop the runner cleanly | Ctrl-C (or SIGTERM). The current step finishes, then `forge run` exits. A second Ctrl-C is not needed; wait for it. |
| Stop scheduled runs | Remove/disable the cron entry, the Hermes cron job, or the CI workflow (`gh workflow disable <workflow>`). |
| Stop new work arriving | Remove the `forge` label from issues you do not want picked up; for registry sources, stop running `forge import`. |
| Run only one ticket | `forge run --ticket <id> --once`. |
| Stop one ticket for good | `forge decline <ticket> "reason"` (§10). |
| Hand a ticket to a human | Set `land.auto = false` (project-wide) so landing ends in `needs-owner` with a ready PR, or keep the ticket in `needs-owner` and simply do not send feedback. |

## 10. Declining work

**When.** The request is out of scope, a duplicate, unsafe, or the owner decides not to do it. Triage can also decline
on its own (verdict `DECLINE`).

**How.**

```bash
forge decline <ticket> "Duplicate of #123"
forge show <ticket>          # phase = declined; check what was cleaned up
```

**After.**

- `declined` is terminal. To revisit the request, open a new issue or registry entry; do not try to move the ticket back.
- If a draft PR or branch is still open after declining, close it yourself:
  `gh pr close <pr> --comment "Declined: <reason>" --delete-branch`.
- Remove the leftover worktree if it still exists: `git worktree remove .forge/state/worktrees/<ticket>`.
- For GitHub sources, the reason should be visible on the issue; add a comment if it is not.

## 11. Light review steps cost too much

**Symptom.** `forge doctor` warns `prompt floor`, or triage and light reviews or sign-offs cost more than expected.

**Diagnose.** Every runtime adds a fixed prompt to a read-only step (system prompt, tool definitions, agent loop),
whatever the ticket. On the sandbox, one `reviewer-correctness` step took 13,107 prompt tokens on claude, 26,280 on
hermes and 86,994 on codex.

```bash
forge budget --by-member          # per member (or runtime): attempts, avg prompt, read-only floor, cache read, USD, p50 s
forge budget --by-member --json   # same, machine-readable, with the doctor's floor warnings
```

**Fix.** Light steps run on the cheapest member of their group (lowest `cost_rank`). Give the member with the lowest
`read-only` floor the lowest `cost_rank` in the groups that light roles use (by default the triager; reviewers set to
`light` in `[jev.weight]`; the signer of a low-risk ticket under JEV, W9), or set `[roles.<role>] runtime` of a
group-less light role to the lowest-floor runtime. Re-run `forge doctor`.


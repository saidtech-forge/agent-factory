# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Deterministic preflight before every paid attempt (context economy P1.1).

`agent._attempt_slot` calls `check` before it reserves budget or starts a runtime. A refusal starts nothing: no
attempt row, no price, no process. The caller records `preflight.failed` with the reason. Checks, in order:

- worktree: the checkout and its git dir accept a new file (write roles).
- index-lock: no `index.lock` in the checkout's git dir (write roles). A lock is never removed while any git
  process is alive: the refusal names their process ids. With no git process running it is stale; it is removed
  and `preflight.lock-removed` is recorded.
- tools: the programs the verify commands cannot succeed without (`required_programs`), plus `[preflight] tools`,
  resolve in the verify shell (write roles).
- runtime: the runtime answers doctor's `available()` probe and, when `[runtimes.<name>] auth_argv` is set, that
  command exits 0. No model call. Runtime refusals carry a failure class (`unavailable`, `auth`), so an agent group
  moves to its next member; the other refusals are about the project, so no member could pass them.

Passing tool and runtime probes are cached for CACHE_SECONDS: a probe per attempt would cost a process start.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import takewhile
from pathlib import Path, PureWindowsPath
from typing import Any

from agent_factory import envlist
from agent_factory.gitops import HOOKS_OFF, git_env
from agent_factory.opsutil import resolve_shell
from agent_factory.runtimes import WRITE

CACHE_SECONDS = 300.0
PROBE_TIMEOUT_S = 30
# shell words that are not programs on PATH, and keywords after which a command follows
_BUILTINS = frozenset(
    ". : [ [[ alias cd command echo eval exec exit export false printf pwd read return set shift source test true"
    " type ulimit umask unset fi done esac in for select function case".split()
)
_KEYWORDS = frozenset("if then else elif do while until ! time { }".split())
# a command containing these runs some programs only conditionally: nothing is inferred from it
_CONTROL = _KEYWORDS | {"for", "case", "select", "function"}
_OPTIONAL_SEPARATORS = frozenset({"||", "&", "(", ")", ";;"})
# builtins after which the parent's PATH no longer tells what the shell resolves
_RESOLUTION_CHANGERS = frozenset(". alias cd eval export hash popd pushd source".split())
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SEPARATOR_TOKENS = frozenset({";", "&", "&&", "|", "||", "|&", "(", ")", ";;"})
_REDIRECTS = frozenset({">", ">>", "<", "<<", "<<<", ">&", "<&", "&>", "&>>", ">|", "<>"})

_passed: dict[tuple[str, ...], float] = {}
_cache_lock = threading.Lock()


@dataclass(frozen=True)
class Refusal:
    check: str
    reason: str
    failure_class: str | None = None  # set for runtime refusals: the agent group's failure class
    data: dict[str, Any] = field(default_factory=dict)


def _cached(key: tuple[str, ...]) -> bool:
    with _cache_lock:
        at = _passed.get(key)
        return at is not None and time.monotonic() - at < CACHE_SECONDS


def _remember(key: tuple[str, ...]) -> None:
    with _cache_lock:
        _passed[key] = time.monotonic()


def clear_cache() -> None:
    with _cache_lock:
        _passed.clear()


def check(
    cfg: Any,
    store: Any,
    ticket_id: str,
    runtime: Any,
    runtime_name: str,
    capability: str,
    cwd: Path,
    policy: envlist.RolePolicy | None = None,
) -> Refusal | None:
    """The first failing check before an attempt of `runtime` in `cwd`, or None when the attempt may start. `policy`
    is the role's env list entry: the login probe runs with the same environment as the attempt (E-1)."""
    if not getattr(cfg, "preflight_enabled", True):
        return None
    if capability == WRITE:
        refusal = _checkout(cfg, store, ticket_id, Path(cwd)) or _tools(cfg)
        if refusal is not None:
            return refusal
    return _runtime(cfg, runtime, runtime_name, policy)


# ---------------------------------------------------------------------------------------------------------------
# worktree and index.lock


def _git_dir(cwd: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", *HOOKS_OFF, "-C", str(cwd), "rev-parse", "--absolute-git-dir"],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            check=False,
            env={**git_env(["rev-parse"]), "GIT_OPTIONAL_LOCKS": "0"},  # E-1: no forge env for git
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None


def _unwritable(path: Path) -> str | None:
    # not tempfile.mkstemp: on Windows it retries an ACL denial 10,000 times before it gives up
    probe = path / f".forge-preflight-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        os.close(os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        probe.unlink()
    except OSError as exc:
        return f"{path} is not writable ({exc.strerror or exc})"
    return None


def _checkout(cfg: Any, store: Any, ticket_id: str, cwd: Path) -> Refusal | None:
    problem = _unwritable(cwd)
    if problem:
        return Refusal("worktree", problem, data={"path": str(cwd)})
    git_dir = _git_dir(cwd)
    if git_dir is None:
        return Refusal("worktree", f"{cwd} is not a git checkout")
    problem = _unwritable(git_dir)
    if problem:
        return Refusal("worktree", problem, data={"path": str(git_dir)})
    return _index_lock(cfg, store, ticket_id, git_dir / "index.lock")


def git_processes() -> list[int] | None:
    """Process ids of the running git processes, or None when the process list cannot be read."""
    try:
        if os.name == "nt":
            argv = ["tasklist", "/FI", "IMAGENAME eq git.exe", "/FO", "CSV", "/NH"]
            out = subprocess.run(argv, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, check=True).stdout
            rows = [line.split('","') for line in out.splitlines() if line.lower().startswith('"git.exe"')]
            return [int(row[1]) for row in rows if len(row) > 1 and row[1].isdigit()]
        argv = ["ps", "-A", "-o", "pid=", "-o", "comm="]
        out = subprocess.run(argv, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, check=True).stdout
        pairs = [line.split(None, 1) for line in out.splitlines() if line.strip()]
        return [int(pid) for pid, *name in pairs if name and Path(name[0].strip()).name == "git"]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _index_lock(cfg: Any, store: Any, ticket_id: str, lock: Path) -> Refusal | None:
    deadline = time.monotonic() + getattr(cfg, "preflight_lock_wait_seconds", 5)
    while True:
        if not lock.exists():
            return None
        holders = git_processes()
        if holders == []:
            try:
                age = time.time() - lock.stat().st_mtime
                lock.unlink()
            except FileNotFoundError:
                return None
            except OSError as exc:
                return Refusal("index-lock", f"stale {lock} cannot be removed ({exc.strerror or exc})")
            store.event(ticket_id, "preflight.lock-removed", {"path": str(lock), "age_s": round(age)})
            return None
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    holder = f"live git process(es) {', '.join(map(str, holders))}" if holders else "an unknown process"
    data = {"path": str(lock), "holders": holders}
    return Refusal("index-lock", f"{lock} is held by {holder}; not removed", data=data)


# ---------------------------------------------------------------------------------------------------------------
# verify tools


def _absolute(name: str) -> bool:
    return os.path.isabs(name) or PureWindowsPath(name).is_absolute()


def _unquote(token: str) -> str:
    if "'" not in token and '"' not in token:
        return token
    try:
        parts = shlex.split(token)
    except ValueError:
        return ""
    return parts[0] if parts else ""


def _shell_tokens(command: str) -> list[str] | None:
    """The command's words and operators, with every unquoted newline as `;`, or None when it cannot be split
    safely (unbalanced quotes, a here-document, a quote inside a comment, an operator that starts a line).
    A backslash-newline joins lines; a newline after `&&`, `||` or `|` continues the command; an unquoted word
    that starts with `#` starts a comment that ends at the newline."""
    lexer = shlex.shlex(re.sub(r"\\\r?\n", " ", command), posix=False, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        raw = list(lexer)
    except ValueError:
        return None
    tokens: list[str] = []
    comment = False
    for token in raw:
        if comment:
            if "'" in token or '"' in token:
                return None
            if "\n" not in token:
                continue
            comment = False
            token = token[token.index("\n") :]
        if token.startswith("#"):
            comment = True
            continue
        if "\n" not in token or token[0] not in "();<>|&\n":
            tokens.append(token)
            continue
        operator = token.replace("\n", "")
        if not operator:
            tokens.append(";")
        elif token.startswith("\n"):
            return None
        else:
            tokens.append(operator)
    return None if "<<" in tokens else tokens


def _simple_commands(tokens: Sequence[str]) -> list[tuple[list[str], str]]:
    """(words, separator after it) of every simple command; redirections and their targets dropped."""
    out: list[tuple[list[str], str]] = []
    words: list[str] = []
    target = False
    for token in tokens:
        if target:
            target = False
        elif token in _SEPARATOR_TOKENS:
            out.append((words, token))
            words = []
        elif token in _REDIRECTS:
            target = True
            if words and words[-1].isdigit():  # the file-descriptor prefix of `2>`, `1>&2`, ...
                words.pop()
        else:
            words.append(token)
    out.append((words, ""))
    return out


def required_programs(command: str) -> list[str]:
    """Programs a verify command cannot succeed without starting, so preflight never refuses on a guess:
    - the command is tokenised like a shell (quotes kept whole: `python -c 'a; b'` is one command; an unquoted
      newline separates commands like `;`, see `_shell_tokens`);
    - only the last `;`-separated part decides its exit status, and only the last command of a pipeline;
      the commands of an `&&` chain must all succeed;
    - a command with optional or conditional parts (`||`, `&`, subshells, `if`/`for`/`while`/`case`, ...),
      a here-document or unbalanced quotes yields nothing;
    - after a `PATH=` assignment or a builtin that changes resolution (`export`, `cd`, `source`, ...) nothing
      more is inferred: the parent's PATH no longer says what the shell finds;
    - builtins, words with expansions and paths relative to the checkout are skipped."""
    tokens = _shell_tokens(command)
    if tokens is None:
        return []
    commands = _simple_commands(tokens)

    def program(words: list[str]) -> tuple[list[str], str]:
        """(leading `VAR=value` words, the program) of a simple command."""
        lead = list(takewhile(lambda w: bool(_ASSIGNMENT.match(w)), words))
        rest = words[len(lead) :]
        return lead, (_unquote(rest[0]) if rest else "")

    if any(sep in _OPTIONAL_SEPARATORS for _, sep in commands) or any(
        program(words)[1] in _CONTROL for words, _ in commands
    ):
        return []
    # the part after the last `;` that still runs a command decides the exit status
    last_part = max(
        (i for i, (_, sep) in enumerate(commands) if sep == ";" and any(w for w, _ in commands[i + 1 :])),
        default=-1,
    )
    names: list[str] = []
    for i, (words, sep) in enumerate(commands):
        assignments, name = program(words)
        if any(a.startswith("PATH=") for a in assignments) or name in _RESOLUTION_CHANGERS:
            break
        if i <= last_part or sep in ("|", "|&") or not name:
            continue
        if name in _BUILTINS or any(c in name for c in "$`*?"):
            continue
        if ("/" in name or "\\" in name) and not _absolute(name):
            continue
        names.append(name)
    return list(dict.fromkeys(names))


def verify_tools(commands: Sequence[str], extra: Sequence[str] = (), shell: str | None = None) -> list[str]:
    """The programs the verify commands require (`required_programs`), then `extra` (`[preflight] tools`).
    `required_programs` reads POSIX shell grammar: when cmd.exe runs the verify commands (`verify.shell_command`
    returns a cmd line), only `extra` is required."""
    from agent_factory.verify import shell_command

    inferred = [] if isinstance(shell_command(shell, ""), str) else [n for c in commands for n in required_programs(c)]
    return list(dict.fromkeys([*inferred, *extra]))


def missing_tools(shell: str | None, names: Sequence[str]) -> list[str]:
    """`names` that the verify shell cannot start: `command -v` in that shell (it may extend PATH, e.g. Git
    Bash), else PATH lookup. Absolute paths must exist."""
    missing = [n for n in names if _absolute(n) and not Path(n).exists()]
    programs = [n for n in names if not _absolute(n)]
    if not programs:
        return missing
    found = resolve_shell(shell) if shell != "cmd" else None
    if found:
        script = "; ".join(f"command -v {shlex.quote(n)} >/dev/null 2>&1 || echo {shlex.quote(n)}" for n in programs)
        try:
            proc = subprocess.run([found, "-c", script], capture_output=True, timeout=60, check=False)
            if proc.returncode == 0:
                return missing + [line.strip() for line in proc.stdout.decode(errors="replace").splitlines() if line]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return missing + [n for n in programs if shutil.which(n) is None]


def _tools(cfg: Any) -> Refusal | None:
    shell = getattr(cfg, "shell", None)
    names = verify_tools(list(getattr(cfg, "verify_commands", None) or []), getattr(cfg, "preflight_tools", []), shell)
    if not names:
        return None
    key = ("tools", str(shell), *names)
    if _cached(key):
        return None
    missing = missing_tools(shell, names)
    if missing:
        return Refusal("tools", f"required tool(s) not found: {', '.join(missing)}", data={"missing": missing})
    _remember(key)
    return None


# ---------------------------------------------------------------------------------------------------------------
# runtime


def _runtime(cfg: Any, runtime: Any, name: str, policy: envlist.RolePolicy | None = None) -> Refusal | None:
    overrides = (getattr(cfg, "runtimes", None) or {}).get(name) or {}
    env = envlist.agent_env(getattr(runtime, "env_names", {}), policy)
    problem = getattr(runtime, "env_problem", lambda _env: None)(env)
    if problem:  # e.g. a relative CLAUDE_CONFIG_DIR inherited from forge's own environment
        return Refusal("runtime", f"runtime {name}: {problem}")
    key = ("runtime", name, json.dumps(overrides, sort_keys=True, default=str), *sorted(env))
    if _cached(key):
        return None
    try:
        ok, detail = runtime.available()
    except Exception as exc:  # an adapter misconfiguration refuses the attempt, it must not crash the run
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    if not ok:
        return Refusal("runtime", f"runtime {name} is not reachable: {detail}", "unavailable")
    auth = [str(a) for a in overrides.get("auth_argv") or []]
    if auth:
        exe = shutil.which(auth[0]) or auth[0]
        # exactly the environment the attempt itself gets (defaults, the runtime's own, the role's list), so the
        # probe checks the same login
        try:
            proc = subprocess.run(
                [exe, *auth[1:]],
                capture_output=True,
                timeout=PROBE_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return Refusal("runtime", f"runtime {name}: auth check could not run ({exc})", "unavailable")
        if proc.returncode != 0:
            text = (proc.stderr or proc.stdout).decode(errors="replace").strip().splitlines()
            reason = f"runtime {name} is not authenticated: {text[0] if text else f'exit {proc.returncode}'}"
            return Refusal("auth", reason, "auth")
    _remember(key)
    return None


# ---------------------------------------------------------------------------------------------------------------
# metric: wasted-attempt share (`forge budget`)


def _wasted(attempt: dict[str, Any], events: list[dict[str, Any]]) -> bool:
    """An attempt made no progress when it did not end `ok`, or when it was an implementer attempt whose step
    then sent the ticket to needs-owner (BLOCKED, or READY with work the tool could not take)."""
    if attempt.get("outcome") != "ok":
        return True
    if attempt.get("role") != "implementer":
        return False
    ended = next(
        (i for i, e in enumerate(events) if e["kind"] == "attempt.ok" and e["data"].get("attempt_id") == attempt["id"]),
        None,
    )
    if ended is None:
        return False
    move = next((e for e in events[ended + 1 :] if e["kind"] == "move"), None)
    return bool(move and move["data"].get("from") == "implement" and move["data"].get("to") == "needs-owner")


def waste(store: Any, ticket_ids: Sequence[str], run: tuple[int, int] | None = None) -> dict[str, Any]:
    """Wasted-attempt share over the tickets' finished attempts, and the attempts preflight refused instead (no
    row, no cost). `run` = (last attempt id, `lock-acquired` event id) before the current run limits both to it."""
    total = wasted = refused = 0
    for ticket_id in ticket_ids:
        events = store.events(ticket_id)
        rows = [a for a in store.attempts(ticket_id) if a.get("ended_at") and (run is None or a["id"] > run[0])]
        total += len(rows)
        wasted += sum(_wasted(a, events) for a in rows)
        refused += sum(e["kind"] == "preflight.failed" and (run is None or e["id"] > run[1]) for e in events)
    return {
        "attempts": total,
        "wasted": wasted,
        "share": round(wasted / total, 4) if total else 0.0,
        "refused_by_preflight": refused,
    }


def run_waste(store: Any) -> dict[str, Any] | None:
    """`waste` of the current `forge run` (None outside a run, or when its lock did not record a boundary)."""
    from agent_factory.ext import budget

    boundary = budget.run_boundary(store)
    if boundary is None:
        return None
    acquired = store.events(None, "lock-acquired")[-1]["id"]
    return waste(store, [t.id for t in store.list()], (boundary, acquired))

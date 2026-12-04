# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Runtime adapter contract plus the shared process runner.

Every adapter turns (prompt, cwd, capability, model, profile) into one headless CLI invocation, runs it with a hard
timeout that kills the whole process tree, and returns the agent's final message plus usage when the CLI reports it.
The process starts from an empty environment: only the built-in defaults, the adapter's own `env_names` and the
role's list in `.forge/env.toml` (see agent_factory.envlist) reach it.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_factory import envlist
from agent_factory.gitops import hooks_off_env

READ_ONLY = "read-only"
WRITE = "write"
CAPABILITIES = (READ_ONLY, WRITE)

IS_WINDOWS = os.name == "nt"


class RuntimeConfigError(ValueError):
    """A runtime name or adapter override in config is unusable."""


@dataclass
class AgentResult:
    exit_code: int
    final_text: str
    timed_out: bool
    usage: dict | None
    log_path: Path


class Runtime(Protocol):
    name: str

    def available(self) -> tuple[bool, str]: ...

    def run(
        self,
        prompt: str,
        cwd: Path,
        capability: str,
        model: str | None,
        profile: str | None,
        timeout_s: int,
        log_path: Path,
        *,
        native_skills: Sequence[str] = (),
        skills_text: str | None = None,
        policy: envlist.RolePolicy | None = None,
    ) -> AgentResult: ...


@dataclass
class ProcessOutcome:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float


@dataclass
class Invocation:
    """What an adapter wants executed: argv, optional stdin file, optional file the CLI writes its answer to."""

    argv: list[str]
    stdin_path: Path | None = None
    output_path: Path | None = None
    usage_path: Path | None = None
    env: dict[str, str] = field(default_factory=dict)


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a process and every descendant. The child was started in its own group/session for this purpose."""
    if IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        for sig, grace in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 0.0)):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.1)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def pid_file(log_path: Path) -> Path:
    """Marker naming the live agent process of an attempt; it outlives the attempt only if the runner died."""
    return log_path.with_name(log_path.name + ".pid")


def write_pid_marker(marker: Path, pid: int) -> None:
    marker.write_text(json.dumps({"pid": pid, "started": time.time()}), encoding="utf-8")


def stop_leftover_group(pid: int, grace: float = 3.0) -> None:
    """POSIX: once a group leader has exited, stop whatever it left running in its process group, so nothing keeps
    writing to the worktree after the step is judged. (Windows has no group to signal after the leader exits.)"""
    if IS_WINDOWS:
        return
    for sig, wait_s in ((signal.SIGTERM, grace), (signal.SIGKILL, 0.0)):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.1)


def _windows_process_created(pid: int) -> float | None:
    """Creation time (unix seconds) of a live Windows process, None when it has exited or cannot be opened."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return ticks / 1e7 - 11644473600
    finally:
        kernel32.CloseHandle(handle)


def _posix_process_created(pid: int) -> float | None:
    """Start time (unix seconds) of a live POSIX process: /proc on Linux, `ps -o lstart=` elsewhere (macOS)."""
    try:
        stat_fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        btime = [line for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime ")]
        return float(btime[0].split()[1]) + int(stat_fields[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        pass
    env = {**os.environ, "LC_ALL": "C"}
    try:
        proc = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10, env=env
        )
        if proc.returncode != 0:
            return None
        return time.mktime(time.strptime(" ".join(proc.stdout.split()), "%a %b %d %H:%M:%S %Y"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _is_recorded_agent(pid: int, started: float) -> bool:
    """True when `pid` is still the agent we started, not a later process that reused the number: the process
    start time must match the one recorded at launch (and on POSIX it must still lead its own session)."""
    if IS_WINDOWS:
        created = _windows_process_created(pid)
    else:
        try:
            if os.getsid(pid) != pid:  # agents are started as session leaders (start_new_session)
                return False
        except (ProcessLookupError, PermissionError):
            return False
        created = _posix_process_created(pid)
    return created is not None and abs(created - started) < 30


def stop_orphan(marker: Path) -> int | None:
    """Kill the process tree an earlier runner left behind for this attempt. Returns the pid it stopped."""
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        pid, started = int(data["pid"]), float(data["started"])
    except (OSError, ValueError, KeyError, TypeError):
        marker.unlink(missing_ok=True)
        return None
    stopped = None
    if _is_recorded_agent(pid, started):
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)
        else:
            for sig, grace in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 0.0)):
                try:
                    os.killpg(pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                deadline = time.monotonic() + grace
                while time.monotonic() < deadline and _is_recorded_agent(pid, started):
                    time.sleep(0.1)
        stopped = pid
    marker.unlink(missing_ok=True)
    return stopped


def _remove_when_released(path: Path, attempts: int = 20, delay: float = 0.25) -> None:
    """Delete a capture file. On Windows a killed tree can hold the handle for a moment after taskkill returns."""
    for _ in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(delay)


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


def run_process(
    argv: list[str],
    cwd: Path,
    timeout_s: int,
    log_path: Path,
    stdin_path: Path | None = None,
    env: dict[str, str] | None = None,
) -> ProcessOutcome:
    """Run argv headless with exactly `env` (nothing is inherited). stdout/stderr go to files (no pipe deadlocks); the
    tree is killed on timeout."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out_file = log_path.with_name(log_path.name + ".stdout")
    err_file = log_path.with_name(log_path.name + ".stderr")
    child_env = {"NO_COLOR": "1", **(env or {})}
    kwargs: dict[str, Any] = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    started = time.monotonic()
    timed_out = False
    with (
        out_file.open("wb") as out,
        err_file.open("wb") as err,
        stdin_path.open("rb") if stdin_path else open(os.devnull, "rb") as stdin,
    ):
        proc = subprocess.Popen(argv, cwd=str(cwd), stdin=stdin, stdout=out, stderr=err, env=child_env, **kwargs)
        marker = pid_file(log_path)
        write_pid_marker(marker, proc.pid)
        try:
            exit_code = proc.wait(timeout=max(1, timeout_s))
            stop_leftover_group(proc.pid)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            exit_code = proc.returncode if proc.returncode is not None else -9
        except BaseException:
            kill_tree(proc)
            raise
        finally:
            marker.unlink(missing_ok=True)
    duration = time.monotonic() - started
    stdout = _decode(out_file.read_bytes())
    stderr = _decode(err_file.read_bytes())
    _remove_when_released(out_file)
    _remove_when_released(err_file)
    header = [
        f"argv: {argv!r}",
        f"cwd: {cwd}",
        f"exit_code: {exit_code}",
        f"timed_out: {timed_out}",
        f"duration_s: {duration:.1f}",
    ]
    log_path.write_text(
        "\n".join(header) + "\n\n--- stdout ---\n" + stdout + "\n--- stderr ---\n" + stderr, encoding="utf-8"
    )
    return ProcessOutcome(exit_code if not timed_out else (exit_code or -9), stdout, stderr, timed_out, duration)


def resolve_binary(name: str, override: str | None = None) -> str | None:
    """Locate a CLI. shutil.which honours PATHEXT, so npm `.cmd` shims are found on Windows."""
    candidate = override or name
    if os.path.sep in candidate or (os.path.altsep and os.path.altsep in candidate):
        return candidate if Path(candidate).exists() else None
    return shutil.which(candidate)


def is_batch_shim(path: str) -> bool:
    return IS_WINDOWS and Path(path).suffix.lower() in {".cmd", ".bat"}


def read_text(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    return _decode(path.read_bytes())


def int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# Normalised usage (design context-economy P1.3): the same five token counts for every CLI, kept in
# `usage["normalised"]`. prompt_total = fresh_input + cache_read + cache_write; output includes reasoning tokens.
NORMALISED_KEYS = ("prompt_total", "fresh_input", "cache_read", "cache_write", "output")


def normalised_usage(
    usage: dict | None, input_includes_cache: bool | None, reasoning_in_output: bool = True
) -> dict[str, int | None] | None:
    """The normalised record of an adapter's usage dict (`input_tokens`, `cache_read_tokens`, `cache_write_tokens`,
    `output_tokens`, `reasoning_tokens`), or None when it has no token counts.

    `input_includes_cache` is the CLI's convention: True when `input_tokens` already counts the cached tokens, False
    when it counts only the fresh ones, None when unknown (a command template): then `prompt_total` is `input_tokens`
    and `fresh_input` stays None, so pricing charges the whole prompt at the input rate (no cache split)."""
    usage = usage or {}
    tokens_in, read, write, out, reasoning = (
        _count(usage.get(key))
        for key in ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")
    )
    if tokens_in is None and read is None and write is None and out is None:
        return None
    if not reasoning_in_output and reasoning:
        out = (out or 0) + reasoning
    fresh: int | None
    if tokens_in is None or input_includes_cache is None:
        prompt, fresh = tokens_in, None
    elif input_includes_cache:
        prompt, fresh = tokens_in, max(0, tokens_in - (read or 0) - (write or 0))
    else:
        prompt, fresh = tokens_in + (read or 0) + (write or 0), tokens_in
    return {"prompt_total": prompt, "fresh_input": fresh, "cache_read": read, "cache_write": write, "output": out}


def _count(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


class Adapter:
    """Shared plumbing for built-in adapters; subclasses define argv and output parsing."""

    name = ""
    binary = ""
    # What the CLI needs to start and sign in, beyond the system defaults (name -> reason); see agent_factory.envlist.
    env_names: dict[str, str] = {}
    # True when the CLI can be limited to a role's tools; doctor reports the adapters that cannot.
    restricts_tools = False

    def __init__(self, overrides: dict | None = None):
        self.overrides = dict(overrides or {})
        # Skill delivery of the current run (design 8.5): names the CLI loads itself, and the skills text a command
        # template may receive as {skills_file}. Set by run(); adapters are created per attempt (get_runtime).
        self.native_skills: tuple[str, ...] = ()
        self.skills_text: str | None = None
        self.policy: envlist.RolePolicy | None = None

    # Token convention of the CLI's usage report (P1.3): does `input_tokens` already count the cached tokens, and is
    # reasoning part of `output_tokens`? None = unknown (command templates report whatever their parser finds).
    input_includes_cache: bool | None = None
    reasoning_in_output = True

    @classmethod
    def normalise(cls, usage: dict | None) -> dict[str, int | None] | None:
        return normalised_usage(usage, cls.input_includes_cache, cls.reasoning_in_output)

    # True when the CLI's sandbox cannot write .git, so the tool commits the implementer's changes after READY.
    # `[runtimes.<name>] commit = "agent" | "tool"` overrides the adapter default.
    commits_by_tool_default = False

    @property
    def tool_commits(self) -> bool:
        mode = self.overrides.get("commit")
        return mode == "tool" if mode else self.commits_by_tool_default

    def executable(self, capability: str = READ_ONLY) -> str | None:
        return resolve_binary(self.binary, self.overrides.get("binary"))

    def available(self) -> tuple[bool, str]:
        exe = self.executable()
        if not exe:
            return False, f"{self.overrides.get('binary') or self.binary} not found on PATH"
        try:
            proc = subprocess.run([exe, "--version"], capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"{exe}: {exc}"
        lines = [line.strip() for line in _decode(proc.stdout + proc.stderr).splitlines() if line.strip()]
        version = lines[0] if lines else ""
        return proc.returncode == 0, version or f"exit {proc.returncode}"

    def capability_args(self, capability: str) -> list[str]:
        key = "read_only_args" if capability == READ_ONLY else "write_args"
        if key in self.overrides:
            return list(self.overrides[key])
        return self.default_capability_args(capability)

    def default_capability_args(self, capability: str) -> list[str]:
        raise NotImplementedError

    def forced_env(self) -> dict[str, str]:
        """Env the adapter always sets, applied after the configured env so it cannot be overridden."""
        return {}

    def env_problem(self, env: Mapping[str, str]) -> str | None:
        """Why the agent's environment (as built, inherited values included) is unsafe for this CLI, or None."""
        return None

    def invocation(
        self,
        exe: str,
        prompt: str,
        prompt_path: Path,
        cwd: Path,
        capability: str,
        model: str | None,
        profile: str | None,
        work: Path,
    ) -> Invocation:
        raise NotImplementedError

    def parse(self, outcome: ProcessOutcome, inv: Invocation) -> tuple[int, str, dict | None]:
        raise NotImplementedError

    def run(
        self,
        prompt: str,
        cwd: Path,
        capability: str,
        model: str | None,
        profile: str | None,
        timeout_s: int,
        log_path: Path,
        *,
        native_skills: Sequence[str] = (),
        skills_text: str | None = None,
        policy: envlist.RolePolicy | None = None,
    ) -> AgentResult:
        if capability not in CAPABILITIES:
            raise ValueError(f"unknown capability {capability!r}")
        self.native_skills, self.skills_text, self.policy = tuple(native_skills), skills_text, policy
        exe = self.executable(capability)
        if not exe:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(f"{self.name}: binary not found\n", encoding="utf-8")
            return AgentResult(127, "", False, None, log_path)
        work = log_path.parent
        work.mkdir(parents=True, exist_ok=True)
        prompt_path = log_path.with_name(log_path.stem + ".prompt.md")
        prompt_path.write_text(prompt, encoding="utf-8", newline="\n")
        model = model or self.overrides.get("model")
        inv = self.invocation(exe, prompt, prompt_path, Path(cwd), capability, model, profile, work)
        inv.argv.extend(str(a) for a in self.overrides.get("extra_args", []))
        env = {**envlist.agent_env(self.env_names, policy), **inv.env}
        # E-2: the agent's own git commands run no hook either. The env is built from empty (E-1), so no inherited
        # GIT_CONFIG_* entry reaches the agent; forge's are merged last.
        env.update(hooks_off_env(env))
        env.update(self.forced_env())
        problem = self.env_problem(env)
        if problem:  # preflight refuses this first; a caller that skips preflight must not get past it either
            raise RuntimeConfigError(f"runtime {self.name!r}: {problem}")
        outcome = run_process(inv.argv, Path(cwd), timeout_s, log_path, inv.stdin_path, env)
        exit_code, final_text, usage = self.parse(outcome, inv)
        record = self.normalise(usage) if usage else None
        if record is not None:
            usage = {**usage, "normalised": record}
        return AgentResult(exit_code, final_text.strip(), outcome.timed_out, usage, log_path)


def get_runtime(cfg: Any, name: str) -> Runtime:
    """Resolve a runtime by name: built-in adapter (optionally overridden) or a user-defined command template."""
    from agent_factory.runtimes import BUILTINS
    from agent_factory.runtimes.command import CommandRuntime

    overrides = dict((getattr(cfg, "runtimes", None) or {}).get(name, {}))
    if any(k in overrides for k in ("argv", "argv_read_only", "argv_write")):
        return CommandRuntime(name, overrides)
    kind = overrides.get("kind", name)
    if kind not in BUILTINS:
        raise RuntimeConfigError(
            f"unknown runtime {name!r}: not built in ({', '.join(sorted(BUILTINS))}) "
            "and no [runtimes.<name>].argv template configured"
        )
    adapter = BUILTINS[kind](overrides)
    adapter.name = name
    return adapter

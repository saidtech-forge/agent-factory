# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Environment and tool lists per runtime and role: every agent and verify process starts from an empty environment.

`.forge/env.toml` names each variable a process receives, with the reason. It is read from the base branch only, so
a ticket branch that edits it changes nothing for that ticket, and verify fails a branch that adds, modifies or
deletes it (`gitops.ALWAYS_PROTECTED`). Without the file a process gets only the built-in defaults: the operating
system's own variables (`SYSTEM_ENV`), git's identity and config variables, and what its runtime adapter needs to
start and sign in (`Adapter.env_names`).

    version = 1

    [runtimes.claude.defaults]            # every role that runs on runtime `claude`
    env = { HTTPS_PROXY = "the model API is reached through the office proxy" }

    [runtimes.claude.implementer]
    env = { PIP_INDEX_URL = "package index for installing test dependencies" }
    tools = ["Read", "Grep", "Glob", "Edit", "Write", "Bash"]   # narrows the adapter's tool set, never widens it

    [verify]
    env = { TEST_DATABASE_URL = "local test database of the integration tests" }

A list may hold the runtime's own model login and local or test credentials, never a production, store or signing
credential: names that look like one (`forbidden_reason`) make the list invalid. That check reads names only, so a
production secret under an innocent name is not caught; the list's reviewers are.
"""

from __future__ import annotations

import hashlib
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ENV_RELPATH = Path(".forge") / "env.toml"
DEFAULTS_KEY = "defaults"

# Variables the operating system and the tools under it need to start (Windows and POSIX names; a name the parent
# does not have is simply not passed). No credentials: proxies and CA bundles, for example, must be listed.
SYSTEM_ENV: dict[str, str] = {
    "PATH": "program lookup",
    "PATHEXT": "Windows: executable extensions for program lookup",
    "SYSTEMROOT": "Windows: needed by every process (sockets, crypto)",
    "SYSTEMDRIVE": "Windows: system drive",
    "WINDIR": "Windows: system directory",
    "COMSPEC": "Windows: command interpreter",
    "TEMP": "temporary files",
    "TMP": "temporary files",
    "TMPDIR": "temporary files",
    "HOME": "home directory: user config and the runtime's own sign-in files",
    "USERPROFILE": "Windows: home directory",
    "HOMEDRIVE": "Windows: home directory drive",
    "HOMEPATH": "Windows: home directory path",
    "APPDATA": "Windows: per-user application data (runtime config)",
    "LOCALAPPDATA": "Windows: per-user local application data (runtime config and caches)",
    "PROGRAMDATA": "Windows: machine-wide application data",
    "PROGRAMFILES": "Windows: program directory",
    "PROGRAMFILES(X86)": "Windows: program directory",
    "PROGRAMW6432": "Windows: program directory",
    "COMMONPROGRAMFILES": "Windows: shared program files",
    "COMMONPROGRAMFILES(X86)": "Windows: shared program files",
    "COMPUTERNAME": "Windows: host name",
    "USERNAME": "Windows: account name",
    "USERDOMAIN": "Windows: account domain",
    "NUMBER_OF_PROCESSORS": "Windows: processor count",
    "PROCESSOR_ARCHITECTURE": "Windows: processor architecture",
    "OS": "Windows: operating system name",
    "USER": "account name",
    "LOGNAME": "account name",
    "SHELL": "the user's shell",
    "LANG": "locale",
    "LANGUAGE": "locale",
    "LC_ALL": "locale",
    "LC_CTYPE": "locale",
    "TERM": "terminal type",
    "TZ": "time zone",
    "XDG_CONFIG_HOME": "user config directory (runtime config)",
    "XDG_DATA_HOME": "user data directory (runtime data)",
    "XDG_CACHE_HOME": "user cache directory",
    "XDG_STATE_HOME": "user state directory",
    "XDG_RUNTIME_DIR": "per-session runtime directory",
}
GIT_ENV: dict[str, str] = {
    "GIT_CONFIG_GLOBAL": "git: the global config file (identity) the implementer commits with",
    "GIT_CONFIG_NOSYSTEM": "git: skip the system config",
    "GIT_AUTHOR_NAME": "git: commit identity",
    "GIT_AUTHOR_EMAIL": "git: commit identity",
    "GIT_COMMITTER_NAME": "git: commit identity",
    "GIT_COMMITTER_EMAIL": "git: commit identity",
    "GIT_TERMINAL_PROMPT": "git: never prompt for credentials",
    "GIT_OPTIONAL_LOCKS": "git: status takes no index lock while parallel reviewers read the worktree",
}

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# Production, store and signing credentials (by name). Whole words of the name, split at non-alphanumerics.
_FORBIDDEN_WORDS = frozenset(
    {
        "PROD",
        "PRODUCTION",
        "LIVE",
        "SIGNING",
        "SIGN",
        "CODESIGN",
        "KEYSTORE",
        "STORE",
        "APPSTORE",
        "CERTIFICATE",
        "P12",
        "PFX",
        "PROVISIONING",
        "DEPLOY",
        "RELEASE",
        "PUBLISH",
    }
)
_FORBIDDEN_PREFIXES = (
    "NPM_TOKEN",
    "NODE_AUTH_TOKEN",
    "PYPI_",
    "TWINE_",
    "CARGO_REGISTRY_",
    "GEM_HOST_",
    "NUGET_",
    "FASTLANE_",
    "MATCH_",
    "EXPO_TOKEN",
    "APP_STORE_",
    "ASC_",
    "GOOGLE_PLAY_",
    "SUPPLY_",
    "GH_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_TOKEN",
    "GPG_",
    "COSIGN_",
)


class EnvListError(ValueError):
    """`.forge/env.toml` on the base branch is invalid; no agent or verify process may start under it."""


@dataclass(frozen=True)
class RolePolicy:
    """What one role on one runtime receives: the listed variables (name -> reason) and, when listed, its tools."""

    env: Mapping[str, str] = field(default_factory=dict)
    tools: tuple[str, ...] | None = None
    sha256: str = ""


@dataclass(frozen=True)
class EnvList:
    sha256: str
    source: str
    runtimes: Mapping[str, Mapping[str, RolePolicy]] = field(default_factory=dict)
    verify: Mapping[str, str] = field(default_factory=dict)

    def role(self, runtime: str, role: str) -> RolePolicy:
        entries = self.runtimes.get(runtime, {})
        shared, own = entries.get(DEFAULTS_KEY, RolePolicy()), entries.get(role, RolePolicy())
        tools = own.tools if own.tools is not None else shared.tools
        return RolePolicy({**shared.env, **own.env}, tools, self.sha256)

    def names(self) -> set[str]:
        """Every variable name the list passes anywhere."""
        listed = {name for roles in self.runtimes.values() for policy in roles.values() for name in policy.env}
        return listed | set(self.verify)


def forbidden_reason(name: str) -> str | None:
    upper = name.upper()
    if upper.startswith(_FORBIDDEN_PREFIXES):
        return "a store, registry or platform publishing credential"
    words = set(re.split(r"[^A-Z0-9]+", upper))
    hit = sorted(words & _FORBIDDEN_WORDS)
    return f"looks like a production, store or signing credential ({hit[0]})" if hit else None


def _env_table(value: object, where: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise EnvListError(f'{where}.env must be a table of NAME = "reason"')
    env: dict[str, str] = {}
    for name, reason in value.items():
        if not _NAME.match(name):
            raise EnvListError(f"{where}.env: {name!r} is not a variable name")
        if not isinstance(reason, str) or not reason.strip():
            raise EnvListError(f"{where}.env.{name}: give the reason it is passed")
        forbidden = forbidden_reason(name)
        if forbidden:
            raise EnvListError(f"{where}.env.{name}: never passed to an agent: {forbidden}")
        env[name] = reason
    return env


def _policy(value: object, where: str) -> RolePolicy:
    if not isinstance(value, dict):
        raise EnvListError(f"[{where}] must be a table")
    unknown = sorted(set(value) - {"env", "tools"})
    if unknown:
        raise EnvListError(f"unknown key(s) in [{where}]: {', '.join(unknown)}")
    tools = value.get("tools")
    if tools is not None and (not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools)):
        raise EnvListError(f"{where}.tools must be a list of tool names")
    return RolePolicy(_env_table(value.get("env", {}), where), tuple(tools) if tools is not None else None)


def parse(text: str, source: str, roles: tuple[str, ...]) -> EnvList:
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise EnvListError(f"{source}: invalid TOML: {exc}") from exc
    unknown = sorted(set(data) - {"version", "runtimes", "verify"})
    if unknown:
        raise EnvListError(f"{source}: unknown key(s) at the top level: {', '.join(unknown)}")
    if data.get("version", 1) != 1:
        raise EnvListError(f"{source}: version must be 1")
    runtimes: dict[str, dict[str, RolePolicy]] = {}
    tables = data.get("runtimes", {})
    if not isinstance(tables, dict):
        raise EnvListError(f"{source}: [runtimes] must be a table")
    for runtime, entries in tables.items():
        if not isinstance(entries, dict):
            raise EnvListError(f"{source}: [runtimes.{runtime}] must be a table of roles")
        for role, value in entries.items():
            if role != DEFAULTS_KEY and role not in roles:
                raise EnvListError(f"{source}: [runtimes.{runtime}.{role}]: unknown role (known: {', '.join(roles)})")
            runtimes.setdefault(runtime, {})[role] = _policy(value, f"runtimes.{runtime}.{role}")
    verify = data.get("verify", {})
    if not isinstance(verify, dict) or sorted(set(verify) - {"env"}):
        raise EnvListError(f"{source}: [verify] may only hold env")
    return EnvList(sha, source, runtimes, _env_table(verify.get("env", {}), "verify"))


def base_ref(project_root: Path, base_branch: str) -> str:
    """The base branch as last fetched (`origin/<base>`), else the local base branch. No fetch: callers that need a
    fresh base (verify, worktree creation) fetch it themselves."""
    from agent_factory.gitops import git

    remote = f"origin/{base_branch}"
    found = git(project_root, "rev-parse", "--verify", "--quiet", f"{remote}^{{commit}}", check=False)
    return remote if found.returncode == 0 else base_branch


def load(project_root: Path, base_branch: str, ref: str | None = None) -> EnvList:
    """The list as committed on the base branch (`ref` overrides the ref). A missing file means built-ins only."""
    from agent_factory.config import BUILTIN_ROLES
    from agent_factory.gitops import git

    ref = ref or base_ref(project_root, base_branch)
    spec = f"{ref}:{ENV_RELPATH.as_posix()}"
    if git(project_root, "cat-file", "-e", spec, check=False).returncode != 0:
        return EnvList(hashlib.sha256(b"").hexdigest(), f"{spec} (absent: built-in defaults only)")
    shown = git(project_root, "show", spec, check=False)
    if shown.returncode != 0:
        raise EnvListError(f"{spec}: cannot read: {shown.stderr.strip()}")
    return parse(shown.stdout, spec, BUILTIN_ROLES)


def pick(names: Mapping[str, str] | set[str] | list[str], parent: Mapping[str, str] | None = None) -> dict[str, str]:
    """The named variables the parent has (case-insensitive on Windows, where `os.environ` is)."""
    parent = os.environ if parent is None else parent
    return {name: parent[name] for name in names if name in parent}


def agent_env(runtime_names: Mapping[str, str], policy: RolePolicy | None) -> dict[str, str]:
    """The environment of an agent process: built-in defaults, the runtime's own, then the role's list."""
    names = {**SYSTEM_ENV, **GIT_ENV, **runtime_names, **(policy.env if policy else {})}
    return pick(names)


def verify_env(listed: EnvList | None) -> dict[str, str]:
    """The environment of a verify command: built-in defaults plus the `[verify]` list, never an agent's."""
    return pick({**SYSTEM_ENV, **GIT_ENV, **(listed.verify if listed else {})})


def unlisted(listed: EnvList | None, runtime_names: set[str], parent: Mapping[str, str] | None = None) -> list[str]:
    """Names in the parent environment that no process receives: for `forge doctor` (names only, never values)."""
    parent = os.environ if parent is None else parent
    key = str.upper if os.name == "nt" else str
    passed = {key(n) for n in {*SYSTEM_ENV, *GIT_ENV, *runtime_names, *(listed.names() if listed else set())}}
    return sorted(name for name in parent if key(name) not in passed)

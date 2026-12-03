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
credential. The check is default-deny by name (`forbidden_reason`): a name that looks like any secret or production
setting makes the list invalid unless it is a built-in runtime's own login variable or starts with `TEST_`, `LOCAL_`
or `DEV_`. It reads names only, so a production secret under an innocent name is not caught; the list's reviewers are.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ENV_RELPATH = Path(".forge") / "env.toml"
DEFAULTS_KEY = "defaults"
ABSENT = "absent"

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
# Default-deny for names that look like a secret or a production setting (substrings of the upper-cased name), whole
# words for the ones that are common inside harmless names, and prefixes of signing, store, cloud and CI credentials.
_SECRET_PARTS = ("TOKEN", "SECRET", "PASSWORD", "PASS", "KEY", "CREDENTIAL", "AUTH", "PRIVATE", "PROD")
_SECRET_WORDS = frozenset(
    {"PAT", "LIVE", "SIGNING", "SIGN", "CODESIGN", "STORE", "APPSTORE", "CERTIFICATE", "P12", "PFX", "PROVISIONING"}
    | {"DEPLOY", "RELEASE", "PUBLISH"}
)
_SECRET_PREFIXES = (
    "CSC_",
    "APPLE_",
    "AWS_",
    "KEYCHAIN",
    "ANDROID_KEY",
    "DOCKER_",
    "CI_JOB_TOKEN",
    "GL_TOKEN",
    "NPM_",
    "NODE_AUTH",
    "PYPI_",
    "TWINE_",
    "CARGO_REGISTRY_",
    "GEM_HOST_",
    "NUGET_",
    "FASTLANE_",
    "MATCH_",
    "EXPO_",
    "APP_STORE_",
    "ASC_",
    "GOOGLE_PLAY_",
    "GOOGLE_APPLICATION_",
    "SUPPLY_",
    "GH_",
    "GITHUB_",
    "GITLAB_",
    "GPG_",
    "COSIGN_",
)
_ALLOWED_PREFIXES = ("TEST_", "LOCAL_", "DEV_")


class EnvListError(ValueError):
    """`.forge/env.toml` on the base branch is invalid; no agent or verify process may start under it."""


@dataclass(frozen=True)
class RolePolicy:
    """What one role on one runtime receives: the listed variables (name -> reason) and, when listed, its tools.
    `blob` is the git blob id of the list it came from ("absent" without one), `base` the base commit it was read
    from."""

    env: Mapping[str, str] = field(default_factory=dict)
    tools: tuple[str, ...] | None = None
    blob: str = ABSENT
    base: str | None = None


@dataclass(frozen=True)
class EnvList:
    blob: str
    source: str
    runtimes: Mapping[str, Mapping[str, RolePolicy]] = field(default_factory=dict)
    verify: Mapping[str, str] = field(default_factory=dict)
    base: str | None = None

    def role(self, runtime: str, role: str) -> RolePolicy:
        """The role's own entry over the runtime's defaults: variables are merged, tools intersected (a role's list
        narrows the defaults' list, never widens it)."""
        entries = self.runtimes.get(runtime, {})
        shared, own = entries.get(DEFAULTS_KEY, RolePolicy()), entries.get(role, RolePolicy())
        if own.tools is None or shared.tools is None:
            tools = own.tools if own.tools is not None else shared.tools
        else:
            tools = tuple(t for t in own.tools if t in shared.tools)
        return RolePolicy({**shared.env, **own.env}, tools, self.blob, self.base)


def model_logins() -> frozenset[str]:
    """The built-in adapters' own start and sign-in variables, the only secret-looking names a runtime list may hold."""
    from agent_factory.runtimes import BUILTINS

    return frozenset(name.upper() for adapter in BUILTINS.values() for name in adapter.env_names)


def forbidden_reason(name: str, logins: frozenset[str] = frozenset()) -> str | None:
    upper = name.upper()
    if upper in logins or upper.startswith(_ALLOWED_PREFIXES):
        return None
    if upper.startswith(_SECRET_PREFIXES):
        return "a signing, store, cloud, registry or platform credential"
    part = next((p for p in _SECRET_PARTS if p in upper), None)
    word = next(iter(sorted(set(re.split(r"[^A-Z0-9]+", upper)) & _SECRET_WORDS)), None)
    if part or word:
        return f"looks like a secret or production setting ({part or word})"
    return None


def _env_table(value: object, where: str, logins: frozenset[str]) -> dict[str, str]:
    if not isinstance(value, dict):
        raise EnvListError(f'{where}.env must be a table of NAME = "reason"')
    env: dict[str, str] = {}
    for name, reason in value.items():
        if not _NAME.match(name):
            raise EnvListError(f"{where}.env: {name!r} is not a variable name")
        if not isinstance(reason, str) or not reason.strip():
            raise EnvListError(f"{where}.env.{name}: give the reason it is passed")
        forbidden = forbidden_reason(name, logins)
        if forbidden:
            raise EnvListError(
                f"{where}.env.{name}: never passed: {forbidden}; only a runtime's own model login or a TEST_, LOCAL_"
                " or DEV_ name may look like a credential"
            )
        env[name] = reason
    return env


def _policy(value: object, where: str, logins: frozenset[str]) -> RolePolicy:
    if not isinstance(value, dict):
        raise EnvListError(f"[{where}] must be a table")
    unknown = sorted(set(value) - {"env", "tools"})
    if unknown:
        raise EnvListError(f"unknown key(s) in [{where}]: {', '.join(unknown)}")
    tools = value.get("tools")
    if tools is not None and (not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools)):
        raise EnvListError(f"{where}.tools must be a list of tool names")
    return RolePolicy(_env_table(value.get("env", {}), where, logins), tuple(tools) if tools is not None else None)


def parse(text: str, source: str, roles: tuple[str, ...], blob: str = ABSENT, base: str | None = None) -> EnvList:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise EnvListError(f"{source}: invalid TOML: {exc}") from exc
    unknown = sorted(set(data) - {"version", "runtimes", "verify"})
    if unknown:
        raise EnvListError(f"{source}: unknown key(s) at the top level: {', '.join(unknown)}")
    version = data.get("version", 1)
    if isinstance(version, bool) or version != 1:
        raise EnvListError(f"{source}: version must be 1")
    logins = model_logins()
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
            runtimes.setdefault(runtime, {})[role] = _policy(value, f"runtimes.{runtime}.{role}", logins)
    verify = data.get("verify", {})
    if not isinstance(verify, dict) or sorted(set(verify) - {"env"}):
        raise EnvListError(f"{source}: [verify] may only hold env")
    return EnvList(blob, source, runtimes, _env_table(verify.get("env", {}), "verify", frozenset()), base)


def load(project_root: Path, base_branch: str, base: str | None = None) -> EnvList:
    """The list as committed on the base branch. `base` is the base commit already resolved by the caller; without
    it the last fetched base (`refs/remotes/origin/<base>`, else `refs/heads/<base>`, never a short name an agent
    could shadow) is resolved here once. Everything is read from that commit. A missing file means built-ins only."""
    from agent_factory.config import BUILTIN_ROLES
    from agent_factory.gitops import base_ref, git

    if base is None:
        found = git(
            project_root,
            "rev-parse",
            "--verify",
            "--quiet",
            f"{base_ref(project_root, base_branch)}^{{commit}}",
            check=False,
        )
        base = found.stdout.strip() or None
    if base is None:
        return EnvList(ABSENT, f"{base_branch} (no commit: built-in defaults only)")
    spec = f"{base}:{ENV_RELPATH.as_posix()}"
    blob = git(project_root, "rev-parse", "--verify", "--quiet", spec, check=False).stdout.strip()
    if not blob:
        return EnvList(ABSENT, f"{spec} (absent: built-in defaults only)", base=base)
    shown = git(project_root, "cat-file", "blob", blob, check=False)
    if shown.returncode != 0:
        raise EnvListError(f"{spec}: cannot read: {shown.stderr.strip()}")
    return parse(shown.stdout, spec, BUILTIN_ROLES, blob, base)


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


def unlisted(passed: set[str], parent: Mapping[str, str] | None = None) -> list[str]:
    """Names in the parent environment outside `passed` (the names some process really receives) and the built-in
    defaults: for `forge doctor` (names only, never values)."""
    parent = os.environ if parent is None else parent
    key = str.upper if os.name == "nt" else str
    known = {key(n) for n in {*SYSTEM_ENV, *GIT_ENV, *passed}}
    return sorted(name for name in parent if key(name) not in known)

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from pathlib import Path

import pytest

from agent_factory.config import BUILTIN_ROLES, DEFAULT_PROTECTED, Config, ConfigError, load_config, parse_config

FULL = """\
version = 1

[project]
base_branch = "develop"

[defaults]
runtime = "claude"
model = "opus"
timeout_minutes = 20
concurrency = 4
max_cycles = 5

[verify]
commands = ["ruff check .", "pytest -q"]
protected = [".forge/**"]
shell = "bash"

[land]
auto = true
wait_minutes = 90
required_checks = "all"

[land.review_bot]
login = "chatgpt-codex-connector[bot]"
request = "@codex review"

[roles.implementer]
runtime = "codex"
model = "gpt-6.1-sol"

[roles.signer]
runtime = "hermes"
profile = "solution-architect"
timeout_minutes = 45

[runtimes.mybot]
argv = ["mybot", "--prompt-file", "{prompt_file}"]

[sources.github]
label = "forge"
"""


def write_config(root: Path, text: str) -> None:
    (root / ".forge").mkdir(parents=True, exist_ok=True)
    (root / ".forge" / "config.toml").write_text(text, encoding="utf-8")


def test_full_config_is_loaded(tmp_path):
    write_config(tmp_path, FULL)
    cfg = load_config(tmp_path)
    assert isinstance(cfg, Config)
    assert cfg.project_root == tmp_path.resolve()
    assert (cfg.base_branch, cfg.concurrency, cfg.max_cycles) == ("develop", 4, 5)
    assert cfg.verify_commands == ["ruff check .", "pytest -q"]
    assert (cfg.protected, cfg.shell) == ([".forge/**"], "bash")
    assert (cfg.land_auto, cfg.land_wait_minutes, cfg.required_checks) == (True, 90, "all")
    assert cfg.review_bot == {"login": "chatgpt-codex-connector[bot]", "request": "@codex review"}
    assert cfg.roles["implementer"] == {
        "runtime": "codex",
        "model": "gpt-6.1-sol",
        "profile": None,
        "timeout_minutes": 20,
    }
    assert cfg.roles["signer"] == {
        "runtime": "hermes",
        "model": "opus",
        "profile": "solution-architect",
        "timeout_minutes": 45,
    }
    assert cfg.roles["planner"]["runtime"] == "claude"
    assert set(cfg.roles) == set(BUILTIN_ROLES)
    assert cfg.runtimes == {"mybot": {"argv": ["mybot", "--prompt-file", "{prompt_file}"]}}
    assert cfg.sources == {"github": {"label": "forge"}}


def test_defaults_for_minimal_config(tmp_path):
    write_config(tmp_path, "")
    cfg = load_config(tmp_path)
    assert cfg.base_branch == "main"
    assert (cfg.concurrency, cfg.max_cycles) == (1, 3)
    assert cfg.verify_commands == []
    assert cfg.protected == list(DEFAULT_PROTECTED)
    assert cfg.shell is None
    assert (cfg.land_auto, cfg.land_wait_minutes, cfg.required_checks, cfg.review_bot) == (False, 60, "required", None)
    assert all(role["runtime"] == "claude" and role["timeout_minutes"] == 30 for role in cfg.roles.values())


def test_custom_runtime_can_be_used_by_a_role(tmp_path):
    write_config(tmp_path, '[runtimes.mine]\nargv = ["x"]\n[roles.triager]\nruntime = "mine"\n')
    assert load_config(tmp_path).roles["triager"]["runtime"] == "mine"


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError) as info:
        load_config(tmp_path)
    assert info.value.path == tmp_path.resolve() / ".forge" / "config.toml"
    assert "forge init" in info.value.message


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("[project\n", "invalid TOML"),
        ("[defaults]\nconcurrency = 0\n", "defaults.concurrency must be >= 1"),
        ('[defaults]\nconcurrency = "2"\n', "defaults.concurrency must be an integer"),
        ("[defaults]\nmax_cycles = true\n", "defaults.max_cycles must be an integer"),
        ('[defaults]\nruntime = "nope"\n', "unknown runtime 'nope'"),
        ('[verify]\ncommands = "pytest"\n', "verify.commands must be a list"),
        ('[verify]\ncommands = ["ok", 3]\n', "verify.commands must be a list"),
        ('[verify]\nprotected = [""]\n', "verify.protected must be a list"),
        ('[verify]\ncommand = ["pytest"]\n', "unknown key(s) in [verify]: command"),
        ('[land]\nauto = "yes"\n', "land.auto must be true or false"),
        ('[land]\nrequired_checks = "some"\n', "land.required_checks must be one of"),
        ("[land]\nwait_minutes = 0\n", "land.wait_minutes must be >= 1"),
        ('[land.review_bot]\nlogin = "bot"\n', "land.review_bot.request is required"),
        ('[land.review_bot]\nlogin = "bot"\nrequest = "go"\nextra = 1\n', "unknown key(s) in [land.review_bot]"),
        ('[land]\nreview_bot = "bot"\n', "land.review_bot must be a table"),
        ('[roles.janitor]\nruntime = "claude"\n', "unknown role 'janitor'"),
        ('[roles.planner]\nruntime = "gpt"\n', "roles.planner.runtime: unknown runtime 'gpt'"),
        ('[roles.planner]\nmodle = "x"\n', "unknown key(s) in [roles.planner]: modle"),
        ("[roles.planner]\ntimeout_minutes = -1\n", "roles.planner.timeout_minutes must be >= 1"),
        ("[roles]\nplanner = 3\n", "[roles.planner] must be a table"),
        ('[project]\nbase_branch = ""\n', "project.base_branch must be a non-empty string"),
        ("project = 3\n", "project must be a table"),
        ("[surprise]\n", "unknown key(s) in the top level: surprise"),
        ("[runtimes]\nfoo = 1\n", "[runtimes.foo] must be a table"),
        ('[sources]\ngithub = "yes"\n', "[sources.github] must be a table"),
        ("version = 0\n", "config.version must be >= 1"),
    ],
)
def test_validation_errors(tmp_path, text, fragment):
    write_config(tmp_path, text)
    with pytest.raises(ConfigError) as info:
        load_config(tmp_path)
    assert fragment in info.value.message
    assert info.value.path.name == "config.toml"
    assert str(info.value).startswith(str(info.value.path))


def test_parse_config_reports_the_given_path(tmp_path):
    with pytest.raises(ConfigError) as info:
        parse_config(tmp_path, "[land]\nauto = 1\n", Path("origin/main:.forge/config.toml"))
    assert info.value.path == Path("origin/main:.forge/config.toml")


def test_config_is_frozen(tmp_path):
    write_config(tmp_path, "")
    cfg = load_config(tmp_path)
    with pytest.raises(AttributeError):
        cfg.base_branch = "other"  # type: ignore[misc]


ROLE_EXTRAS = """\
[defaults]
runtime = "claude"
timeout_minutes = 20

[roles.defaults]
runtime = "codex"
model = "gpt-5-codex"

[roles.triager]
runtime = "claude"

[roles.panel]
low = ["reviewer-correctness", "reviewer-tests"]
security = ["reviewer-security"]

[roles.signer]
runtime = "codex"

[roles.signer.alternate]
runtime = "hermes"
profile = "solution-architect"

[runtimes.codex]
model = "gpt-5-codex"
extra_args = ["-c", "model_reasoning_effort=high"]

[runtimes.hermes]
prompt_via = "file"
max_turns = 50

[runtimes.mine]
kind = "command"
argv = ["mine", "{prompt_file}"]
version_argv = ["mine", "--version"]
"""


def test_role_defaults_panel_alternate_and_runtime_overrides_are_accepted(tmp_path):
    cfg = parse_config(tmp_path, ROLE_EXTRAS)
    assert cfg.roles["planner"] == {"runtime": "codex", "model": "gpt-5-codex", "profile": None, "timeout_minutes": 20}
    assert cfg.roles["triager"]["runtime"] == "claude" and cfg.roles["triager"]["model"] == "gpt-5-codex"
    assert cfg.review_panel == {"low": ["reviewer-correctness", "reviewer-tests"], "security": ["reviewer-security"]}
    assert cfg.signer_alternate == {"runtime": "hermes", "model": None, "profile": "solution-architect"}
    assert "alternate" not in cfg.roles["signer"] and "defaults" not in cfg.roles and "panel" not in cfg.roles
    assert cfg.runtimes["codex"]["extra_args"] == ["-c", "model_reasoning_effort=high"]
    assert cfg.runtimes["hermes"]["max_turns"] == 50


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ('[roles.defaults]\nflavour = "x"\n', "unknown key(s) in [roles.defaults]"),
        ('[roles.defaults]\nruntime = "nope"\n', "roles.defaults.runtime: unknown runtime"),
        ("[roles.defaults]\ntimeout_minutes = 0\n", "roles.defaults.timeout_minutes must be >= 1"),
        ('[roles.panel]\nlow = ["reviewer-vibes"]\n', "unknown reviewer(s) reviewer-vibes"),
        ("[roles.panel]\nlow = []\n", "roles.panel.low: a risk level needs at least one reviewer"),
        ('[roles.panel]\nhuge = ["reviewer-tests"]\n', "unknown key(s) in [roles.panel]: huge"),
        ('[roles.panel]\nlow = "reviewer-tests"\n', "roles.panel.low must be a list"),
        ('[roles.signer.alternate]\nmodel = "x"\n', "roles.signer.alternate.runtime is required"),
        ('[roles.signer.alternate]\nruntime = "ghost"\n', "unknown runtime 'ghost'"),
        ('[roles.signer.alternate]\nruntime = "claude"\ntimeout = 3\n', "unknown key(s) in [roles.signer.alternate]"),
        ('[runtimes.codex]\nmodle = "x"\n', "unknown key(s) in [runtimes.codex]: modle"),
        ('[runtimes.codex]\nextra_args = "-v"\n', "runtimes.codex.extra_args must be a list"),
        ('[runtimes.codex]\nenv = { A = "1" }\n', "[runtimes.codex] env is not supported"),
        ('[runtimes.claude]\nwrite_args = ["--tools", "Bash"]\n', "write_args: --tools is set by forge"),
        ('[runtimes.claude]\nextra_args = ["--tools=Bash"]\n', "runtimes.claude.extra_args: --tools is set by forge"),
        ('[runtimes.claude]\nread_only_args = ["--allowedTools", "Bash"]\n', "--allowedTools is set by forge"),
        ('[runtimes.claude]\nextra_args = ["--disallowedTools=Read"]\n', "--disallowedTools is set by forge"),
        ('[runtimes.claude]\nextra_args = ["--mcp-config", "/abs/mcp.json"]\n', "--mcp-config would add tools"),
        ('[runtimes.claude]\nwrite_args = ["--settings=/abs/s.json"]\n', "--settings would add tools"),
        ('[runtimes.claude]\nextra_args = ["--dangerously-skip-permissions"]\n', "skips the permission checks"),
        ('[runtimes.x]\nargv = ["x"]\nextra_args = ["--allow-dangerously-skip-permissions"]\n', "skips the permission"),
        ('[runtimes.claude]\nwrite_args = ["--permission-mode", "bypassPermissions"]\n', "bypassPermissions is not"),
        ('[runtimes.claude]\nread_only_args = ["--permission-mode=BypassPermissions"]\n', "bypassPermissions is not"),
        ('[runtimes.x]\nkind = "telepathy"\n', "runtimes.x.kind must be one of"),
        ('[runtimes.x]\nkind = "command"\n', "needs argv"),
        ("[runtimes.hermes]\nmax_turns = 0\n", "runtimes.hermes.max_turns must be >= 1"),
    ],
)
def test_role_and_runtime_extras_are_validated(tmp_path, text, fragment):
    with pytest.raises(ConfigError) as caught:
        parse_config(tmp_path, text)
    assert fragment in str(caught.value)

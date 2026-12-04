# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Adapter tests against fake agent CLIs: argv, prompt delivery, final text, usage, timeout kill."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from rt_harness import core_config
from rt_support import FAKE_CLI, make_shim

from agent_factory.runtimes import READ_ONLY, WRITE, RuntimeConfigError, get_runtime
from agent_factory.runtimes.base import pid_file, stop_orphan
from agent_factory.runtimes.command import render
from agent_factory.state import pid_alive

PROMPT = 'Line one with "quotes" and $(no-subst)\nSecond line: VERDICT stays data\n'


@pytest.fixture
def env(tmp_path, monkeypatch):
    record = tmp_path / "rec"
    monkeypatch.setenv("FAKE_AGENT_DIR", str(record))
    work = tmp_path / "work dir"
    work.mkdir()

    def setup(flavor: str, mode: str = "reply", reply: str = "VERDICT: PASS\n\nall good", **overrides):
        monkeypatch.setenv("FAKE_AGENT_FLAVOR", flavor)
        monkeypatch.setenv("FAKE_AGENT_MODE", mode)
        monkeypatch.setenv("FAKE_AGENT_REPLY", reply)
        shim = make_shim(tmp_path / "bin", flavor)
        cfg = core_config(work, runtimes={flavor: {"binary": str(shim), **overrides}})
        return get_runtime(cfg, flavor)

    def calls():
        lines = (record / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    return setup, calls, work, tmp_path / "logs" / "attempt.log"


def test_available_reports_version(env):
    setup, _, _, _ = env
    ok, version = setup("claude").available()
    assert ok and version == "fake-claude 9.9.9"


def test_missing_binary_is_unavailable_and_run_returns_127(tmp_path):
    cfg = core_config(tmp_path, runtimes={"claude": {"binary": "definitely-not-installed-forge-xyz"}})
    runtime = get_runtime(cfg, "claude")
    assert runtime.available()[0] is False
    result = runtime.run("hi", tmp_path, READ_ONLY, None, None, 5, tmp_path / "l.log")
    assert result.exit_code == 127


def test_claude_read_only_argv_stdin_final_and_usage(env):
    setup, calls, work, log = env
    result = setup("claude").run(PROMPT, work, READ_ONLY, "sonnet", None, 60, log)
    call = calls()[0]
    argv = call["argv"]
    # E-2's controlled-source flags come first, so no configured arg can turn them into prompt text or a value
    assert argv[:7] == [
        "-p",
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--output-format",
        "json",
        "--no-session-persistence",
    ]
    assert "--tools=Read,Grep,Glob" in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert "Bash" in argv[argv.index("--disallowedTools") + 1]
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert call["stdin"].replace("\r\n", "\n") == PROMPT
    assert Path(call["cwd"]) == work
    assert result.exit_code == 0 and not result.timed_out
    assert result.final_text == "VERDICT: PASS\n\nall good"
    assert result.usage == {
        "input_tokens": 11,
        "output_tokens": 22,
        "cache_read_tokens": 33,
        "cache_write_tokens": 44,
        "cost_usd": 0.0123,
        "model": "claude-test-model",
        "turns": 2,
        "normalised": {"prompt_total": 88, "fresh_input": 11, "cache_read": 33, "cache_write": 44, "output": 22},
    }
    assert "--- stdout ---" in log.read_text(encoding="utf-8")


def test_claude_write_capability_allows_edits(env):
    setup, calls, work, log = env
    setup("claude").run(PROMPT, work, WRITE, None, None, 60, log)
    argv = calls()[0]["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert "--strict-mcp-config" in argv, "user MCP servers must not run inside the ticket worktree"
    assert "--tools=Read,Grep,Glob,Edit,Write,NotebookEdit,Bash" in argv  # E-1: always restricted
    assert "--model" not in argv


def test_claude_unparseable_output_is_failure(env, monkeypatch):
    setup, _, work, log = env
    runtime = setup("claude")
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")  # same shim, but it now prints plain text instead of JSON
    broken = runtime.run(PROMPT, work, READ_ONLY, None, None, 60, log)
    assert broken.exit_code != 0 and broken.final_text == ""


def test_codex_argv_stdin_output_file_and_usage(env):
    setup, calls, work, log = env
    result = setup("codex", reply="VERDICT: CHANGES\n\n- a.py:1 bug").run(
        PROMPT, work, READ_ONLY, "gpt-x", "prof", 60, log
    )
    argv = calls()[0]["argv"]
    assert argv[0] == "exec" and argv[-1] == "-"
    assert argv[argv.index("-s") + 1] == "read-only"
    assert argv[argv.index("-c") + 1] == "approval_policy=never"
    assert "--ignore-user-config" in argv, "user MCP servers/hooks must not run beside the sandbox"
    assert Path(argv[argv.index("-C") + 1]) == work
    assert argv[argv.index("-m") + 1] == "gpt-x" and argv[argv.index("-p") + 1] == "prof"
    assert "--json" in argv and "-o" in argv
    assert calls()[0]["stdin"].replace("\r\n", "\n") == PROMPT
    assert result.final_text == "VERDICT: CHANGES\n\n- a.py:1 bug"  # from -o, not the earlier 'draft' event
    assert result.usage == {
        "input_tokens": 100,
        "cache_read_tokens": 40,
        "output_tokens": 7,
        "reasoning_tokens": 3,
        "normalised": {"prompt_total": 100, "fresh_input": 60, "cache_read": 40, "cache_write": None, "output": 7},
    }


def test_codex_write_uses_workspace_write(env):
    setup, calls, work, log = env
    setup("codex").run(PROMPT, work, WRITE, None, None, 60, log)
    argv = calls()[0]["argv"]
    assert argv[argv.index("-s") + 1] == "workspace-write" and "--ignore-user-config" in argv


def test_hermes_file_mode_for_batch_shims_and_multiline_prompts(env):
    setup, calls, work, log = env
    runtime = setup("hermes", reply="VERDICT: APPROVE\n\nfine", prompt_via="file")
    result = runtime.run(PROMPT, work, READ_ONLY, "m1", "solution-architect", 60, log)
    argv = calls()[0]["argv"]
    assert argv[:2] == ["-p", "solution-architect"]
    assert argv[2:5] == ["chat", "--oneshot", "-Q"]
    query_file = Path(argv[argv.index("--query-file") + 1])
    assert query_file.read_text(encoding="utf-8") == PROMPT
    assert Path(argv[argv.index("--in") + 1]) == work
    assert argv[argv.index("-m") + 1] == "m1"
    assert result.final_text == "VERDICT: APPROVE\n\nfine"  # session_id line stripped
    assert result.usage is None


def test_hermes_auto_mode_avoids_argv_through_cmd_shims(env):
    setup, calls, work, log = env
    runtime = setup("hermes")
    runtime.run(PROMPT, work, READ_ONLY, None, None, 60, log)
    argv = calls()[0]["argv"]
    if os.name == "nt":
        assert "--query-file" in argv and "-z" not in argv
    else:
        assert argv[argv.index("-z") + 1] == PROMPT


def test_hermes_argv_limit_counts_encoded_size(tmp_path, monkeypatch):
    from agent_factory.runtimes import hermes

    runtime = get_runtime(core_config(tmp_path), "hermes")
    monkeypatch.setattr(hermes, "IS_WINDOWS", False)
    assert runtime.use_argv_prompt("/usr/bin/hermes", "a" * 45_000)
    wide = "\u754c" * 45_000  # 45,000 characters but 135,000 UTF-8 bytes
    assert not runtime.use_argv_prompt("/usr/bin/hermes", wide)
    monkeypatch.setattr(hermes, "IS_WINDOWS", True)
    assert runtime.use_argv_prompt("/usr/bin/hermes", "a" * 20_000)
    assert not runtime.use_argv_prompt("/usr/bin/hermes", "\U0001f600" * 13_000), "26,000 UTF-16 units"


def test_hermes_argv_mode_reads_usage_file(env):
    setup, calls, work, log = env
    runtime = setup("hermes", reply="VERDICT: PASS\n\nok", prompt_via="argv")
    result = runtime.run("single line prompt", work, READ_ONLY, None, "coder", 60, log)
    argv = calls()[0]["argv"]
    assert argv[:2] == ["-p", "coder"]
    assert argv[argv.index("-z") + 1] == "single line prompt"
    assert "--usage-file" in argv
    assert result.final_text == "VERDICT: PASS\n\nok"
    assert result.usage["input_tokens"] == 5 and result.usage["cost_usd"] == 0.5
    assert result.usage["model"] == "hermes-model"
    assert result.usage["normalised"] == {
        "prompt_total": 5,
        "fresh_input": 4,
        "cache_read": 1,
        "cache_write": 0,
        "output": 6,
    }


def test_opencode_agents_stdin_last_message_and_summed_usage(env):
    setup, calls, work, log = env
    runtime = setup("opencode", reply="VERDICT: PASS\n\nshipped")
    result = runtime.run(PROMPT, work, READ_ONLY, "prov/model", None, 60, log)
    call = calls()[0]
    argv = call["argv"]
    assert argv[:3] == ["run", "--format", "json"]
    assert argv[argv.index("--agent") + 1] == "plan"
    assert Path(argv[argv.index("--dir") + 1]) == work
    assert argv[argv.index("-m") + 1] == "prov/model"
    assert call["stdin"].replace("\r\n", "\n") == PROMPT
    assert result.final_text == "VERDICT: PASS\n\nshipped"
    assert result.usage == {
        "input_tokens": 30,
        "output_tokens": 5,
        "reasoning_tokens": 1,
        "cache_read_tokens": 10,
        "cache_write_tokens": 1,
        "cost_usd": 0.75,
        "normalised": {"prompt_total": 41, "fresh_input": 30, "cache_read": 10, "cache_write": 1, "output": 6},
    }
    runtime.run(PROMPT, work, WRITE, None, None, 60, log)
    assert calls()[1]["argv"][calls()[1]["argv"].index("--agent") + 1] == "build"


def test_extra_args_env_and_capability_overrides(env, monkeypatch):
    setup, calls, work, log = env
    runtime = setup("codex", extra_args=["--ephemeral"], read_only_args=["-s", "read-only"])
    runtime.run(PROMPT, work, READ_ONLY, None, None, 60, log)
    argv = calls()[0]["argv"]
    assert argv[-1] == "--ephemeral" and "approval_policy=never" not in argv


def test_nonzero_exit_is_reported(env):
    setup, _, work, log = env
    result = setup("opencode", mode="fail").run(PROMPT, work, READ_ONLY, None, None, 60, log)
    assert result.exit_code == 3 and not result.timed_out


def test_unknown_capability_rejected(env):
    setup, _, work, log = env
    with pytest.raises(ValueError):
        setup("claude").run(PROMPT, work, "admin", None, None, 60, log)


def test_timeout_kills_whole_process_tree(env, tmp_path):
    setup, _, work, log = env
    runtime = setup("claude", mode="sleep")
    started = time.monotonic()
    result = runtime.run(PROMPT, work, READ_ONLY, None, None, 3, log)
    assert result.timed_out
    assert time.monotonic() - started < 60
    grandchild = int((tmp_path / "rec" / "grandchild.pid").read_text())
    deadline = time.monotonic() + 15
    while pid_alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not pid_alive(grandchild), "grandchild survived the timeout kill"
    assert "timed_out: True" in log.read_text(encoding="utf-8")


def _sleeper(own_group: bool) -> subprocess.Popen:
    flags = {}
    if own_group and os.name == "nt":
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    elif own_group:
        flags = {"start_new_session": True}
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], **flags)


def test_capture_files_held_open_briefly_are_still_removed(tmp_path, monkeypatch):
    from agent_factory.runtimes import base

    held = tmp_path / "a.log.stdout"
    held.write_text("x", encoding="utf-8")
    real_unlink, calls = Path.unlink, []

    def busy_then_free(self, missing_ok=False):
        calls.append(self)
        if len(calls) < 3:
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", busy_then_free)
    base._remove_when_released(held, delay=0)
    assert len(calls) == 3 and not held.exists()
    calls.clear()
    monkeypatch.setattr(
        Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError(32, "busy"))
    )
    base._remove_when_released(held, attempts=2, delay=0)  # still locked: left behind, never raises


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_agent_background_children_are_stopped_after_a_normal_exit(tmp_path):
    from agent_factory.runtimes.base import run_process

    late = tmp_path / "late-write.txt"
    child = tmp_path / "child.py"
    child.write_text(f"import pathlib, time\ntime.sleep(3)\npathlib.Path({str(late)!r}).write_text('x')\n")
    parent = f"import subprocess, sys\nsubprocess.Popen([sys.executable, {str(child)!r}])\nprint('done')\n"
    outcome = run_process([sys.executable, "-c", parent], tmp_path, 60, tmp_path / "logs" / "a.log")
    assert outcome.exit_code == 0
    time.sleep(5)
    assert not late.exists(), "the agent's background child kept writing after the attempt ended"


def test_run_process_removes_its_pid_marker(env):
    setup, _, work, log = env
    setup("claude").run(PROMPT, work, READ_ONLY, None, None, 60, log)
    assert log.exists() and not pid_file(log).exists()


def test_stop_orphan_kills_the_recorded_agent(tmp_path):
    proc = _sleeper(own_group=True)
    marker = tmp_path / "implementer-c1-1.log.pid"
    marker.write_text(json.dumps({"pid": proc.pid, "started": time.time()}), encoding="utf-8")
    try:
        assert stop_orphan(marker) == proc.pid
        assert proc.wait(timeout=15) is not None
        assert not marker.exists()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_stop_orphan_ignores_dead_and_reused_pids(tmp_path):
    marker = tmp_path / "a.log.pid"
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    marker.write_text(json.dumps({"pid": done.pid, "started": time.time()}), encoding="utf-8")
    assert stop_orphan(marker) is None and not marker.exists()

    stranger = _sleeper(own_group=False)  # a live process that is not the agent we recorded
    try:
        marker.write_text(json.dumps({"pid": stranger.pid, "started": 0}), encoding="utf-8")
        assert stop_orphan(marker) is None
        assert stranger.poll() is None, "a process that merely reuses the pid is left alone"
    finally:
        stranger.kill()
        stranger.wait()
    leader = _sleeper(own_group=True)  # leads its own group/session, but started long after the recorded time
    try:
        marker.write_text(json.dumps({"pid": leader.pid, "started": 0}), encoding="utf-8")
        assert stop_orphan(marker) is None
        assert leader.poll() is None, "a reused pid that leads a session is still checked by start time"
    finally:
        leader.kill()
        leader.wait()
    marker.write_text("not json", encoding="utf-8")
    assert stop_orphan(marker) is None and not marker.exists()


# -- command runtime ---------------------------------------------------------------------------------------------


def command_cfg(tmp_path: Path, **spec):
    base = {"argv": [sys.executable, str(FAKE_CLI), "--cwd", "{cwd}", "--model", "{model}", "--pf", "{prompt_file}"]}
    return core_config(tmp_path, runtimes={"mine": {**base, **spec}})


def test_command_runtime_file_prompt_and_placeholders(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "plain")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\ncmd")
    runtime = get_runtime(command_cfg(tmp_path), "mine")
    assert runtime.available()[0]
    result = runtime.run(PROMPT, tmp_path, READ_ONLY, None, None, 60, tmp_path / "logs" / "a.log")
    call = json.loads((tmp_path / "rec" / "calls.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "--model" not in call["argv"]  # empty placeholder dropped together with its option
    assert Path(call["argv"][call["argv"].index("--cwd") + 1]) == tmp_path
    assert Path(call["argv"][call["argv"].index("--pf") + 1]).read_text(encoding="utf-8") == PROMPT
    assert result.final_text == "VERDICT: PASS\n\ncmd"


def test_command_runtime_stdin_and_json_output(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_DIR", str(tmp_path / "rec"))
    monkeypatch.setenv("FAKE_AGENT_FLAVOR", "claude")
    monkeypatch.setenv("FAKE_AGENT_REPLY", "VERDICT: PASS\n\njson")
    cfg = command_cfg(
        tmp_path,
        prompt="stdin",
        output="json:result",
        usage="json:usage",
        argv_write=[sys.executable, str(FAKE_CLI), "--write-mode"],
    )
    runtime = get_runtime(cfg, "mine")
    result = runtime.run(PROMPT, tmp_path, WRITE, "m", None, 60, tmp_path / "logs" / "a.log")
    call = json.loads((tmp_path / "rec" / "calls.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert call["argv"] == ["--write-mode"]
    assert call["stdin"].replace("\r\n", "\n") == PROMPT
    assert result.final_text == "VERDICT: PASS\n\njson"
    assert result.usage["output_tokens"] == 22


def test_command_runtime_output_file(tmp_path, monkeypatch):
    script = tmp_path / "writer.py"
    script.write_text(
        "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('VERDICT: PASS\\n\\nfile')\n", encoding="utf-8"
    )
    cfg = core_config(
        tmp_path,
        runtimes={"w": {"argv": [sys.executable, str(script), "{output_file}"], "output": "file"}},
    )
    result = get_runtime(cfg, "w").run("p", tmp_path, READ_ONLY, None, None, 60, tmp_path / "logs" / "w.log")
    assert result.final_text == "VERDICT: PASS\n\nfile"


def test_command_runtime_argument_prompt():
    assert render(["tool", "--prompt", "{prompt}", "--model", "{model}"], {"prompt": "hi there", "model": ""}) == [
        "tool",
        "--prompt",
        "hi there",
    ]


def test_bad_runtime_config_rejected(tmp_path):
    with pytest.raises(RuntimeConfigError):
        get_runtime(core_config(tmp_path), "nonexistent")
    with pytest.raises(RuntimeConfigError):
        get_runtime(core_config(tmp_path, runtimes={"x": {"argv": ["a"], "prompt": "carrier-pigeon"}}), "x")
    with pytest.raises(RuntimeConfigError):
        get_runtime(core_config(tmp_path, runtimes={"x": {"argv": ["a"], "output": "xml"}}), "x")


def test_builtin_alias_via_kind(tmp_path):
    cfg = core_config(tmp_path, runtimes={"fast-claude": {"kind": "claude", "binary": "nope-xyz"}})
    runtime = get_runtime(cfg, "fast-claude")
    assert runtime.name == "fast-claude" and runtime.binary == "claude"


def test_command_runtime_uses_the_executable_of_the_selected_template(tmp_path):
    tools = {}
    for name in ("readtool", "writetool"):
        script = tmp_path / f"{name}.py"
        script.write_text(f"print('VERDICT: PASS', '', {name!r}, sep=chr(10))\n", encoding="utf-8")
        tools[name] = str(make_shim(tmp_path / "bin", name, script))
    spec = {"argv_read_only": [tools["readtool"]], "argv_write": [tools["writetool"]]}
    runtime = get_runtime(core_config(tmp_path, runtimes={"split": spec}), "split")
    assert runtime.available()[0]
    logs = tmp_path / "logs"
    assert runtime.run("p", tmp_path, WRITE, None, None, 60, logs / "w.log").final_text.endswith("writetool")
    assert runtime.run("p", tmp_path, READ_ONLY, None, None, 60, logs / "r.log").final_text.endswith("readtool")
    missing = get_runtime(
        core_config(tmp_path, runtimes={"split": {**spec, "argv_write": [str(tmp_path / "no-such-tool")]}}), "split"
    )
    ok, detail = missing.available()
    assert not ok and "no-such-tool" in detail
    assert missing.run("p", tmp_path, WRITE, None, None, 60, logs / "m.log").exit_code == 127


def test_codex_carries_model_and_windows_sandbox_from_the_user_config(env, tmp_path, monkeypatch):
    from agent_factory.runtimes.codex import carried_settings

    home = tmp_path / "codex home"
    home.mkdir()
    (home / "config.toml").write_text(
        'model = "gpt-x"\nmodel_reasoning_effort = "high"\napproval_policy = "on-request"\n'
        '[mcp_servers.serena]\ncommand = "serena"\n[windows]\nsandbox = "elevated"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert carried_settings() == [
        "-c",
        'model="gpt-x"',
        "-c",
        'model_reasoning_effort="high"',
        "-c",
        'windows.sandbox="elevated"',
    ]
    setup, calls, work, log = env
    setup("codex").run(PROMPT, work, WRITE, None, None, 60, log)
    argv = calls()[0]["argv"]
    assert 'windows.sandbox="elevated"' in argv and "--ignore-user-config" in argv
    assert not any("serena" in a or "approval_policy=on-request" in a for a in argv)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "missing"))
    assert carried_settings() == []


def test_codex_implementer_can_commit_in_a_linked_worktree(env, tmp_path):
    import subprocess

    setup, calls, work, log = env
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    runtime = setup("codex", add_dirs=[str(tmp_path / "pkg cache")])
    runtime.run(PROMPT, work, WRITE, None, None, 60, log)
    argv = calls()[0]["argv"]
    added = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]
    assert Path(added[0]) == (work / ".git").resolve() and added[1] == str(tmp_path / "pkg cache")
    assert "sandbox_workspace_write.network_access=true" in argv
    runtime.run(PROMPT, work, READ_ONLY, None, None, 60, log)
    read_argv = calls()[1]["argv"]
    assert "--add-dir" not in read_argv and "sandbox_workspace_write.network_access=true" not in read_argv


def test_tool_commit_defaults_and_override(tmp_path):
    assert get_runtime(core_config(tmp_path), "codex").tool_commits is True
    assert get_runtime(core_config(tmp_path), "claude").tool_commits is False
    assert get_runtime(core_config(tmp_path, runtimes={"codex": {"commit": "agent"}}), "codex").tool_commits is False
    assert get_runtime(core_config(tmp_path, runtimes={"claude": {"commit": "tool"}}), "claude").tool_commits is True

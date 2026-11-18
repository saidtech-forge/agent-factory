# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The shared fixtures behave as documented (other owners build on them)."""

import shutil
import subprocess


def run(name, *args, stdin="", cwd=None):
    exe = shutil.which(name)
    assert exe, f"{name} shim not on PATH"
    proc = subprocess.run([exe, *args], input=stdin.encode(), capture_output=True, cwd=cwd)
    return proc.returncode, proc.stdout.decode(), proc.stderr.decode()


def test_forge_repo_layout(forge_repo):
    assert " " in str(forge_repo.root)
    assert forge_repo.git("rev-parse", "origin/main") == forge_repo.git("rev-parse", "HEAD")
    assert forge_repo.config().verify_commands == ["test -f README.md"]
    assert forge_repo.git("check-ignore", ".forge/state/forge.db")
    assert forge_repo.git("config", "user.email") == "forge@example.invalid"


def test_fake_gh_scripts_and_records(fake_gh, tmp_path):
    fake_gh.respond("pr", "view", stdout="general")
    fake_gh.respond("pr", "view", "7", stdout="specific", times=1)
    assert run("gh", "pr", "view", "7")[1] == "specific"
    assert run("gh", "pr", "view", "7")[1] == "general", "a used-up response falls back"
    code, out, err = run("gh", "repo", "delete")
    assert code == 1 and "no scripted response" in err
    fake_gh.respond("issue", "comment", exit_code=4, stderr="boom")
    code, _, err = run("gh", "issue", "comment", "1", "--body-file", "-", stdin="multi\nline")
    assert (code, err) == (4, "boom")
    calls = fake_gh.calls()
    assert [c["argv"][:2] for c in calls] == [["pr", "view"], ["pr", "view"], ["repo", "delete"], ["issue", "comment"]]
    assert calls[-1]["stdin"] == "multi\nline"


def test_fake_agent_scripts_and_records(fake_agent, tmp_path):
    agent = fake_agent("claude")
    workdir = tmp_path / "agent cwd"
    workdir.mkdir()
    out_file = tmp_path / "final message.txt"
    agent.queue("first answer", write_files={"src/new.py": "x = 1\n"}, output_arg="-o")
    agent.queue("later", exit_code=2, stderr="tired", repeat=True)
    code, out, _ = run("claude", "-p", "--model", "opus", "-o", str(out_file), stdin="the prompt", cwd=workdir)
    assert (code, out) == (0, "first answer")
    assert (workdir / "src" / "new.py").read_text() == "x = 1\n"
    assert out_file.read_text() == "first answer"
    assert run("claude", cwd=workdir)[0] == 2
    assert run("claude", cwd=workdir)[0] == 2, "the last response repeats when asked to"
    calls = agent.calls()
    assert calls[0]["argv"][:3] == ["-p", "--model", "opus"]
    assert calls[0]["stdin"] == "the prompt"
    assert calls[0]["cwd"].replace("\\", "/").lower() == workdir.as_posix().lower()
    other = fake_agent("codex")
    assert run("codex")[0] == 1 and other.calls()[0]["argv"] == []

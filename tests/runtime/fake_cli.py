# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Fake agent CLI for adapter tests. Behaviour comes from environment variables:

FAKE_AGENT_DIR     directory where each invocation is recorded as calls.jsonl (argv, cwd, stdin, env names, the files
                   under cwd outside .git, and the GIT_CONFIG_* and CLAUDE_* environment)
FAKE_AGENT_FLAVOR  claude | codex | hermes | opencode | plain  (output format to imitate)
FAKE_AGENT_REPLY   final message to return (default "VERDICT: PASS\n\nok")
FAKE_AGENT_MODE    reply | sleep | write | bad-then-good | fail
FAKE_AGENT_STDERR  what `fail` prints on stderr (default "boom")
FAKE_AGENT_SHELL   a shell command to run first in the working directory (an agent with a shell)

An argument `FAKE_AGENT_<X>=<value>` (through a runtime's `extra_args` or argv template) overrides the variable for
that one runtime: agents start from an empty environment, so a test cannot give each runtime its own variables.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

OVERRIDE = re.compile(r"FAKE_AGENT_[A-Z]+=")
settings = {**os.environ, **dict(a.split("=", 1) for a in sys.argv[1:] if OVERRIDE.match(a))}
argv = [a for a in sys.argv[1:] if not OVERRIDE.match(a)]
record_dir = Path(settings["FAKE_AGENT_DIR"])
record_dir.mkdir(parents=True, exist_ok=True)
flavor = settings.get("FAKE_AGENT_FLAVOR", "plain")
mode = settings.get("FAKE_AGENT_MODE", "reply")
reply = settings.get("FAKE_AGENT_REPLY", "VERDICT: PASS\n\nok").replace("\\n", "\n")


def option(name):
    return argv[argv.index(name) + 1] if name in argv else None


if "--version" in argv:
    print(os.environ.get("FAKE_AGENT_VERSION") or f"fake-{flavor} 9.9.9")
    sys.exit(0)

stdin_text = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read().decode("utf-8")
here = Path.cwd()
files = sorted(p.relative_to(here).as_posix() for p in here.rglob("*") if p.is_file() and ".git" not in p.parts)
record = {"argv": argv, "cwd": os.getcwd(), "stdin": stdin_text, "env_names": sorted(os.environ), "files": files}
record["git_config"] = {k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG_")}
record["claude_env"] = {k: v for k, v in os.environ.items() if k.startswith("CLAUDE_")}
lock = record_dir / "calls.lock"
while True:  # parallel seats append at once; Windows appends of large records are not atomic
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL)
        break
    except FileExistsError:
        time.sleep(0.02)
try:
    with (record_dir / "calls.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    calls = sum(1 for _ in (record_dir / "calls.jsonl").open(encoding="utf-8"))
finally:
    os.close(fd)
    os.unlink(lock)

if mode == "sleep":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    (record_dir / "grandchild.pid").write_text(str(child.pid), encoding="utf-8")
    time.sleep(120)
if mode == "fail":
    print(settings.get("FAKE_AGENT_STDERR", "boom"), file=sys.stderr)
    sys.exit(3)
if mode == "write":
    Path("pwned.txt").write_text("hi", encoding="utf-8")
if settings.get("FAKE_AGENT_SHELL"):
    subprocess.run(settings["FAKE_AGENT_SHELL"], shell=True, check=True)  # what an agent with a shell could run
if mode == "bad-then-good" and calls == 1:
    reply = "Sure! Here is my review: looks fine."

if flavor == "claude":
    print(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": reply,
                "total_cost_usd": 0.0123,
                "num_turns": 2,
                "usage": {
                    "input_tokens": 11,
                    "output_tokens": 22,
                    "cache_read_input_tokens": 33,
                    "cache_creation_input_tokens": 44,
                },
                "modelUsage": {"claude-test-model": {"inputTokens": 11}},
            }
        )
    )
elif flavor == "codex":
    out = option("-o")
    if out:
        Path(out).write_text(reply, encoding="utf-8")
    print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
    print(json.dumps({"type": "item.completed", "item": {"id": "i0", "type": "agent_message", "text": "draft"}}))
    print(
        json.dumps(
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 100,
                    "cached_input_tokens": 40,
                    "output_tokens": 7,
                    "reasoning_output_tokens": 3,
                },
            }
        )
    )
elif flavor == "hermes":
    usage_file = option("--usage-file")
    if usage_file:
        Path(usage_file).write_text(
            json.dumps(
                {
                    "input_tokens": 5,
                    "output_tokens": 6,
                    "cache_read_tokens": 1,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "estimated_cost_usd": 0.5,
                    "cost_status": "estimated",
                    "model": "hermes-model",
                    "provider": "p",
                    "failed": False,
                }
            ),
            encoding="utf-8",
        )
    sys.stdout.write(reply + "\n\nsession_id: local-abc123\n")
    print("session_id: local-abc123", file=sys.stderr)
elif flavor == "opencode":
    for event in (
        {"type": "step_start", "part": {"messageID": "m1"}},
        {"type": "text", "part": {"messageID": "m1", "text": "thinking out loud"}},
        {
            "type": "step_finish",
            "part": {
                "tokens": {"input": 10, "output": 2, "reasoning": 1, "cache": {"read": 4, "write": 0}},
                "cost": 0.25,
            },
        },
        {"type": "text", "part": {"messageID": "m2", "text": reply}},
        {
            "type": "step_finish",
            "part": {
                "tokens": {"input": 20, "output": 3, "reasoning": 0, "cache": {"read": 6, "write": 1}},
                "cost": 0.5,
            },
        },
    ):
        print(json.dumps(event))
else:
    sys.stdout.write(reply)

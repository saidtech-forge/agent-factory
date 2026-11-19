# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Fake agent used through the `command` runtime in orchestrator tests.

argv: <prompt_file> <cwd>. The role is read from the FORGE-ROLE line of the prompt. The scenario file named by
FORGE_FAKE_SCENARIO maps role -> list of steps; the n-th call of a role uses step n (the last step repeats).
A step is either an artifact string or an object with keys:
  text    artifact to print (default per role)
  commit  {"path": ..., "content": ...}: write and commit the file in cwd (implementer)
  write   path to write WITHOUT committing (read-only violation / dirty tree)
  edit    {"path": ..., "content": ...}: write the file WITHOUT committing (runtimes whose changes the tool commits)
  sleep   seconds to sleep before answering
Every call writes {role, start, end, cwd} to <scenario dir>/calls/<role>-<n>-<pid>.json.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULTS = {
    "triager": "VERDICT: ACCEPT risk=low surfaces=none\n\nScope accepted as written.",
    "planner": "VERDICT: PLANNED\n\nAC1: feature.txt contains good, proven by the verify command.",
    "implementer": "VERDICT: READY\n\nImplemented and committed.",
    "signer": "VERDICT: APPROVE\n\nAll criteria proven.",
}

prompt_file, cwd = Path(sys.argv[1]), Path(sys.argv[2])
prompt = prompt_file.read_text(encoding="utf-8")
role = re.search(r"^FORGE-ROLE: (\S+)", prompt, re.M).group(1)
tag = re.search(r"Commit message tag: \((.+)\)", prompt)
scenario_path = Path(os.environ["FORGE_FAKE_SCENARIO"])
scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
counter_path = scenario_path.with_name(f"count-{role}.txt")
lock_path = scenario_path.with_name(f"count-{role}.lock")
while True:
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL)
        break
    except FileExistsError:
        time.sleep(0.02)
try:
    count = int(counter_path.read_text()) if counter_path.exists() else 0
    counter_path.write_text(str(count + 1))
finally:
    os.close(fd)
    os.unlink(lock_path)

steps = scenario.get(role) or [DEFAULTS.get(role, "VERDICT: PASS\n\nLooks right.")]
step = steps[min(count, len(steps) - 1)]
if isinstance(step, str):
    step = {"text": step}
start = time.time()
if step.get("sleep"):
    time.sleep(float(step["sleep"]))
if step.get("edit"):
    (cwd / step["edit"]["path"]).parent.mkdir(parents=True, exist_ok=True)
    (cwd / step["edit"]["path"]).write_text(step["edit"]["content"] + chr(10), encoding="utf-8")
if step.get("write"):
    (cwd / step["write"]).write_text("unexpected\n", encoding="utf-8")
if step.get("commit"):
    target = cwd / step["commit"]["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(step["commit"]["content"].replace("{n}", str(count + 1)) + "\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(cwd), "add", "-A"], check=True)
    message = f"feat: update {step['commit']['path']} ({tag.group(1) if tag else 'no tag'})"
    subprocess.run(["git", "-C", str(cwd), "commit", "-q", "-m", message], check=True)
calls_dir = scenario_path.with_name("calls")
calls_dir.mkdir(exist_ok=True)
record = {"role": role, "start": start, "end": time.time(), "cwd": str(cwd)}
# One file per call: concurrent appends to a shared file are not atomic on Windows.
(calls_dir / f"{role}-{count}-{os.getpid()}.json").write_text(json.dumps(record), encoding="utf-8")
sys.stdout.write(step.get("text") or DEFAULTS.get(role, "VERDICT: PASS\n\nLooks right."))

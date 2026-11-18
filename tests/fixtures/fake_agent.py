# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Fake agent CLI used by tests. Invoked as: python fake_agent.py <state-dir> <agent args...>.

Records argv, stdin and cwd of every call in <state-dir>/calls/. Replies with the next queued response from
<state-dir>/responses/NNNN.json (each used once; the last one repeats when it sets "repeat": true):
  stdout, stderr, exit_code  - what to print and return
  sleep                      - seconds to sleep first (for timeout/stall tests)
  write_files                - {relative path: content} written under the working directory (simulates edits)
  output_arg                 - an argv flag; the stdout text is also written to the path that follows it
"""

import json
import os
import sys
import threading
import time
from pathlib import Path


def read_stdin():
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    box = []
    reader = threading.Thread(target=lambda: box.append(sys.stdin.buffer.read()), daemon=True)
    reader.start()
    reader.join(timeout=10)
    return box[0].decode("utf-8", errors="replace") if box else ""


def next_response(state):
    responses = sorted((state / "responses").glob("*.json"))
    for path in responses:
        if not path.with_suffix(".used").exists():
            path.with_suffix(".used").write_text("1")
            return json.loads(path.read_text(encoding="utf-8"))
    if responses:
        last = json.loads(responses[-1].read_text(encoding="utf-8"))
        if last.get("repeat"):
            return last
    return None


def main():
    state, args = Path(sys.argv[1]), sys.argv[2:]
    stdin = read_stdin()
    calls = state / "calls"
    calls.mkdir(parents=True, exist_ok=True)
    (calls / f"{time.time_ns():020d}-{os.getpid()}.json").write_text(
        json.dumps({"argv": args, "stdin": stdin, "cwd": os.getcwd()}), encoding="utf-8"
    )
    spec = next_response(state)
    if spec is None:
        sys.stderr.write("fake agent: no scripted response left\n")
        return 1
    if spec.get("sleep"):
        time.sleep(float(spec["sleep"]))
    for rel, content in (spec.get("write_files") or {}).items():
        target = Path.cwd() / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    flag = spec.get("output_arg")
    if flag and flag in args and args.index(flag) + 1 < len(args):
        Path(args[args.index(flag) + 1]).write_text(spec.get("stdout", ""), encoding="utf-8", newline="\n")
    sys.stdout.write(spec.get("stdout", ""))
    sys.stderr.write(spec.get("stderr", ""))
    return int(spec.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())

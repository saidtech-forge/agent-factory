# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Fake `gh` used by tests. Invoked as: python fake_gh.py <state-dir> <gh args...>.

Every call is recorded as one JSON file in <state-dir>/calls/ (argv, stdin, cwd). The reply comes from the
scripted responses in <state-dir>/responses/*.json: the most specific matching response wins (longest argv
prefix, then most `contains` tokens), ties go to the earliest file; a response with `times` is used at most that
many times, and `sleep` delays the reply by that many seconds. Without a match the fake exits 1, like gh does on
an unknown request.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path


def read_stdin(args):
    if "-" not in args:
        return ""
    box = []
    reader = threading.Thread(target=lambda: box.append(sys.stdin.buffer.read()), daemon=True)
    reader.start()
    reader.join(timeout=10)
    return box[0].decode("utf-8", errors="replace") if box else ""


def record(state, args, stdin):
    calls = state / "calls"
    calls.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns():020d}-{os.getpid()}.json"
    (calls / name).write_text(json.dumps({"argv": args, "stdin": stdin, "cwd": os.getcwd()}), encoding="utf-8")


def pick(state, args):
    best, best_key = None, None
    for path in sorted((state / "responses").glob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        prefix, contains = spec.get("match", []), spec.get("contains", [])
        if args[: len(prefix)] != prefix or not all(token in args for token in contains):
            continue
        used_file = path.with_suffix(".used")
        used = int(used_file.read_text()) if used_file.exists() else 0
        if spec.get("times") is not None and used >= spec["times"]:
            continue
        key = (len(prefix), len(contains))
        if best_key is None or key > best_key:
            best, best_key = (path, spec, used_file, used), key
    return best


def main():
    state, args = Path(sys.argv[1]), sys.argv[2:]
    stdin = read_stdin(args)
    record(state, args, stdin)
    chosen = pick(state, args)
    if chosen is None:
        sys.stderr.write(f"fake gh: no scripted response for: {' '.join(args)}\n")
        return 1
    path, spec, used_file, used = chosen
    used_file.write_text(str(used + 1))
    time.sleep(float(spec.get("sleep", 0)))
    sys.stdout.write(spec.get("stdout", ""))
    sys.stderr.write(spec.get("stderr", ""))
    return int(spec.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())

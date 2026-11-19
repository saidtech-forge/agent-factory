# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Stateful fake `gh` for orchestrator tests, driving the real core GitHub/land code.

State lives in the JSON file named by FAKE_GH_RT_STATE. PR heads are read from the real (bare) origin repository,
so landing compares against what was actually pushed. Scriptable keys:
  checks   list of check lists; each `pr checks` call (without --required) pops the first while more than one remain
  issues   open issues returned by `issue list`
Every call is recorded as one file in <state dir>/calls/ (parallel writers on Windows lose appended lines).
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ["FAKE_GH_RT_STATE"])


def load() -> dict:
    return json.loads(STATE.read_text(encoding="utf-8"))


def save(state: dict) -> None:
    tmp = STATE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, STATE)


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


def origin_head(branch: str) -> str:
    url = subprocess.run(["git", "config", "--get", "remote.origin.url"], capture_output=True, text=True).stdout.strip()
    out = subprocess.run(["git", "ls-remote", url, f"refs/heads/{branch}"], capture_output=True, text=True).stdout
    return out.split()[0] if out.strip() else ""


def main() -> int:
    argv = sys.argv[1:]
    stdin = sys.stdin.buffer.read().decode("utf-8") if "-" in argv else ""
    calls = STATE.parent / "gh-calls"
    calls.mkdir(exist_ok=True)
    (calls / f"{time.time_ns():020d}-{os.getpid()}.json").write_text(
        json.dumps({"argv": argv, "stdin": stdin}), encoding="utf-8"
    )
    lock = STATE.with_suffix(".lock")
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL)
            break
        except FileExistsError:
            time.sleep(0.02)
    try:
        state = load()
        code, out = handle(state, argv)
        save(state)
    finally:
        os.close(fd)
        os.unlink(lock)
    sys.stdout.write(out)
    return code


def handle(state: dict, argv: list[str]) -> tuple[int, str]:
    prs = state.setdefault("prs", {})
    if argv[:2] in (["issue", "comment"], ["issue", "edit"], ["pr", "edit"], ["pr", "ready"]):
        return 0, ""
    if argv[:2] == ["issue", "list"]:
        return 0, json.dumps(state.get("issues", []))
    if argv[:2] == ["pr", "list"]:
        head = opt(argv, "--head")
        found = [{"number": int(n)} for n, pr in prs.items() if pr["head"] == head and pr["state"] == "OPEN"]
        return 0, json.dumps(found)
    if argv[:2] == ["pr", "create"]:
        number = str(101 + len(prs))
        prs[number] = {"head": opt(argv, "--head"), "state": "OPEN", "draft": "--draft" in argv}
        return 0, f"https://github.com/o/r/pull/{number}\n"
    if argv[:2] == ["pr", "view"]:
        pr = prs[argv[2]]
        fields = opt(argv, "--json").split(",")
        data = {"state": pr["state"], "isDraft": pr["draft"], "headRefOid": origin_head(pr["head"])}
        return 0, json.dumps({k: data[k] for k in fields})
    if argv[:2] == ["pr", "checks"]:
        if "--required" in argv:
            return 0, "[]"
        queue = state.setdefault("checks", [[{"name": "test", "bucket": "pass", "state": "SUCCESS"}]])
        current = queue[0]
        if len(queue) > 1:
            queue.pop(0)
        return 0, json.dumps(current)
    if argv[:2] == ["api", "graphql"]:
        threads = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
        return 0, json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": threads}}}})
    if argv[:2] == ["pr", "merge"]:
        pr = prs[argv[2]]
        expected = opt(argv, "--match-head-commit")
        if expected != origin_head(pr["head"]):
            sys.stderr.write("head branch was modified\n")
            return 1, ""
        pr["state"] = "MERGED"
        return 0, ""
    if re.fullmatch(r"--version", " ".join(argv)):
        return 0, "gh version 0.0.0 (fake)\n"
    sys.stderr.write(f"fake gh: unsupported {argv}\n")
    return 1, ""


if __name__ == "__main__":
    sys.exit(main())

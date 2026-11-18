# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Fake `gh` for ops tests. State lives in the JSON file named by FAKE_GH_STATE; every call is appended to it."""

import json
import os
import sys


def main() -> int:
    path = os.environ["FAKE_GH_STATE"]
    with open(path, encoding="utf-8") as handle:
        state = json.load(handle)
    argv = sys.argv[1:]
    stdin = sys.stdin.read() if "-" in argv and "--body-file" in argv else None
    state.setdefault("calls", []).append({"argv": argv, "stdin": stdin})
    code = handle_call(state, argv, stdin)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    return code


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


def handle_call(state: dict, argv: list[str], stdin: str | None) -> int:
    joined = " ".join(argv)
    if any(joined.startswith(prefix) for prefix in state.get("fail", [])):
        print("fake gh: scripted failure", file=sys.stderr)
        return 1
    if argv[:1] == ["--version"]:
        print("gh version 9.9.9 (fake)")
        return 0
    if argv[:2] == ["auth", "status"]:
        if state.get("auth", True):
            print("Logged in to github.com account tester")
            return 0
        print("You are not logged into any GitHub hosts.", file=sys.stderr)
        return 1
    if argv[:2] == ["repo", "view"]:
        print(json.dumps({"nameWithOwner": "owner/repo", "viewerPermission": state.get("permission", "WRITE")}))
        return 0
    if argv[:2] == ["label", "list"]:
        print(json.dumps([{"name": label["name"]} for label in state.get("labels", [])]))
        return 0
    if argv[:2] == ["label", "create"]:
        name = argv[2]
        if any(label["name"] == name for label in state.setdefault("labels", [])):
            print(f"label {name} already exists", file=sys.stderr)
            return 1
        state["labels"].append({"name": name, "color": opt(argv, "--color"), "description": opt(argv, "--description")})
        return 0
    if argv[:2] == ["api", "--paginate"] and "repos/{owner}/{repo}/issues" in argv and "state=all" in argv:
        for issue in state.get("issues", []):
            if not issue.get("pull_request"):
                print(json.dumps({"number": issue["number"], "body": issue.get("body")}))
        return 0
    if argv[:2] == ["issue", "list"]:
        issues = state.get("issues", [])
        wanted_state = opt(argv, "--state") or "open"
        label = opt(argv, "--label")
        picked = [
            i
            for i in issues
            if (wanted_state == "all" or i.get("state", "open") == wanted_state)
            and (label is None or label in i.get("labels", []))
        ]
        print(json.dumps(picked))
        return 0
    if argv[:2] == ["issue", "create"]:
        issues = state.setdefault("issues", [])
        number = max([i["number"] for i in issues] + [0]) + 1
        body = stdin if opt(argv, "--body-file") == "-" else opt(argv, "--body")
        issues.append(
            {
                "number": number,
                "title": opt(argv, "--title"),
                "body": body,
                "labels": [opt(argv, "--label")],
                "state": "open",
            }
        )
        print(f"https://github.com/owner/repo/issues/{number}")
        return 0
    print(f"fake gh: unsupported call {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

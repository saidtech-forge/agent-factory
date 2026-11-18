# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Render release notes from conventional-commit subjects.

Usage: changelog.py [--head REF] [--since REF]

Without --since, the range starts at the newest ``v*`` tag reachable from the
parent of --head (or at the root commit when there is none). Output is Markdown
on stdout.
"""

from __future__ import annotations

import argparse
import re
import subprocess  # nosec B404 - fixed git argv, no shell
import sys

SECTIONS = [
    ("feat", "Features"),
    ("fix", "Bug fixes"),
    ("perf", "Performance"),
    ("refactor", "Refactoring"),
    ("docs", "Documentation"),
    ("test", "Tests"),
    ("build", "Build"),
    ("ci", "Continuous integration"),
    ("chore", "Maintenance"),
    ("revert", "Reverts"),
    ("style", "Style"),
]
SUBJECT = re.compile(r"^(?P<types>[a-z]+(?:\+[a-z]+)*)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?: (?P<text>.+)$")
FIELD, RECORD = "\x1f", "\x1e"


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=False)  # nosec B603 B607
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def previous_tag(head: str) -> str | None:
    try:
        return git("describe", "--tags", "--abbrev=0", "--match", "v*", f"{head}^").strip() or None
    except RuntimeError:
        return None


def commits(since: str | None, head: str) -> list[tuple[str, str, str]]:
    rev = f"{since}..{head}" if since else head
    raw = git("log", "--no-merges", f"--format=%h{FIELD}%s{FIELD}%b{RECORD}", rev)
    entries = []
    for record in raw.split(RECORD):
        record = record.strip("\n")
        if record:
            sha, subject, body = (record.split(FIELD) + ["", ""])[:3]
            entries.append((sha, subject.strip(), body))
    return entries


def render(entries: list[tuple[str, str, str]], since: str | None, head: str) -> str:
    grouped: dict[str, list[str]] = {key: [] for key, _ in SECTIONS}
    breaking: list[str] = []
    other: list[str] = []
    for sha, subject, body in entries:
        match = SUBJECT.match(subject)
        if not match:
            other.append(f"- {subject} ({sha})")
            continue
        scope = f"**{match['scope']}:** " if match["scope"] else ""
        line = f"- {scope}{match['text']} ({sha})"
        if match["bang"] or "BREAKING CHANGE" in body:
            breaking.append(line)
        primary = match["types"].split("+")[0]
        grouped.get(primary, other).append(line)

    title = f"Changes since {since}" if since else "Changes"
    out = [f"## {title}", ""]
    if breaking:
        out += ["### Breaking changes", "", *breaking, ""]
    for key, heading in SECTIONS:
        if grouped[key]:
            out += [f"### {heading}", "", *grouped[key], ""]
    if other:
        out += ["### Other", "", *other, ""]
    if not entries:
        out += [f"No commits between {since or 'the root'} and {head}.", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--since")
    args = parser.parse_args(argv)
    since = args.since or previous_tag(args.head)
    sys.stdout.write(render(commits(since, args.head), since, args.head))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

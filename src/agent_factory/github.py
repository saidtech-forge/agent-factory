# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""GitHub operations through the `gh` CLI (binary overridable with the FORGE_GH environment variable).

Multi-line text (bodies, comments) is always passed on stdin, never as an argument.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_factory.gitops import gh_env

if TYPE_CHECKING:
    from agent_factory.config import Config
    from agent_factory.state import Ticket

WATCH_INTERVAL_S = 10
REVIEW_REQUEST_MARKER = "<!-- forge:review-request head={head} -->"

_THREADS_QUERY = (
    "query($owner: String!, $name: String!, $number: Int!, $cursor: String) {"
    " repository(owner: $owner, name: $name) { pullRequest(number: $number) {"
    " reviewThreads(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { isResolved } }"
    " } } }"
)


class GitHubError(Exception):
    def __init__(self, args: list[str], returncode: int, output: str) -> None:
        super().__init__(f"gh {' '.join(args)} failed ({returncode}): {output.strip()[:2000]}")
        self.gh_args = args
        self.returncode = returncode
        self.output = output


def gh_binary() -> str:
    configured = os.environ.get("FORGE_GH", "").strip() or "gh"
    if Path(configured).is_file():
        return configured
    found = shutil.which(configured)
    if not found:
        raise GitHubError([], 127, f"GitHub CLI {configured!r} not found (set FORGE_GH or install gh)")
    return found


def json_values(text: str) -> list[Any]:
    """Decode concatenated JSON documents (as printed by `gh api --paginate`), flattening top-level arrays."""
    decoder = json.JSONDecoder()
    values: list[Any] = []
    index, text = 0, text.strip()
    while index < len(text):
        value, index = decoder.raw_decode(text, index)
        values.extend(value if isinstance(value, list) else [value])
        while index < len(text) and text[index].isspace():
            index += 1
    return values


def _login_key(login: str) -> str:
    return login.lower().removesuffix("[bot]")


# A bot conversation comment only counts as a clean review when it says so explicitly; a comment that merely
# names the head (e.g. "could not review abc1234: rate limited") stays pending.
_CLEAN_VERDICT = re.compile(
    r"(didn'?t|did not) find any (major )?issues|no (major |blocking )?(issues|findings)( were)? found"
    r"|no major issues|\blgtm\b",
    re.IGNORECASE,
)
_BOT_STATE = re.compile(r"<!--\s*codex-review-state:v1\s+(\{.*?\})\s*-->", re.DOTALL)


def _bot_state(body: str) -> dict | None:
    """The machine-readable code-review state some bots embed in their summary comment, if present."""
    match = _BOT_STATE.search(body)
    if not match:
        return None
    try:
        state = json.loads(match.group(1)).get("code_review")
    except (json.JSONDecodeError, AttributeError):
        return None
    return state if isinstance(state, dict) else None


class GitHub:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def run(self, *args: str, stdin: str | None = None, ok_codes: tuple[int, ...] = (0,)) -> str:
        # Bytes I/O: text mode would turn "\n" in bodies into "\r\n" on Windows.
        proc = subprocess.run(
            [gh_binary(), *args],
            cwd=self.cfg.project_root,
            input=stdin.encode("utf-8") if stdin is not None else None,
            capture_output=True,
            timeout=300,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            env=gh_env(),
        )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        if proc.returncode not in ok_codes:
            raise GitHubError(list(args), proc.returncode, stdout + proc.stderr.decode("utf-8", errors="replace"))
        return stdout

    def run_json(self, *args: str) -> Any:
        out = self.run(*args)
        return json.loads(out) if out.strip() else None

    def api_list(self, endpoint: str) -> list[Any]:
        return json_values(self.run("api", "--paginate", endpoint))

    # -- issues and labels ------------------------------------------------------------------------------------

    def open_issues(self, label: str) -> list[dict]:
        return (
            self.run_json(
                "issue",
                "list",
                "--state",
                "open",
                "--label",
                label,
                "--limit",
                "1000",
                "--json",
                "number,title,body,url,author,labels",
            )
            or []
        )

    def comment(self, issue: int, body: str) -> None:
        self.run("issue", "comment", str(issue), "--body-file", "-", stdin=body)

    def ensure_labels(self, names: list[str]) -> None:
        existing = {
            item["name"].lower() for item in self.run_json("label", "list", "--limit", "1000", "--json", "name") or []
        }
        for name in names:
            if name.lower() not in existing:
                self.run("label", "create", name)

    def add_label(self, issue: int, label: str) -> None:
        self.run("issue", "edit", str(issue), "--add-label", label)

    def remove_label(self, issue: int, label: str) -> None:
        self.run("issue", "edit", str(issue), "--remove-label", label)

    # -- pull requests ----------------------------------------------------------------------------------------

    def ensure_draft_pr(self, ticket: Ticket, title: str, body: str) -> int:
        """Return the ticket's PR number, creating a draft PR or refreshing the title/body of an existing one."""
        number = ticket.pr
        if number is None:
            found = self.run_json("pr", "list", "--head", ticket.branch, "--state", "open", "--json", "number")
            number = found[0]["number"] if found else None
        if number is not None:
            self.run("pr", "edit", str(number), "--title", title, "--body-file", "-", stdin=body)
            return int(number)
        out = self.run(
            "pr",
            "create",
            "--draft",
            "--base",
            self.cfg.base_branch,
            "--head",
            ticket.branch,
            "--title",
            title,
            "--body-file",
            "-",
            stdin=body,
        )
        match = re.search(r"/pull/(\d+)", out)
        if not match:
            raise GitHubError(["pr", "create"], 0, f"could not find a PR URL in output: {out}")
        return int(match.group(1))

    def mark_ready(self, pr: int) -> None:
        self.run("pr", "ready", str(pr))

    def pr_info(self, pr: int) -> dict:
        """{"state": OPEN|CLOSED|MERGED, "isDraft": bool, "headRefOid": sha}."""
        return self.run_json("pr", "view", str(pr), "--json", "state,isDraft,headRefOid")

    def pr_head(self, pr: int) -> str:
        return self.run_json("pr", "view", str(pr), "--json", "headRefOid")["headRefOid"]

    def checks(self, pr: int) -> dict:
        """Aggregate check state. Mode `required` falls back to all checks when the PR has no required checks.
        No checks at all counts as pending: CI may not have started, and unproven work never merges."""
        mode = self.cfg.required_checks
        if mode == "none":
            return {"state": "success", "failing": []}
        items = self._check_items(pr, required=True) if mode == "required" else None
        if not items:
            items = self._check_items(pr, required=False)
        if not items:
            return {"state": "pending", "failing": []}
        failing = sorted({item["name"] for item in items if item.get("bucket") in ("fail", "cancel")})
        if failing:
            return {"state": "failure", "failing": failing}
        if any(item.get("bucket") not in ("pass", "skipping") for item in items):
            return {"state": "pending", "failing": []}
        return {"state": "success", "failing": []}

    def watch_checks(self, pr: int, timeout_s: float) -> bool:
        """Block until the PR's checks finish (`gh pr checks --watch`) or `timeout_s` passes; True when gh returned
        in time. Only a wake-up: the caller decides from a fresh `checks()` query. The watch covers the checks
        `checks()` judges: the required ones in mode `required` (all of them when the PR has none), else all."""
        argv = [gh_binary(), "pr", "checks", str(pr), "--watch", "--interval", str(WATCH_INTERVAL_S)]
        if self.cfg.required_checks == "required" and self._check_items(pr, required=True):
            argv.append("--required")
        # no pipes: a killed .cmd shim would leave its child holding them open until it exits
        try:
            proc = subprocess.Popen(
                argv,
                cwd=self.cfg.project_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=gh_env(),
            )
        except OSError:
            return False
        try:
            proc.wait(timeout=timeout_s)
            return True
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
            proc.kill()
            proc.wait()
            return False

    def _check_items(self, pr: int, required: bool) -> list[dict]:
        args = ["pr", "checks", str(pr), "--json", "name,bucket,state"] + (["--required"] if required else [])
        # gh exits 8 while checks are pending and 1 when some fail or none are reported; the JSON decides.
        out = self.run(*args, ok_codes=(0, 1, 8))
        try:
            return json.loads(out) if out.strip() else []
        except json.JSONDecodeError as exc:
            raise GitHubError(args, 1, out) from exc

    def unresolved_threads(self, pr: int) -> int:
        unresolved, cursor = 0, None
        while True:
            args = [
                "api",
                "graphql",
                "-f",
                f"query={_THREADS_QUERY}",
                "-F",
                "owner={owner}",
                "-F",
                "name={repo}",
                "-F",
                f"number={pr}",
            ]
            if cursor:
                args += ["-f", f"cursor={cursor}"]
            data = self.run_json(*args)
            threads = data["data"]["repository"]["pullRequest"]["reviewThreads"]
            unresolved += sum(1 for node in threads["nodes"] if not node["isResolved"])
            if not threads["pageInfo"]["hasNextPage"]:
                return unresolved
            cursor = threads["pageInfo"]["endCursor"]

    # -- external review bot ----------------------------------------------------------------------------------

    def _is_bot(self, user: dict | None) -> bool:
        bot = self.cfg.review_bot
        return bool(bot and user and _login_key(user.get("login", "")) == _login_key(bot["login"]))

    def request_review_bot(self, pr: int, head: str) -> None:
        """Ask the review bot for a review of `head`, at most once per head (tracked by a hidden marker)."""
        if not self.cfg.review_bot:
            return
        marker = REVIEW_REQUEST_MARKER.format(head=head)
        comments = self.api_list(f"repos/{{owner}}/{{repo}}/issues/{pr}/comments")
        if any(marker in (item.get("body") or "") for item in comments):
            return
        self.run("pr", "comment", str(pr), "--body-file", "-", stdin=f"{self.cfg.review_bot['request']}\n\n{marker}\n")

    def review_bot_verdict(self, pr: int, head: str) -> str:
        """ "clean" | "findings" | "pending" for the bot's review of exactly `head`.

        A bot review whose commit is `head` decides: CHANGES_REQUESTED or any inline comment in it means
        findings, otherwise clean. Without such a review, the bot's conversation comments decide: an embedded
        `codex-review-state` for `head` reports clean/findings directly, and a comment naming the head SHA counts
        as clean only with an explicit clean verdict. Anything else (including reviews of older heads) is pending.
        """
        if not self.cfg.review_bot:
            return "clean"
        reviews = [
            r
            for r in self.api_list(f"repos/{{owner}}/{{repo}}/pulls/{pr}/reviews")
            if self._is_bot(r.get("user")) and r.get("commit_id") == head
        ]
        if reviews:
            if any(r.get("state") == "CHANGES_REQUESTED" for r in reviews):
                return "findings"
            review_ids = {r.get("id") for r in reviews}
            comments = self.api_list(f"repos/{{owner}}/{{repo}}/pulls/{pr}/comments")
            if any(c.get("pull_request_review_id") in review_ids and self._is_bot(c.get("user")) for c in comments):
                return "findings"
            return "clean"
        short = head[:7].lower()
        verdict = "pending"
        for item in self.api_list(f"repos/{{owner}}/{{repo}}/issues/{pr}/comments"):
            if not self._is_bot(item.get("user")):
                continue
            body = item.get("body") or ""
            state = _bot_state(body)
            if state is not None:
                if (state.get("commit_sha") or "").lower() == head.lower() and state.get("status") == "completed":
                    if state.get("has_unresolved_findings") is True:
                        return "findings"
                    if state.get("has_unresolved_findings") is False:
                        verdict = "clean"
                continue
            lowered = body.lower()
            if short in lowered and "forge:review-request" not in lowered and _CLEAN_VERDICT.search(body):
                verdict = "clean"
        return verdict

    def merge(self, pr: int, head: str) -> None:
        """Normal merge commit, only if the PR head is still `head`. Never uses admin override or auto-merge."""
        self.run("pr", "merge", str(pr), "--merge", "--match-head-commit", head)

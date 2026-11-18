# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import dataclasses
import json

import pytest

from agent_factory.config import load_config
from agent_factory.github import REVIEW_REQUEST_MARKER, GitHub, GitHubError, gh_binary, json_values
from agent_factory.state import Ticket

HEAD = "a" * 40
OLD = "b" * 40
BOT = {"login": "chatgpt-codex-connector[bot]", "request": "@codex review"}


@pytest.fixture
def cfg(tmp_path):
    root = tmp_path / "gh project"
    (root / ".forge").mkdir(parents=True)
    (root / ".forge" / "config.toml").write_text("", encoding="utf-8")
    return load_config(root)


@pytest.fixture
def gh(cfg, fake_gh):
    return GitHub(cfg)


def with_bot(cfg, **changes):
    return GitHub(dataclasses.replace(cfg, review_bot=BOT, **changes))


def ticket(cfg, pr=None) -> Ticket:
    return Ticket(
        id="T1",
        source="adhoc",
        source_ref="1",
        title="t",
        phase="land",
        phase_entered_at="",
        cycle=1,
        max_cycles=3,
        risk=None,
        surfaces=[],
        pr=pr,
        head_sha=None,
        branch="forge/T1",
        worktree=cfg.project_root / ".forge" / "state" / "worktrees" / "T1",
        next_check_at=None,
        note=None,
    )


def test_binary_override(fake_gh, monkeypatch, tmp_path):
    assert gh_binary() == str(fake_gh.shim)
    monkeypatch.setenv("FORGE_GH", "definitely-not-a-real-gh")
    with pytest.raises(GitHubError, match="not found"):
        gh_binary()


def test_json_values_handles_paginated_output():
    assert json_values('[{"a":1}][{"a":2}]\n[]') == [{"a": 1}, {"a": 2}]
    assert json_values('{"x":1}\n{"x":2}') == [{"x": 1}, {"x": 2}]
    assert json_values("") == []


def test_calls_run_in_the_project_and_errors_raise(gh, fake_gh, cfg):
    with pytest.raises(GitHubError) as info:
        gh.mark_ready(5)
    assert info.value.returncode == 1 and "no scripted response" in info.value.output
    call = fake_gh.calls()[-1]
    assert call["argv"] == ["pr", "ready", "5"]
    assert call["cwd"].replace("\\", "/").lower() == cfg.project_root.as_posix().lower()


def test_issues_labels_and_comments(gh, fake_gh):
    fake_gh.respond(
        "issue",
        "list",
        json_data=[{"number": 3, "title": "Do it", "body": "b", "url": "u", "author": {"login": "me"}, "labels": []}],
    )
    issues = gh.open_issues("forge")
    assert issues[0]["number"] == 3
    assert fake_gh.calls("issue", "list")[0]["argv"][-6:] == [
        "--label",
        "forge",
        "--limit",
        "1000",
        "--json",
        "number,title,body,url,author,labels",
    ]

    fake_gh.respond("issue", "comment")
    gh.comment(3, "line one\nline two & <more>")
    call = fake_gh.calls("issue", "comment")[0]
    assert call["argv"] == ["issue", "comment", "3", "--body-file", "-"]
    assert call["stdin"] == "line one\nline two & <more>"

    fake_gh.respond("label", "list", json_data=[{"name": "forge"}])
    fake_gh.respond("label", "create")
    gh.ensure_labels(["Forge", "forge:blocked"])
    assert [c["argv"] for c in fake_gh.calls("label", "create")] == [["label", "create", "forge:blocked"]]

    fake_gh.respond("issue", "edit")
    gh.add_label(3, "forge")
    gh.remove_label(3, "forge")
    assert [c["argv"][3:] for c in fake_gh.calls("issue", "edit")] == [
        ["--add-label", "forge"],
        ["--remove-label", "forge"],
    ]


def test_ensure_draft_pr_creates_once_then_edits(gh, fake_gh, cfg):
    fake_gh.respond("pr", "list", json_data=[])
    fake_gh.respond("pr", "create", stdout="https://github.com/o/r/pull/42\n")
    assert gh.ensure_draft_pr(ticket(cfg), "feat: demo (T1)", "body\nmore") == 42
    create = fake_gh.calls("pr", "create")[0]
    assert create["argv"] == [
        "pr",
        "create",
        "--draft",
        "--base",
        "main",
        "--head",
        "forge/T1",
        "--title",
        "feat: demo (T1)",
        "--body-file",
        "-",
    ]
    assert create["stdin"] == "body\nmore"

    fake_gh.respond("pr", "edit")
    assert gh.ensure_draft_pr(ticket(cfg, pr=42), "feat: demo v2 (T1)", "new body") == 42
    edit = fake_gh.calls("pr", "edit")[0]
    assert edit["argv"][:3] == ["pr", "edit", "42"] and edit["stdin"] == "new body"
    assert len(fake_gh.calls("pr", "create")) == 1


def test_ensure_draft_pr_adopts_an_existing_pr_for_the_branch(gh, fake_gh, cfg):
    fake_gh.respond("pr", "list", json_data=[{"number": 9}])
    fake_gh.respond("pr", "edit")
    assert gh.ensure_draft_pr(ticket(cfg), "t", "b") == 9
    assert not fake_gh.calls("pr", "create")


def test_pr_info_head_and_ready(gh, fake_gh):
    fake_gh.respond(
        "pr",
        "view",
        json_data={"state": "OPEN", "isDraft": True, "headRefOid": HEAD},
        contains=("state,isDraft,headRefOid",),
    )
    fake_gh.respond("pr", "view", json_data={"headRefOid": HEAD}, contains=("headRefOid",))
    fake_gh.respond("pr", "ready")
    assert gh.pr_info(4) == {"state": "OPEN", "isDraft": True, "headRefOid": HEAD}
    assert gh.pr_head(4) == HEAD
    gh.mark_ready(4)
    assert fake_gh.calls("pr", "ready")[0]["argv"] == ["pr", "ready", "4"]


@pytest.mark.parametrize(
    ("required", "all_checks", "expected"),
    [
        ([{"name": "test", "bucket": "pass"}], None, {"state": "success", "failing": []}),
        (
            [{"name": "test", "bucket": "pass"}, {"name": "lint", "bucket": "pending"}],
            None,
            {"state": "pending", "failing": []},
        ),
        (
            [
                {"name": "test", "bucket": "fail"},
                {"name": "lint", "bucket": "pending"},
                {"name": "sec", "bucket": "cancel"},
            ],
            None,
            {"state": "failure", "failing": ["sec", "test"]},
        ),
        (
            [{"name": "test", "bucket": "pass"}, {"name": "docs", "bucket": "skipping"}],
            None,
            {"state": "success", "failing": []},
        ),
        ([], [{"name": "optional", "bucket": "fail"}], {"state": "failure", "failing": ["optional"]}),
        ([], [], {"state": "pending", "failing": []}),
    ],
)
def test_checks_required_mode(gh, fake_gh, required, all_checks, expected):
    fake_gh.respond("pr", "checks", json_data=required, contains=("--required",), exit_code=0 if required else 1)
    if all_checks is not None:
        if all_checks:
            fake_gh.respond("pr", "checks", json_data=all_checks, exit_code=1)
        else:
            fake_gh.respond("pr", "checks", stderr="no checks reported on the 'forge/T1' branch", exit_code=1)
    assert gh.checks(7) == expected


def test_checks_pending_exit_code_is_not_an_error(gh, fake_gh):
    fake_gh.respond("pr", "checks", json_data=[{"name": "t", "bucket": "pending"}], exit_code=8)
    assert gh.checks(7)["state"] == "pending"


def test_checks_all_and_none_modes(cfg, fake_gh):
    fake_gh.respond("pr", "checks", json_data=[{"name": "required-one", "bucket": "pass"}], contains=("--required",))
    fake_gh.respond(
        "pr", "checks", json_data=[{"name": "required-one", "bucket": "pass"}, {"name": "flaky", "bucket": "fail"}]
    )
    assert GitHub(dataclasses.replace(cfg, required_checks="all")).checks(1) == {
        "state": "failure",
        "failing": ["flaky"],
    }
    calls_before = len(fake_gh.calls())
    assert GitHub(dataclasses.replace(cfg, required_checks="none")).checks(1) == {"state": "success", "failing": []}
    assert len(fake_gh.calls()) == calls_before


def test_checks_garbage_output_raises(gh, fake_gh):
    fake_gh.respond("pr", "checks", stdout="not json")
    with pytest.raises(GitHubError):
        gh.checks(1)


def thread_page(resolved: list[bool], cursor: str | None):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
                        "nodes": [{"isResolved": flag} for flag in resolved],
                    }
                }
            }
        }
    }


def test_unresolved_threads_paginates(gh, fake_gh):
    fake_gh.respond("api", "graphql", json_data=thread_page([True, False], "CUR1"), times=1)
    fake_gh.respond("api", "graphql", json_data=thread_page([False, False, True], None), contains=("cursor=CUR1",))
    assert gh.unresolved_threads(12) == 3
    first, second = fake_gh.calls("api", "graphql")
    assert "owner={owner}" in first["argv"] and "name={repo}" in first["argv"] and "number=12" in first["argv"]
    assert not any(arg.startswith("cursor=") for arg in first["argv"])
    assert "cursor=CUR1" in second["argv"]
    assert all("\n" not in arg for arg in first["argv"]), "argv must survive Windows .cmd shims"


def test_review_bot_is_requested_once_per_head(cfg, fake_gh):
    gh = with_bot(cfg)
    comments_endpoint = "repos/{owner}/{repo}/issues/5/comments"
    fake_gh.respond(
        "api", "--paginate", comments_endpoint, json_data=[{"body": "hello", "user": {"login": "me"}}], times=1
    )
    fake_gh.respond("pr", "comment")
    gh.request_review_bot(5, HEAD)
    posted = fake_gh.calls("pr", "comment")
    assert len(posted) == 1
    assert posted[0]["argv"] == ["pr", "comment", "5", "--body-file", "-"]
    assert posted[0]["stdin"].startswith("@codex review\n")
    assert REVIEW_REQUEST_MARKER.format(head=HEAD) in posted[0]["stdin"]

    fake_gh.respond(
        "api", "--paginate", comments_endpoint, json_data=[{"body": posted[0]["stdin"], "user": {"login": "forge"}}]
    )
    gh.request_review_bot(5, HEAD)
    assert len(fake_gh.calls("pr", "comment")) == 1
    gh.request_review_bot(5, OLD)
    assert len(fake_gh.calls("pr", "comment")) == 2


def test_review_bot_disabled_is_a_no_op(gh, fake_gh):
    gh.request_review_bot(5, HEAD)
    assert gh.review_bot_verdict(5, HEAD) == "clean"
    assert fake_gh.calls() == []


def bot_user(login="chatgpt-codex-connector"):
    return {"login": login}


def bot_state_comment(sha, unresolved, status="completed"):
    state = {
        "code_review": {
            "commit_sha": sha,
            "has_any_findings": unresolved,
            "has_unresolved_findings": unresolved,
            "status": status,
        },
        "security_review": {"commit_sha": None},
    }
    return f"<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 {json.dumps(state)} -->\nSummary"


@pytest.mark.parametrize(
    ("reviews", "review_comments", "issue_comments", "expected"),
    [
        ([], [], [], "pending"),
        ([{"id": 1, "user": bot_user(), "commit_id": OLD, "state": "COMMENTED"}], [], [], "pending"),
        ([{"id": 1, "user": bot_user("someone"), "commit_id": HEAD, "state": "APPROVED"}], [], [], "pending"),
        ([{"id": 1, "user": bot_user(), "commit_id": HEAD, "state": "COMMENTED"}], [], [], "clean"),
        (
            [{"id": 1, "user": bot_user("ChatGPT-Codex-Connector[bot]"), "commit_id": HEAD, "state": "APPROVED"}],
            [],
            [],
            "clean",
        ),
        ([{"id": 1, "user": bot_user(), "commit_id": HEAD, "state": "CHANGES_REQUESTED"}], [], [], "findings"),
        (
            [{"id": 1, "user": bot_user(), "commit_id": HEAD, "state": "COMMENTED"}],
            [{"pull_request_review_id": 1, "user": bot_user(), "body": "P1: bug"}],
            [],
            "findings",
        ),
        (
            [{"id": 1, "user": bot_user(), "commit_id": HEAD, "state": "COMMENTED"}],
            [{"pull_request_review_id": 77, "user": bot_user(), "body": "old finding"}],
            [],
            "clean",
        ),
        ([], [], [{"user": bot_user(), "body": f"Reviewed {HEAD[:10]}: no major issues."}], "clean"),
        ([], [], [{"user": bot_user(), "body": f"Reviewed {OLD[:10]}: no major issues."}], "pending"),
        ([], [], [{"user": bot_user("intruder"), "body": f"Reviewed {HEAD[:10]}"}], "pending"),
        ([], [], [{"user": bot_user(), "body": f"Could not review {HEAD[:7]}: rate limit exceeded"}], "pending"),
        (
            [],
            [],
            [{"user": bot_user(), "body": "Didn't find any major issues.\n\n**Reviewed commit:** `" + HEAD[:10] + "`"}],
            "clean",
        ),
        ([], [], [{"user": bot_user(), "body": bot_state_comment(HEAD, False)}], "clean"),
        ([], [], [{"user": bot_user(), "body": bot_state_comment(HEAD, True)}], "findings"),
        ([], [], [{"user": bot_user(), "body": bot_state_comment(OLD, False)}], "pending"),
        ([], [], [{"user": bot_user(), "body": bot_state_comment(HEAD, False, status="in_progress")}], "pending"),
    ],
)
def test_review_bot_verdict(cfg, fake_gh, reviews, review_comments, issue_comments, expected):
    gh = with_bot(cfg)
    fake_gh.respond("api", "--paginate", "repos/{owner}/{repo}/pulls/5/reviews", stdout=json.dumps(reviews))
    fake_gh.respond("api", "--paginate", "repos/{owner}/{repo}/pulls/5/comments", json_data=review_comments)
    fake_gh.respond("api", "--paginate", "repos/{owner}/{repo}/issues/5/comments", json_data=issue_comments)
    assert gh.review_bot_verdict(5, HEAD) == expected


def test_merge_uses_merge_commit_and_matches_head(gh, fake_gh):
    fake_gh.respond("pr", "merge")
    gh.merge(8, HEAD)
    (call,) = fake_gh.calls("pr", "merge")
    assert call["argv"] == ["pr", "merge", "8", "--merge", "--match-head-commit", HEAD]
    assert "--admin" not in call["argv"] and "--auto" not in call["argv"]

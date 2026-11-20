# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import dataclasses
import time
from datetime import timedelta

import pytest

from agent_factory.github import GitHub
from agent_factory.gitops import ensure_worktree, push_branch
from agent_factory.land import poll_delay, try_land
from agent_factory.state import from_iso, to_iso, utcnow

PR = 11
BOT = {"login": "chatgpt-codex-connector[bot]", "request": "@codex review"}
TO_LAND = ["plan", "implement", "verify", "review", "signoff", "land"]


class Landing:
    def __init__(self, repo, fake_gh, store, cfg):
        self.repo, self.fake_gh, self.store, self.cfg = repo, fake_gh, store, cfg
        ticket = store.create_ticket("adhoc", "land-me", "Land me", "body")
        for phase in TO_LAND:
            store.move(ticket.id, phase)
        self.path = ensure_worktree(cfg, ticket)
        repo.write("feature.txt", "feature\n", cwd=self.path)
        self.head = repo.commit("feat: feature (T1)", cwd=self.path)
        push_branch(cfg, ticket)
        self.ticket = store.update(ticket.id, pr=PR, head_sha=self.head)

    def pr_view(self, state="OPEN", draft=True, head=None, times=None):
        self.fake_gh.respond(
            "pr",
            "view",
            str(PR),
            contains=("state,isDraft,headRefOid",),
            times=times,
            json_data={"state": state, "isDraft": draft, "headRefOid": head or self.head},
        )

    def checks(self, items, times=None):
        self.fake_gh.respond("pr", "checks", str(PR), json_data=items, times=times)

    def threads(self, unresolved=0):
        self.fake_gh.respond(
            "api",
            "graphql",
            json_data={
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [{"isResolved": False}] * unresolved + [{"isResolved": True}],
                            }
                        }
                    }
                }
            },
        )

    def green(self, **pr_view):
        self.pr_view(times=1, **pr_view)
        self.pr_view(state="MERGED", draft=False, head=pr_view.get("head"))
        self.checks([{"name": "test", "bucket": "pass"}])
        self.threads(0)
        self.fake_gh.respond("pr", "ready")
        self.fake_gh.respond("pr", "merge")

    def bot(self, reviews=(), issue_comments=()):
        self.fake_gh.respond(
            "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{PR}/comments", json_data=list(issue_comments)
        )
        self.fake_gh.respond("pr", "comment")
        self.fake_gh.respond(
            "api", "--paginate", f"repos/{{owner}}/{{repo}}/pulls/{PR}/reviews", json_data=list(reviews)
        )
        self.fake_gh.respond("api", "--paginate", f"repos/{{owner}}/{{repo}}/pulls/{PR}/comments", json_data=[])

    def land(self, cfg=None, minutes_in_land: float | None = None):
        cfg = cfg or self.cfg
        current = self.store.get(self.ticket.id)
        now = None
        if minutes_in_land is not None:
            now = from_iso(current.phase_entered_at) + timedelta(minutes=minutes_in_land)
        return try_land(cfg, self.store, GitHub(cfg), current, now=now)

    @property
    def current(self):
        return self.store.get(self.ticket.id)

    def land_md(self):
        return (self.store.artifact_dir(self.ticket.id) / "land.md").read_text(encoding="utf-8")


@pytest.fixture
def landing(forge_repo, fake_gh):
    store = forge_repo.store(max_cycles=3)
    yield Landing(forge_repo, fake_gh, store, forge_repo.config())
    store.close()


def test_all_conditions_hold_merges_with_match_head_commit(landing):
    landing.green()
    assert landing.land() == "landed"
    (merge,) = landing.fake_gh.calls("pr", "merge")
    assert merge["argv"] == ["pr", "merge", str(PR), "--merge", "--match-head-commit", landing.head]
    assert landing.fake_gh.calls("pr", "ready"), "a draft PR is marked ready before merging"
    assert landing.current.phase == "landed"
    assert landing.land_md().startswith("VERDICT: LANDED\n")
    assert not landing.path.exists(), "the worktree is cleaned up after landing"
    verify_events = landing.store.events(landing.ticket.id, "land-verify")
    assert verify_events[-1]["data"] == {"head": landing.head, "ok": True, "report": "verify-1-sync.md"}


def test_leftover_worktree_files_are_reported_as_a_warning(landing, monkeypatch):
    from agent_factory import land

    monkeypatch.setattr(land, "remove_worktree", lambda cfg, ticket: ["wt/.pytest_cache/x"])
    landing.green()
    assert landing.land() == "landed"
    (event,) = landing.store.events(landing.ticket.id, "worktree.leftover")
    assert event["data"]["level"] == "WARN" and event["data"]["paths"] == ["wt/.pytest_cache/x"]


def test_manual_landing_marks_ready_and_hands_over(landing):
    landing.green()
    cfg = dataclasses.replace(landing.cfg, land_auto=False)
    assert landing.land(cfg) == "needs-owner"
    assert landing.fake_gh.calls("pr", "ready") and not landing.fake_gh.calls("pr", "merge")
    ticket = landing.current
    assert (ticket.phase, ticket.resume_phase) == ("needs-owner", "land")
    assert landing.land_md().startswith("VERDICT: READY\n")

    landing.fake_gh.reset()
    landing.pr_view(state="MERGED")
    landing.store.move(ticket.id, "land", "owner merged")
    assert landing.land(cfg) == "landed"
    assert not landing.fake_gh.calls("pr", "merge")


def test_pending_checks_wait_with_next_check_at(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pending"}])
    landing.threads(0)
    assert landing.land(minutes_in_land=10) == "wait"
    ticket = landing.current
    assert ticket.phase == "land"
    expected = from_iso(ticket.phase_entered_at) + timedelta(minutes=10, seconds=30)  # first re-check: 30 s
    assert ticket.next_check_at == to_iso(expected)
    assert "checks are pending" in ticket.note
    assert landing.land_md().startswith("VERDICT: WAIT\n")
    assert not landing.fake_gh.calls("pr", "merge")


def test_next_check_never_passes_the_wait_deadline(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pending"}])
    landing.threads(0)
    assert landing.land(minutes_in_land=59.8) == "wait"  # 12 s left, less than the first 30 s delay
    ticket = landing.current
    assert ticket.next_check_at == to_iso(from_iso(ticket.phase_entered_at) + timedelta(minutes=60))


def test_wait_timeout_escalates_to_owner(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pending"}])
    landing.threads(0)
    assert landing.land(minutes_in_land=61) == "needs-owner"
    ticket = landing.current
    assert (ticket.phase, ticket.resume_phase) == ("needs-owner", "land")
    assert "still waiting after 60 minutes" in ticket.note
    assert landing.land_md().startswith("VERDICT: ESCALATE\n")


def test_failing_checks_go_back_to_implement(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "fail"}, {"name": "lint", "bucket": "pass"}])
    landing.threads(0)
    assert landing.land() == "back-to-implement"
    ticket = landing.current
    assert (ticket.phase, ticket.cycle) == ("implement", 2)
    assert "failing checks: test" in ticket.note
    assert landing.land_md().startswith("VERDICT: BACK-TO-IMPLEMENT\n")


def test_failing_checks_at_the_cycle_limit_escalate(landing):
    landing.store.update(landing.ticket.id, max_cycles=1)
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "fail"}])
    landing.threads(0)
    assert landing.land() == "needs-owner"
    ticket = landing.current
    assert (ticket.phase, ticket.resume_phase) == ("needs-owner", "implement")
    assert "cycle limit reached" in ticket.note


def test_unresolved_threads_wait(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.threads(2)
    assert landing.land() == "wait"
    assert "2 unresolved review thread(s)" in landing.current.note


def test_review_bot_pending_requests_once_and_waits(landing):
    cfg = dataclasses.replace(landing.cfg, review_bot=BOT)
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.threads(0)
    landing.bot()
    assert landing.land(cfg) == "wait"
    (request,) = landing.fake_gh.calls("pr", "comment")
    assert request["stdin"].startswith("@codex review") and landing.head in request["stdin"]
    assert "waiting for chatgpt-codex-connector[bot]" in landing.current.note


def test_review_bot_findings_go_back_to_implement(landing):
    cfg = dataclasses.replace(landing.cfg, review_bot=BOT)
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.threads(0)
    landing.bot(
        reviews=[
            {
                "id": 1,
                "user": {"login": "chatgpt-codex-connector[bot]"},
                "commit_id": landing.head,
                "state": "CHANGES_REQUESTED",
            }
        ]
    )
    assert landing.land(cfg) == "back-to-implement"
    assert "reported findings" in landing.current.note


def test_review_bot_clean_on_current_head_lands(landing):
    cfg = dataclasses.replace(landing.cfg, review_bot=BOT)
    landing.green()
    landing.bot(
        reviews=[
            {
                "id": 1,
                "user": {"login": "chatgpt-codex-connector[bot]"},
                "commit_id": landing.head,
                "state": "COMMENTED",
            }
        ]
    )
    assert landing.land(cfg) == "landed"


def test_merge_conflict_with_base_goes_back_to_implement(landing):
    landing.repo.commit_on_origin("feature.txt", "someone else's version\n", "feat: clash")
    landing.pr_view()
    assert landing.land() == "back-to-implement"
    assert "conflicts" in landing.current.note
    assert landing.repo.git("status", "--porcelain", cwd=landing.path) == ""
    assert landing.repo.git("rev-parse", "HEAD", cwd=landing.path) == landing.head


def test_verify_failure_after_sync_goes_back_to_implement(landing):
    landing.repo.commit_on_origin(
        ".forge/config.toml", '[verify]\ncommands = ["test -f REQUIRED.txt"]\n', "chore: stricter checks"
    )
    landing.pr_view()
    assert landing.land() == "back-to-implement"
    assert "verify failed after syncing" in landing.current.note
    report = landing.store.artifact_dir(landing.ticket.id) / "verify-1-sync.md"
    assert report.read_text(encoding="utf-8").startswith("VERDICT: FAIL")


def test_sync_pushes_the_new_head_waits_then_lands(landing):
    landing.repo.commit_on_origin("other.txt", "upstream\n", "feat: upstream work")
    landing.pr_view(times=1)
    assert landing.land() == "wait"
    merged = landing.repo.git("rev-parse", "HEAD", cwd=landing.path)
    assert merged != landing.head
    assert landing.repo.git("rev-parse", "refs/heads/forge/T1", cwd=landing.repo.origin) == merged
    assert landing.current.head_sha == merged
    assert "waiting for checks on the new head" in landing.current.note

    landing.green(head=merged)
    assert landing.land() == "landed"
    assert landing.fake_gh.calls("pr", "merge")[0]["argv"][-1] == merged
    assert len(landing.store.events(landing.ticket.id, "land-verify")) == 1, "verify is not repeated for a head"


def test_queued_merge_waits_until_the_pr_is_merged(landing):
    landing.pr_view(times=2)
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.threads(0)
    landing.fake_gh.respond("pr", "ready")
    landing.fake_gh.respond("pr", "merge")
    assert landing.land() == "wait"
    assert landing.current.phase == "land" and "merge queue" in landing.current.note

    landing.pr_view(state="MERGED")
    assert landing.land() == "landed"
    assert len(landing.fake_gh.calls("pr", "merge")) == 1


def test_already_merged_pr_lands_without_merging(landing):
    landing.pr_view(state="MERGED")
    assert landing.land() == "landed"
    assert not landing.fake_gh.calls("pr", "merge")


def test_closed_pr_escalates(landing):
    landing.pr_view(state="CLOSED")
    assert landing.land() == "needs-owner"
    assert "PR #11 is closed" in landing.current.note


def test_missing_pr_escalates(landing):
    landing.store.update(landing.ticket.id, pr=None)
    assert landing.land() == "needs-owner"
    assert "no pull request" in landing.current.note


def test_unreadable_pr_waits(landing):
    landing.fake_gh.respond("pr", "view", stderr="HTTP 502", exit_code=1)
    assert landing.land() == "wait"
    assert "could not read the pull request" in landing.current.note


def test_merge_rejected_because_head_moved_waits(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.threads(0)
    landing.fake_gh.respond("pr", "ready")
    landing.fake_gh.respond("pr", "merge", stderr="head branch was modified", exit_code=1)
    landing.fake_gh.respond("pr", "view", str(PR), contains=("headRefOid",), json_data={"headRefOid": "f" * 40})
    assert landing.land() == "wait"
    assert landing.current.phase == "land"


def test_merge_rejected_for_other_reasons_escalates(landing):
    landing.pr_view(draft=False)
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.threads(0)
    landing.fake_gh.respond("pr", "merge", stderr="Base branch policy prohibits the merge", exit_code=1)
    landing.fake_gh.respond("pr", "view", str(PR), contains=("headRefOid",), json_data={"headRefOid": landing.head})
    assert landing.land() == "needs-owner"
    assert "merge failed" in landing.current.note
    assert not landing.fake_gh.calls("pr", "ready"), "a non-draft PR is not re-marked ready"


def test_try_land_requires_the_land_phase(landing):
    landing.store.move(landing.ticket.id, "needs-owner")
    with pytest.raises(ValueError):
        landing.land()


def test_cached_verify_does_not_cover_edits_made_while_waiting(landing):
    landing.pr_view(times=1)
    landing.checks([{"name": "test", "bucket": "pending"}], times=1)
    landing.threads(0)
    assert landing.land() == "wait"
    landing.repo.write("feature.txt", "edited while waiting\n", cwd=landing.path)
    landing.store.update(landing.ticket.id, next_check_at=None)
    landing.green()
    assert landing.land() == "back-to-implement"
    assert not landing.fake_gh.calls("pr", "merge")
    assert "verify failed after syncing" in landing.current.note


# ---------------------------------------------------------------- adaptive landing check (context economy P1.6)


def _pending(landing):
    landing.pr_view()
    landing.checks([{"name": "test", "bucket": "pending"}])
    landing.threads(0)


def _delays(landing, minutes, cfg=None):
    """Land once at each minute mark; the seconds from each check to the next_check_at it scheduled."""
    out = []
    for minute in minutes:
        assert landing.land(cfg, minutes_in_land=minute) == "wait"
        ticket = landing.current
        out.append((from_iso(ticket.next_check_at) - from_iso(ticket.phase_entered_at)).total_seconds() - minute * 60)
    return out


def test_poll_delay_doubles_from_30_seconds_to_a_5_minute_cap(landing):
    assert [poll_delay(landing.cfg, n).total_seconds() for n in range(7)] == [30, 60, 120, 240, 300, 300, 300]


def test_repeated_waits_on_one_head_back_off_exponentially(landing):
    _pending(landing)
    assert _delays(landing, [1, 2, 4, 7, 12, 18]) == [30, 60, 120, 240, 300, 300]
    events = landing.store.events(landing.ticket.id, "land")
    assert [e["data"]["next_check_s"] for e in events] == [30, 60, 120, 240, 300, 300]


def test_the_backoff_is_configurable(landing):
    _pending(landing)
    cfg = dataclasses.replace(landing.cfg, land_poll_seconds=5, land_poll_max_seconds=20)
    assert _delays(landing, [1, 2, 3, 4], cfg) == [5, 10, 20, 20]


def test_a_new_head_restarts_the_backoff(landing):
    _pending(landing)
    assert _delays(landing, [1, 2]) == [30, 60]
    landing.repo.write("feature.txt", "feature v2\n", cwd=landing.path)
    landing.repo.commit("fix: second head (T1)", cwd=landing.path)  # the PR still reports the old head: forge pushes
    assert _delays(landing, [3]) == [30]
    assert "pushed" in landing.current.note


def test_a_new_entry_into_land_restarts_the_backoff(landing):
    _pending(landing)
    assert _delays(landing, [1, 2]) == [30, 60]
    landing.store.move(landing.ticket.id, "needs-owner", "paused")
    landing.store.move(landing.ticket.id, "land", "owner resumed")
    assert _delays(landing, [1]) == [30]


def test_watch_wakes_on_finished_checks_and_lands_without_waiting(landing):
    landing.pr_view(times=1)
    landing.pr_view(state="MERGED", draft=False)
    landing.checks([{"name": "test", "bucket": "pending"}], times=1)
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.fake_gh.respond("pr", "checks", str(PR), "--watch")
    landing.threads(0)
    landing.fake_gh.respond("pr", "ready")
    landing.fake_gh.respond("pr", "merge")
    cfg = dataclasses.replace(landing.cfg, land_watch_seconds=120)
    assert landing.land(cfg) == "landed"
    (watch,) = landing.fake_gh.calls("pr", "checks", str(PR), "--watch")
    # required_checks = "required" and the PR has required checks: the watch covers exactly those
    assert watch["argv"] == ["pr", "checks", str(PR), "--watch", "--interval", "10", "--required"]
    (event,) = landing.store.events(landing.ticket.id, "land.watch")
    assert event["data"]["finished"] is True and event["data"]["head"] == landing.head


def test_the_watch_covers_all_checks_when_the_policy_is_all(landing):
    _pending(landing)
    landing.fake_gh.respond("pr", "checks", str(PR), "--watch")
    cfg = dataclasses.replace(landing.cfg, land_watch_seconds=60, required_checks="all")
    assert landing.land(cfg) == "wait"
    (watch,) = landing.fake_gh.calls("pr", "checks", str(PR), "--watch")
    assert "--required" not in watch["argv"]


def test_a_watch_that_outlasts_watch_seconds_is_stopped_and_the_ticket_waits(landing):
    _pending(landing)
    landing.fake_gh.respond("pr", "checks", str(PR), "--watch", sleep=20)
    cfg = dataclasses.replace(landing.cfg, land_watch_seconds=1)
    assert landing.land(cfg) == "wait"  # real clock: sync, verify and the watch all take time
    ended = utcnow()
    (event,) = landing.store.events(landing.ticket.id, "land.watch")
    assert event["data"] == {"head": landing.head, "seconds": 1, "finished": False}
    # the next check counts from when the WAIT was decided, not from the start of the landing check
    assert from_iso(landing.current.next_check_at) >= ended + timedelta(seconds=28)


def test_watch_checks_kills_gh_after_the_timeout(landing):
    landing.fake_gh.respond("pr", "checks", str(PR), "--watch", sleep=30)
    started = time.monotonic()
    assert GitHub(dataclasses.replace(landing.cfg, required_checks="all")).watch_checks(PR, 1) is False
    assert time.monotonic() - started < 20, "gh is killed after the timeout, not waited for"


def test_checks_are_queried_again_after_a_watch_that_timed_out(landing):
    landing.pr_view(times=1)
    landing.pr_view(state="MERGED", draft=False)
    landing.checks([{"name": "test", "bucket": "pending"}], times=2)  # the first query and the watch's probe
    landing.checks([{"name": "test", "bucket": "pass"}])
    landing.fake_gh.respond("pr", "checks", str(PR), "--watch", sleep=20)
    landing.threads(0)
    landing.fake_gh.respond("pr", "ready")
    landing.fake_gh.respond("pr", "merge")
    assert landing.land(dataclasses.replace(landing.cfg, land_watch_seconds=1)) == "landed"
    assert landing.store.last_event(landing.ticket.id, "land.watch")["data"]["finished"] is False


def test_watch_is_off_by_default_and_never_runs_past_the_wait_deadline(landing):
    _pending(landing)
    assert landing.land(minutes_in_land=1) == "wait"
    cfg = dataclasses.replace(landing.cfg, land_watch_seconds=600)
    assert landing.land(cfg, minutes_in_land=59.99) == "wait"  # 0.6 s left: below one second, no watch
    assert not landing.fake_gh.calls("pr", "checks", str(PR), "--watch")


def test_land_poll_settings_are_validated(tmp_path):
    from agent_factory.config import ConfigError, parse_config

    cfg = parse_config(tmp_path, "[land]\npoll_seconds = 10\npoll_max_seconds = 90\nwatch_seconds = 120\n")
    assert (cfg.land_poll_seconds, cfg.land_poll_max_seconds, cfg.land_watch_seconds) == (10, 90, 120)
    with pytest.raises(ConfigError, match="poll_max_seconds must be >= land.poll_seconds"):
        parse_config(tmp_path, "[land]\npoll_seconds = 60\npoll_max_seconds = 30\n")
    with pytest.raises(ConfigError, match="poll_seconds must be >= 1"):
        parse_config(tmp_path, "[land]\npoll_seconds = 0\n")

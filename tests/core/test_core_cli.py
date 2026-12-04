# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import json
import subprocess
import sys
import types

import pytest

from agent_factory import FEATURES, __version__, cli
from agent_factory.cli import main
from agent_factory.gitops import ensure_worktree, push_branch
from agent_factory.state import Store


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "cli project"
    (root / ".forge").mkdir(parents=True)
    (root / ".forge" / "config.toml").write_text("[defaults]\nmax_cycles = 3\n", encoding="utf-8")
    return root


def forge(project, *args):
    return main(["--project", str(project), *args])


def make_ticket(project, phases=(), ref="r1"):
    with Store(project) as store:
        ticket = store.create_ticket("adhoc", ref, f"Ticket {ref}", "body")
        for phase in phases:
            store.move(ticket.id, phase)
        return store.get(ticket.id)


def load(project, ticket_id):
    with Store(project) as store:
        return store.get(ticket_id)


def test_version(capsys):
    assert main(["version"]) == 0
    expected = f"forge (agent-factory) {__version__}\nfeatures: {','.join(FEATURES)}"
    assert capsys.readouterr().out.strip() == expected
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == expected and "E-1" in FEATURES


def test_module_entry_point(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "agent_factory", "version"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0
    assert __version__ in proc.stdout


def test_no_command_prints_help(capsys):
    assert main([]) == 2
    assert "usage: forge" in capsys.readouterr().out


def test_status_text_and_json(project, capsys):
    assert forge(project, "status") == 0
    assert "No tickets." in capsys.readouterr().out
    make_ticket(project, ["plan"], ref="a")
    make_ticket(project, [], ref="b")
    assert forge(project, "status") == 0
    out = capsys.readouterr().out
    assert "T1" in out and "plan" in out and "Ticket b" in out and "plan: 1, triage: 1" in out
    assert forge(project, "status", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert [t["id"] for t in data["tickets"]] == ["T1", "T2"]
    assert data["counts"] == {"plan": 1, "triage": 1}
    assert data["run_lock"] is None
    assert data["tickets"][0]["worktree"].endswith("T1")
    assert "E-2" in data["features"], "callers check E-2 (controlled settings sources) at run time"


def test_status_finds_the_project_from_a_subdirectory(project, monkeypatch, capsys):
    make_ticket(project)
    nested = project / "src" / "deep"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    assert main(["status", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["tickets"]) == 1


def test_show(project, capsys):
    ticket = make_ticket(project, ["plan"])
    with Store(project) as store:
        attempt = store.start_attempt(ticket.id, "planner", "claude", "opus")
        store.finish_attempt(attempt, 0, "ok", None)
    assert forge(project, "show", "1") == 0
    out = capsys.readouterr().out
    assert "source.md" in out and "planner via claude/opus" in out and "move" in out
    assert forge(project, "show", "T1", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ticket"]["phase"] == "plan"
    assert data["artifacts"] == ["source.md"]
    assert [e["kind"] for e in data["events"]][:2] == ["created", "move"]
    assert forge(project, "show", "T9") == 1
    assert "unknown ticket" in capsys.readouterr().err


def test_answer(project, capsys):
    ticket = make_ticket(project, ["needs-input"])
    assert forge(project, "answer", ticket.id, "Use the blue button\n```rm -rf```") == 0
    assert load(project, ticket.id).phase == "triage"
    answer = (project / ".forge" / "state" / "tickets" / "T1" / "answer-1.md").read_text(encoding="utf-8")
    assert answer.startswith("VERDICT: ANSWER\n") and "````text\nUse the blue button" in answer
    assert forge(project, "answer", ticket.id, "again") == 1
    assert "only accepted in needs-input" in capsys.readouterr().err


def test_feedback_starts_a_new_cycle(project, capsys):
    ticket = make_ticket(project, ["plan", "implement", "verify", "review", "signoff", "land"])
    assert forge(project, "feedback", ticket.id, "Rename the flag") == 0
    after = load(project, ticket.id)
    assert (after.phase, after.cycle) == ("implement", 2)
    folder = project / ".forge" / "state" / "tickets" / "T1"
    assert (folder / "feedback-1.md").read_text(encoding="utf-8").startswith("VERDICT: FEEDBACK\n")
    assert "feedback-1.md" in after.note
    assert forge(project, "feedback", ticket.id, "too early") == 1, "not while implementing"
    early = make_ticket(project, [], ref="early")
    assert forge(project, "feedback", early.id, "x") == 1
    assert "feedback starts a new implement cycle" in capsys.readouterr().err


def test_feedback_after_the_cycle_limit_grants_a_cycle(project):
    ticket = make_ticket(project, ["plan", "implement", "verify", "implement", "verify", "implement", "verify"])
    with Store(project) as store:
        assert store.move(ticket.id, "implement").phase == "needs-owner"
    assert forge(project, "feedback", ticket.id, "try another approach") == 0
    after = load(project, ticket.id)
    assert (after.phase, after.cycle, after.max_cycles) == ("implement", 4, 4)
    assert forge(project, "feedback", ticket.id, "x") == 1
    with Store(project) as store:
        store.move(ticket.id, "verify")
    assert forge(project, "feedback", ticket.id, "second note") == 0
    assert (project / ".forge" / "state" / "tickets" / "T1" / "feedback-2.md").exists()


def test_decline_warns_about_undeletable_worktree_files(project, capsys, monkeypatch):
    from agent_factory import gitops

    ticket = make_ticket(project, ["plan"])
    ticket.worktree.mkdir(parents=True)
    monkeypatch.setattr(gitops, "remove_worktree", lambda cfg, t: [str(t.worktree / "locked.bin")])
    assert forge(project, "decline", ticket.id, "out of scope") == 0
    assert "path(s) left under" in capsys.readouterr().err
    with Store(project) as store:
        (event,) = store.events(ticket.id, "worktree.leftover")
    assert event["data"]["level"] == "WARN" and event["data"]["count"] == 1


def test_decline(project, capsys):
    ticket = make_ticket(project, ["plan"])
    assert forge(project, "decline", ticket.id, "out of scope") == 0
    after = load(project, ticket.id)
    assert after.phase == "declined" and "out of scope" in after.note
    assert forge(project, "decline", ticket.id, "again") == 1
    assert "not allowed" in capsys.readouterr().err


def test_retry_resumes_where_it_stopped(project, capsys):
    ticket = make_ticket(project, ["plan", "needs-owner"])
    assert forge(project, "retry", ticket.id) == 0
    assert load(project, ticket.id).phase == "plan"
    assert forge(project, "retry", ticket.id) == 1
    assert "retry applies to needs-owner" in capsys.readouterr().err

    blocked = make_ticket(project, ["plan", "implement", "needs-owner"], ref="blocked")
    assert forge(project, "retry", blocked.id) == 0
    assert (load(project, blocked.id).phase, load(project, blocked.id).cycle) == ("implement", 1)


def test_retry_after_the_cycle_limit_grants_one_more_cycle(project):
    ticket = make_ticket(project, ["plan", "implement", "verify", "implement", "verify", "implement", "verify"])
    with Store(project) as store:
        store.move(ticket.id, "implement")
    assert forge(project, "retry", ticket.id) == 0
    after = load(project, ticket.id)
    assert (after.phase, after.cycle, after.max_cycles) == ("implement", 4, 4)


def test_land_command(forge_repo, fake_gh, capsys):
    cfg = forge_repo.config()
    with forge_repo.store() as store:
        ticket = store.create_ticket("adhoc", "x", "Ship it", "body")
        for phase in ("plan", "implement", "verify", "review", "signoff", "land"):
            store.move(ticket.id, phase)
        path = ensure_worktree(cfg, ticket)
        forge_repo.write("ship.txt", "ship\n", cwd=path)
        head = forge_repo.commit("feat: ship (T1)", cwd=path)
        push_branch(cfg, ticket)
        store.update(ticket.id, pr=5)
        store.move(ticket.id, "needs-owner", "waiting for a human")
    fake_gh.respond("pr", "view", json_data={"state": "OPEN", "isDraft": False, "headRefOid": head}, times=1)
    fake_gh.respond("pr", "view", json_data={"state": "MERGED", "isDraft": False, "headRefOid": head})
    fake_gh.respond("pr", "checks", json_data=[{"name": "ci", "bucket": "pass"}])
    fake_gh.respond(
        "api",
        "graphql",
        json_data={
            "data": {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
                    }
                }
            }
        },
    )
    fake_gh.respond("pr", "merge")
    assert forge(forge_repo.root, "land", "T1") == 0
    assert "T1: landed" in capsys.readouterr().out
    assert fake_gh.calls("pr", "merge")[0]["argv"][-1] == head
    assert forge(forge_repo.root, "land", "T1") == 1


def test_land_command_rejects_other_phases_and_bad_config(project, capsys):
    make_ticket(project, ["plan"])
    assert forge(project, "land", "T1") == 1
    (project / ".forge" / "config.toml").write_text("[land]\nauto = 3\n", encoding="utf-8")
    assert forge(project, "land", "T1") == 2
    assert "configuration error" in capsys.readouterr().err


def test_other_modules_register_their_commands(monkeypatch, capsys):
    plugin = types.ModuleType("agent_factory.doctor")

    def register(subparsers):
        parser = subparsers.add_parser("doctor")
        parser.set_defaults(func=lambda args: print(f"doctor at {args.project_root}") or 5)

    plugin.register = register
    monkeypatch.setitem(sys.modules, "agent_factory.doctor", plugin)
    assert main(["doctor"]) == 5
    assert "doctor at" in capsys.readouterr().out
    assert cli._optional_module("does_not_exist") is None


def test_commands_refuse_to_run_outside_a_project(tmp_path, capsys):
    assert main(["--project", str(tmp_path), "status"]) == 2
    assert "not a forge project" in capsys.readouterr().err
    assert not (tmp_path / ".forge").exists()

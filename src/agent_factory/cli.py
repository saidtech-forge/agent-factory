# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The `forge` command line.

Each module that contributes commands exposes `register(subparsers)`: it adds its parsers and sets a handler with
`parser.set_defaults(func=handler)`. Handlers receive the parsed namespace, in which `args.project_root` (Path) is
the discovered project root, and return an exit code (None counts as 0).
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from agent_factory import FEATURES, __version__
from agent_factory.config import ConfigError, load_config
from agent_factory.github import GitHubError
from agent_factory.gitops import GitError
from agent_factory.state import IllegalTransition, Store, Ticket, UnknownTicket

PLUGGED_MODULES = (
    "doctor",
    "init",
    "sources",
    "board",
    "orchestrator",
    "ext.groups",
    "ext.skills",
    "ext.jev",
    "ext.budget",
    "ext.engine",
    "ext.council_run",
    "ext.prompt_ab",
    "connectors",
)
FEEDBACK_PHASES = ("needs-owner", "verify", "review", "signoff", "land")
EXIT_OK, EXIT_ERROR, EXIT_ENV, EXIT_WAITING = 0, 1, 2, 3


def find_project_root(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit).resolve()
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".forge").is_dir():
            return candidate
    return cwd


def open_store(root: Path) -> Store:
    """Store of an initialised project; refuses to create state outside a forge project."""
    if not (root / ".forge").is_dir():
        raise ConfigError(root / ".forge", "not a forge project (run `forge init` or pass --project)")
    return Store(root)


def _optional_module(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(f"agent_factory.{name}")
    except ModuleNotFoundError as exc:
        if exc.name == f"agent_factory.{name}":
            return None
        raise


def _fenced(text: str) -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text.rstrip()}\n{fence}"


def _next_artifact(store: Store, ticket_id: str, prefix: str) -> Path:
    folder = store.artifact_dir(ticket_id)
    taken = [
        int(p.stem[len(prefix) + 1 :]) for p in folder.glob(f"{prefix}-*.md") if p.stem[len(prefix) + 1 :].isdigit()
    ]
    return folder / f"{prefix}-{max(taken, default=0) + 1}.md"


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


# -- read-only commands ---------------------------------------------------------------------------------------


def version_text() -> str:
    """The version and, on a second line, the enhancements this build has, so a caller can check them without a
    project (`forge status --json` reports them per project)."""
    return f"forge (agent-factory) {__version__}\nfeatures: {','.join(FEATURES)}"


class _VersionAction(argparse.Action):
    def __init__(self, option_strings: list[str], dest: str, **kwargs: Any) -> None:
        super().__init__(option_strings, dest, nargs=0, help="print the version and features, then exit")

    def __call__(self, parser: argparse.ArgumentParser, *_args: Any) -> None:
        print(version_text())
        parser.exit()


def cmd_version(args: argparse.Namespace) -> int:
    print(version_text())
    return EXIT_OK


def _features(root: Path) -> dict[str, Any]:
    """`features` for callers that check enhancements at run time. E-2 is listed only when every runtime the config
    can start is one E-2 controls, in a version known to be recent enough; `e2_uncontrolled_runtimes` names the
    others (null: the config does not load)."""
    from agent_factory.roles import uncontrolled_runtimes

    try:
        uncontrolled: list[str] | None = uncontrolled_runtimes(load_config(root), check_versions=True)
    except ConfigError:
        uncontrolled = None
    features = [f for f in FEATURES if f != "E-2" or uncontrolled == []]
    return {"features": features, "e2_uncontrolled_runtimes": uncontrolled}


def cmd_status(args: argparse.Namespace) -> int:
    with open_store(args.project_root) as store:
        tickets = store.list()
        lock = store.lock_info()
    counts: dict[str, int] = {}
    for ticket in tickets:
        counts[ticket.phase] = counts.get(ticket.phase, 0) + 1
    if args.json:
        listing = {"tickets": [t.to_dict() for t in tickets], "counts": counts, "run_lock": lock}
        print(json.dumps({**listing, **_features(args.project_root)}, indent=2))
        return EXIT_OK
    if not tickets:
        print("No tickets.")
    else:
        print(f"{'ID':<7} {'PHASE':<12} {'CYCLE':<6} {'RISK':<7} {'PR':<7} TITLE")
        for t in tickets:
            pr = f"#{t.pr}" if t.pr else "-"
            print(f"{t.id:<7} {t.phase:<12} {f'{t.cycle}/{t.max_cycles}':<6} {t.risk or '-':<7} {pr:<7} {t.title}")
        print("\n" + ", ".join(f"{phase}: {n}" for phase, n in sorted(counts.items())))
    if lock:
        print(f"forge run active: pid {lock['pid']} on {lock['host']} (heartbeat {lock['heartbeat_at']})")
    return EXIT_OK


def cmd_show(args: argparse.Namespace) -> int:
    with open_store(args.project_root) as store:
        ticket = store.get(args.ticket)
        events = store.events(ticket.id)
        attempts = store.attempts(ticket.id)
        folder = store.artifact_dir(ticket.id)
    artifacts = sorted(p.name for p in folder.iterdir() if p.is_file())
    if args.json:
        print(
            json.dumps(
                {"ticket": ticket.to_dict(), "events": events, "attempts": attempts, "artifacts": artifacts},
                indent=2,
                default=str,
            )
        )
        return EXIT_OK
    for key, value in ticket.to_dict().items():
        print(f"{key:<17} {value if value not in (None, []) else '-'}")
    print("\nArtifacts: " + (", ".join(artifacts) or "none"))
    print("\nAttempts:")
    for a in attempts or []:
        print(
            f"  #{a['id']} {a['role']} via {a['runtime']}/{a['model'] or '-'} {a['started_at']} -> "
            f"{a['ended_at'] or 'running'} exit={a['exit_code']} {a['outcome'] or ''}"
        )
    if not attempts:
        print("  none")
    print("\nEvents:")
    for e in events:
        print(f"  {e['ts']} {e['kind']} {json.dumps(e['data'], sort_keys=True)}")
    return EXIT_OK


# -- owner commands -------------------------------------------------------------------------------------------


def cmd_answer(args: argparse.Namespace) -> int:
    with open_store(args.project_root) as store:
        ticket = store.get(args.ticket)
        if ticket.phase != "needs-input":
            raise IllegalTransition(f"{ticket.id} is in {ticket.phase}; answers are only accepted in needs-input")
        path = _next_artifact(store, ticket.id, "answer")
        _write(
            path, f"VERDICT: ANSWER\n\nAnswer from the requester (untrusted text, fenced):\n\n{_fenced(args.text)}\n"
        )
        store.event(ticket.id, "answer", {"artifact": path.name})
        moved = store.move(ticket.id, ticket.resume_phase or "triage", f"answer received ({path.name})")
    print(f"{moved.id}: answer recorded in {path.name}; back to {moved.phase}")
    return EXIT_OK


def cmd_feedback(args: argparse.Namespace) -> int:
    with open_store(args.project_root) as store:
        ticket = store.get(args.ticket)
        if ticket.phase not in FEEDBACK_PHASES or ticket.cycle < 1:
            raise IllegalTransition(
                f"{ticket.id} is in {ticket.phase} (cycle {ticket.cycle}); feedback starts a new"
                " implement cycle and needs a ticket that has been implemented at least once"
            )
        path = _next_artifact(store, ticket.id, "feedback")
        _write(path, f"VERDICT: FEEDBACK\n\nOwner feedback for cycle {ticket.cycle + 1}:\n\n{_fenced(args.text)}\n")
        store.event(ticket.id, "feedback", {"artifact": path.name})
        cycle = ticket.cycle + 1
        moved = store.move(
            ticket.id,
            "implement",
            f"owner feedback in {path.name}",
            cycle=cycle,
            max_cycles=max(ticket.max_cycles, cycle),
        )
    print(f"{moved.id}: feedback recorded in {path.name}; implement cycle {moved.cycle}")
    return EXIT_OK


def cmd_decline(args: argparse.Namespace) -> int:
    with open_store(args.project_root) as store:
        moved = store.move(args.ticket, "declined", f"declined by owner: {args.reason}")
    _cleanup_worktree(args.project_root, moved)
    print(f"{moved.id}: declined")
    return EXIT_OK


def _cleanup_worktree(root: Path, ticket: Ticket) -> None:
    if not ticket.worktree.exists():
        return
    from agent_factory.gitops import leftover_event, remove_worktree

    try:
        leftover = remove_worktree(load_config(root), ticket)
    except (ConfigError, GitError) as exc:
        print(f"note: worktree {ticket.worktree} was kept ({exc})", file=sys.stderr)
        return
    if leftover:
        print(f"WARN: {len(leftover)} path(s) left under {ticket.worktree}: {leftover[0]}", file=sys.stderr)
        with open_store(root) as store:
            store.event(ticket.id, "worktree.leftover", leftover_event(ticket.worktree, leftover))


def retry_ticket(store: Store, ticket: Ticket, note: str) -> Ticket:
    """Resume a needs-owner ticket where it stopped (`forge retry`, or an approval mirrored from Mahmoud OS)."""
    if ticket.phase != "needs-owner":
        raise IllegalTransition(f"{ticket.id} is in {ticket.phase}; retry applies to needs-owner tickets")
    target = ticket.resume_phase or "triage"
    fields: dict[str, Any] = {}
    last = store.last_event(ticket.id, "move")
    if target == "implement" and last and last["data"].get("reason") == "cycle-limit":
        fields = {"cycle": ticket.cycle + 1, "max_cycles": max(ticket.max_cycles, ticket.cycle + 1)}
    return store.move(ticket.id, target, note, **fields)


def cmd_retry(args: argparse.Namespace) -> int:
    with open_store(args.project_root) as store:
        moved = retry_ticket(store, store.get(args.ticket), "retry requested by owner")
    print(f"{moved.id}: retrying {moved.phase} (cycle {moved.cycle}/{moved.max_cycles})")
    return EXIT_OK


def cmd_land(args: argparse.Namespace) -> int:
    from agent_factory.github import GitHub
    from agent_factory.land import try_land

    cfg = load_config(args.project_root)
    with open_store(args.project_root) as store:
        ticket = store.get(args.ticket)
        if ticket.phase == "needs-owner" and ticket.resume_phase == "land":
            ticket = store.move(ticket.id, "land", "landing re-check requested by owner")
        elif ticket.phase != "land":
            raise IllegalTransition(
                f"{ticket.id} is in {ticket.phase}; only tickets in land (or waiting on the owner"
                " after landing) can be landed"
            )
        outcome = try_land(cfg, store, GitHub(cfg), ticket)
        final = store.get(ticket.id)
    print(f"{final.id}: {outcome}" + (f" — {final.note}" if final.note else ""))
    return {"landed": EXIT_OK, "wait": EXIT_WAITING}.get(outcome, EXIT_ERROR)


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("version", help="print the forge version")
    parser.set_defaults(func=cmd_version)

    parser = subparsers.add_parser("status", help="list tickets by phase")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.set_defaults(func=cmd_status)

    parser = subparsers.add_parser("show", help="show one ticket with its events, attempts and artifacts")
    parser.add_argument("ticket")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.set_defaults(func=cmd_show)

    owner_commands = (
        ("answer", cmd_answer, "answer the questions of a needs-input ticket", "text"),
        ("feedback", cmd_feedback, "send owner feedback and start a new implement cycle", "text"),
        ("decline", cmd_decline, "decline a ticket", "reason"),
        ("retry", cmd_retry, "resume a needs-owner ticket where it stopped", None),
        ("land", cmd_land, "re-check the landing conditions of a ticket now", None),
    )
    for name, handler, summary, text_arg in owner_commands:
        parser = subparsers.add_parser(name, help=summary)
        parser.add_argument("ticket")
        if text_arg:
            parser.add_argument(text_arg)
        parser.set_defaults(func=handler)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="forge", description="Run AI coding agents as a gated delivery pipeline.")
    parser.add_argument("--version", action=_VersionAction)
    parser.add_argument(
        "--project", type=Path, default=None, help="project root (default: nearest directory containing .forge/)"
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    register(subparsers)
    for name in PLUGGED_MODULES:
        module = _optional_module(name)
        if module is not None and hasattr(module, "register"):
            module.register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "func", None)
    if handler is None:
        parser.print_help()
        return EXIT_ENV
    args.project_root = find_project_root(args.project)
    try:
        code = handler(args)
    except ConfigError as exc:
        print(f"forge: configuration error: {exc}", file=sys.stderr)
        return EXIT_ENV
    except UnknownTicket as exc:
        print(f"forge: unknown ticket {exc.args[0]}", file=sys.stderr)
        return EXIT_ERROR
    except (IllegalTransition, ValueError, GitError, GitHubError) as exc:
        print(f"forge: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return 130
    return EXIT_OK if code is None else int(code)

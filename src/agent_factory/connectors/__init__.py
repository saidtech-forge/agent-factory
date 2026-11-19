# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Optional connectors (design section 9). This package imports no connector module until one is enabled:
`load(cfg)` returns None for a disabled connector without importing `connectors.base` or `connectors.mahmoud_os`.

CLI: `forge connector test` (read-only probe), `forge connector status` (config, outbox, recent fallbacks) and
`forge connector sync` (the pass `forge run` makes between iterations, for use outside a run).
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

MAHMOUD_OS = "mahmoud-os"


def settings(cfg: Any) -> Any:
    """The enabled Mahmoud OS connector settings, or None."""
    found = (getattr(cfg, "connectors", None) or {}).get(MAHMOUD_OS)
    return found if found is not None and found.enabled else None


def load(cfg: Any) -> Any:
    found = settings(cfg)
    if found is None:
        return None
    from agent_factory.connectors.mahmoud_os import MahmoudOS

    return MahmoudOS(cfg, found)


def _open(args: argparse.Namespace) -> tuple[Any, Any]:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    cfg = load_config(args.project_root)
    store = open_store(args.project_root) if (args.project_root / ".forge" / "state").is_dir() else None
    return cfg, store


def cmd_test(args: argparse.Namespace) -> int:
    cfg, store = _open(args)
    if store is not None:
        store.close()
    connector = load(cfg)
    if connector is None:
        print("forge connector test: [connectors.mahmoud-os] is not enabled", file=sys.stderr)
        return 2
    results = connector.check()
    if args.json:
        print(json.dumps([{"check": n, "ok": ok, "detail": d} for n, ok, d in results], indent=2))
    else:
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:<12} {detail}")
    return 0 if all(ok for _, ok, _ in results) else 1


def status(cfg: Any, store: Any) -> dict[str, Any]:
    found = (getattr(cfg, "connectors", None) or {}).get(MAHMOUD_OS)
    data: dict[str, Any] = {"configured": found is not None, "enabled": bool(found and found.enabled)}
    if found is None:
        return data
    from agent_factory.connectors.base import read_token

    data.update(
        base_url=found.base_url,
        use=list(found.use),
        token_env=found.token_env,
        token_keyring=getattr(found, "token_keyring", None),
        token_present=read_token(found.token_env, getattr(found, "token_keyring", None)) is not None,
        accept_decisions=found.accept_decisions,
        send_body=found.send_body,
    )
    if store is not None:
        from agent_factory.connectors.base import pending

        data["outbox"] = [{"id": j.id, "op": j.op, "failures": j.failures} for j in pending(store)]
        data["unreconciled_reservations"] = [
            {"ticket": e["ticket_id"], **{k: e["data"][k] for k in ("ledger_id", "units", "invocation_id")}}
            for e in store.events(None, "connector.allowance-unknown")
        ]
        data["recent_fallbacks"] = [
            {"ts": e["ts"], "ticket": e["ticket_id"], **e["data"]}
            for e in store.events(None, "connector.fallback")[-10:]
        ]
    return data


def cmd_status(args: argparse.Namespace) -> int:
    cfg, store = _open(args)
    try:
        data = status(cfg, store)
    finally:
        if store is not None:
            store.close()
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if not data["configured"]:
        print("Mahmoud OS connector: not configured")
        return 0
    print(f"Mahmoud OS connector: {'enabled' if data['enabled'] else 'disabled'} ({data['base_url'] or 'no base_url'})")
    print(
        f"  use: {', '.join(data['use'])}; accept_decisions={data['accept_decisions']}; send_body={data['send_body']}"
    )
    print(f"  token: {data['token_env']} {'set' if data['token_present'] else 'NOT set'}")
    for job in data.get("outbox", []):
        print(f"  queued: {job['id']} ({job['op']}, {job['failures']} failure(s))")
    for item in data.get("unreconciled_reservations", []):
        print(
            f"  reservation outcome unknown: {item['ticket']} {item['units']} units on ledger {item['ledger_id']}"
            f" (invocation_id {item['invocation_id']}); release it in Mahmoud OS if it exists"
        )
    for item in data.get("recent_fallbacks", []):
        print(f"  fallback {item['ts']} {item.get('ticket') or '-'} {item['use']}: {item['reason']}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    import os
    import socket

    from agent_factory.cli import _cleanup_worktree

    cfg, store = _open(args)
    if store is None:
        print("forge connector sync: not a forge project (run `forge init`)", file=sys.stderr)
        return 2
    try:
        connector = load(cfg)
        if connector is None:
            print("forge connector sync: [connectors.mahmoud-os] is not enabled", file=sys.stderr)
            return 2
        # the run lock makes this the only sender: two senders could deliver the same queued create twice
        if not store.acquire_run_lock(f"{socket.gethostname()}:{os.getpid()}:connector-sync"):
            lock = store.lock_info() or {}
            print(f"forge connector sync: {lock.get('owner', 'another process')} holds the project lock; it syncs")
            return 3
        try:
            count = connector.sync_skills(store)
            decisions = connector.sync(store)
            settled = connector.settle(store, decisions, lambda t: _cleanup_worktree(args.project_root, t))
            for decision, phase in settled:
                print(f"{decision.ticket_id}: {decision.status} in Mahmoud OS -> {phase}")
            from agent_factory.connectors.base import pending

            left = len(pending(store))
        finally:
            store.release_run_lock()
        print(f"skills: {'not synced' if count is None else count}; queued writes left: {left}")
        if connector.circuit.open:
            print(f"connector off: {connector.circuit.reason}", file=sys.stderr)
            return 1
        return 0
    finally:
        store.close()


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("connector", help="the optional Mahmoud OS connector")
    sub = parser.add_subparsers(dest="connector_command", metavar="<action>", required=True)
    test = sub.add_parser("test", help="probe the configured Mahmoud OS API read-only")
    test.add_argument("--json", action="store_true")
    test.set_defaults(func=cmd_test)
    show = sub.add_parser("status", help="connector config, queued writes and recent fallbacks")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=cmd_status)
    sync = sub.add_parser("sync", help="sync skills, deliver queued writes and act on remote decisions now")
    sync.set_defaults(func=cmd_sync)

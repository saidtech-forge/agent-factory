# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Opt-in live smoke test of the Mahmoud OS connector against a real Mahmoud OS API. Never run by CI.

    FORGE_MOS_SMOKE_URL=https://mos.example:8446 FORGE_MOS_TOKEN=... [FORGE_MOS_PROJECT_ID=<uuid>] \
        python scripts/mos_live_smoke.py

Read-only: GET /health, the project, the workflow list and the project's skills, through the connector's own HTTP
client (bearer token, no redirects). Every response is checked against the vendored OpenAPI subset
(tests/fixtures/mahmoud_os/openapi.json), so a live API that drifted from the contract fails here first.
Exit 0 = every check passed, 1 = a check failed, 2 = not configured (no URL or no token: nothing is called).
The token is never printed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests" / "fixtures")]

from mos_stub import response_schema, validate  # noqa: E402

from agent_factory import __version__  # noqa: E402
from agent_factory.connectors.base import ConnectorError, Http, read_token  # noqa: E402
from agent_factory.connectors.mahmoud_os import OPERATIONS  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="read-only live smoke test of the Mahmoud OS API")
    parser.add_argument("--url-env", default="FORGE_MOS_SMOKE_URL")
    parser.add_argument("--token-env", default="FORGE_MOS_TOKEN")
    parser.add_argument("--project-env", default="FORGE_MOS_PROJECT_ID")
    parser.add_argument("--token-keyring", default=None, help="keyring service to read the token from")
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args(argv)
    url = (os.environ.get(args.url_env) or "").strip()
    if not url:
        print(f"SKIPPED: set ${args.url_env} to the Mahmoud OS API base URL to run the live smoke test")
        return 2
    token = read_token(args.token_env, args.token_keyring)
    if token is None:
        print(f"SKIPPED: no token in ${args.token_env}" + (" or the keyring" if args.token_keyring else ""))
        return 2
    project = (os.environ.get(args.project_env) or "").strip()
    http = Http(
        url, args.timeout, lambda: read_token(args.token_env, args.token_keyring), f"agent-factory/{__version__}"
    )
    checks: list[tuple[str, str, dict, dict]] = [("health", "health", {}, {}), ("workflows", "workflows.list", {}, {})]
    if project:
        checks.insert(1, ("project", "project.get", {"project_id": project}, {}))
        checks.append(("skills", "skills.list", {}, {"project_id": project}))
    failed = 0
    for name, op, params, query in checks:
        method, template = OPERATIONS[op]
        try:
            data = http.call(method, template.format(**params), query=query or None)
        except ConnectorError as exc:
            failed += 1
            print(f"FAIL {name:<10} {exc.kind}: {exc.detail}")
            continue
        problems = validate(response_schema(op, 200), data)
        failed += bool(problems)
        summary = f"{len(data)} item(s)" if isinstance(data, list) else "ok"
        print(f"{'FAIL' if problems else 'OK  '} {name:<10} {problems[0] if problems else summary}")
    if not project:
        print(f"note: set ${args.project_env} to also check the project and its skills")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

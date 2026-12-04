# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""A/B harness for the prompt layouts (owner decision W8, design P2.1): `forge ab prompts`.

Replays tickets through both `[prompts] layout` values on one runtime and records, per call, the prompt size, the
shared prefix with the first call of its fan-out, the normalised usage (prompt / cache-read / cache-write / fresh
input / output tokens), USD, latency and the verdict. The tickets are a deterministic fixture set or the recorded
tickets of a forge project (`--source recorded --from <project>`: the artifacts of the reviewed cycle, its reviews and
signoff, the change block of the review prompt, and the code of the ticket's branch at the commit the review saw, so
only tickets whose reviewed commit is still on their `forge/<id>` branch are replayed). Everything runs in a scratch
project (a local clone, on the source's base branch, for recorded
tickets); nothing in the source project is written.

Per ticket and layout the calls are, in order: the review panel of the ticket's risk and surfaces, then the signer
(one fan-out, `review`), then `--seats` council seats (fan-out `council`). Calls run one after another, so call 2..N
of a fan-out can read what call 1 wrote to the provider cache. The layout order alternates per ticket.

Token normalisation (design context-economy section 2, P1.3): the adapters' normalised records. Claude and OpenCode
report `input_tokens` without the cache tokens, so prompt = input + cache_read + cache_write; Codex and Hermes report
`input_tokens` with them, so prompt = input. Other runtimes are reported as given (`fresh_input_tokens` empty).
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import os
import re
import secrets
import statistics
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_factory import envlist, gitops, roles
from agent_factory.gitops import HOOKS_OFF, git_env

FIELDS = (
    "ticket",
    "layout",
    "fanout",
    "position",
    "role",
    "seat",
    "runtime",
    "model",
    "prompt_chars",
    "shared_prefix_chars",
    "prompt_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "fresh_input_tokens",
    "output_tokens",
    "usd",
    "cost_source",
    "latency_s",
    "exit_code",
    "verdict",
    "valid",
    "detail",
)
DEFAULT_SEATS = ("qa-lead", "solution-architect", "security-engineer", "product-owner", "db-engineer")
STEPS = ("review", "council")


@dataclass(frozen=True)
class Case:
    """One ticket to replay: request, risk, artifacts (name -> text), files committed on the ticket branch, or a
    recorded change summary used instead of the worktree diff."""

    name: str
    title: str
    request: str
    risk: str
    surfaces: tuple[str, ...]
    artifacts: dict[str, str]
    files: dict[str, str] = dataclasses.field(default_factory=dict)
    change: str | None = None
    source: str = "ab"
    ref: str = ""
    tag: str | None = None  # the recorded commit tag (`<id>, <source>:<ref>`), rewritten to the scratch ticket's
    repo: Path | None = None  # recorded tickets: the source project, cloned so the worktree holds the reviewed code
    head: str | None = None  # the commit the ticket's branch points at in `repo`


# ---------------------------------------------------------------------------------------------------------------
# Usage normalisation


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def normalise(kind: str, usage: dict | None) -> dict[str, int | None]:
    """prompt / cache-read / cache-write / fresh-input / output tokens of one call, per the CLI's convention (the
    adapter's normalised record, design P1.3)."""
    from agent_factory.runtimes import BUILTINS
    from agent_factory.runtimes.base import normalised_usage

    usage = usage or {}
    record = usage.get("normalised")
    if not isinstance(record, dict):
        adapter = BUILTINS.get(kind)
        record = adapter.normalise(usage) if adapter else normalised_usage(usage, None)
    record = record or {}
    return {
        "prompt_tokens": _int(record.get("prompt_total")),
        "cache_read_tokens": _int(record.get("cache_read")),
        "cache_write_tokens": _int(record.get("cache_write")),
        "fresh_input_tokens": _int(record.get("fresh_input")),
        "output_tokens": _int(record.get("output")),
    }


# ---------------------------------------------------------------------------------------------------------------
# Tickets: a deterministic fixture set, or a forge project's recorded tickets

_TOPICS = (
    ("csv export", "Add a CSV export of the orders list", "medium", ("data",)),
    ("pagination", "Fix the off-by-one in the paginated search results", "low", ()),
    ("rate limit", "Add a per-user rate limit to the public API", "high", ("security",)),
)


def _module(topic: str, index: int) -> str:
    """A deterministic module of about 4,000 characters, so a pack clears the providers' 1,024-token cache minimum."""
    slug = re.sub(r"\W+", "_", topic)
    parts = [f'"""{topic.capitalize()} helpers (fixture {index})."""', "", "from __future__ import annotations", ""]
    for n in range(1, 13):
        parts += [
            "",
            f"def {slug}_step_{n}(items: list[dict], limit: int = {n * 10}) -> list[dict]:",
            f'    """Step {n} of the {topic} flow: keep the first `limit` items whose score is at least {n}."""',
            "    if limit < 0:",
            '        raise ValueError("limit must not be negative")',
            f'    kept = [item for item in items if item.get("score", 0) >= {n}]',
            "    return kept[:limit]",
        ]
    return "\n".join(parts) + "\n"


def _tests(topic: str) -> str:
    slug = re.sub(r"\W+", "_", topic)
    parts = [f"from app.{slug} import " + ", ".join(f"{slug}_step_{n}" for n in (1, 2, 3)), ""]
    for n in (1, 2, 3):
        parts += [
            "",
            f"def test_step_{n}_keeps_scores_at_least_{n}():",
            f'    items = [{{"score": {n - 1}}}, {{"score": {n}}}, {{"score": {n + 1}}}]',
            f'    assert {slug}_step_{n}(items) == [{{"score": {n}}}, {{"score": {n + 1}}}]',
        ]
    return "\n".join(parts) + "\n"


def fixture_cases(count: int) -> list[Case]:
    """`count` deterministic tickets (three topics in turn, numbered so that no two tickets are identical)."""
    cases = []
    for index in range(1, count + 1):
        topic, title, risk, surfaces = _TOPICS[(index - 1) % len(_TOPICS)]
        slug = re.sub(r"\W+", "_", topic)
        surface_field = ",".join(surfaces) or "none"
        request = (
            f"{title} (fixture {index}).\n\nWhy: support asked for it twice this month. Keep the change small, add"
            f" tests for every acceptance criterion and do not touch the CI configuration.\n"
        )
        artifacts = {
            "triage.md": f"VERDICT: ACCEPT risk={risk} surfaces={surface_field}\n\nScope: {title.lower()}; nothing"
            " else. Out of scope: UI changes.\n",
            "plan.md": (
                f"VERDICT: PLANNED\n\nPlan for {topic}.\n\n- AC1: `{slug}_step_1` keeps items scored 1 or more,"
                f" tested by test_step_1_keeps_scores_at_least_1.\n- AC2: a negative limit raises ValueError.\n"
                f"- AC3: steps 2 and 3 filter by their own threshold.\n\nFiles: app/{slug}.py, tests/test_{slug}.py.\n"
            ),
            "build-1.md": f"VERDICT: READY\n\nImplemented {topic} in app/{slug}.py with tests; all checks pass.\n",
            "verify-1.md": "VERDICT: PASS\n\nAll configured checks passed.\n",
        }
        # the review panel's own artifacts, so the signer and the council judge with the evidence production gives them
        panel = [*roles.DEFAULT_PANEL[risk], *(r for s in surfaces for r in roles.DEFAULT_PANEL.get(s, []))]
        for reviewer in dict.fromkeys(panel):
            name = reviewer.removeprefix("reviewer-")
            artifacts[f"review-1-{name}.md"] = f"VERDICT: PASS\n\n{name.capitalize()} review: every criterion holds.\n"
        files = {f"app/{slug}.py": _module(topic, index), f"tests/test_{slug}.py": _tests(topic)}
        cases.append(Case(f"F{index}", f"{title} (fixture {index})", request, risk, surfaces, artifacts, files))
    return cases


_CHANGE = re.compile(r"<<<BEGIN CHANGE-([0-9a-f]+)>>>\n(.*?)\n<<<END CHANGE-\1>>>", re.S)
_TITLE = re.compile(r"^- Title: (.*)$", re.M)
_SOURCE = re.compile(r"^- Source: (\S+) (.+)$", re.M)
_CYCLE = re.compile(r"-c(\d+)-\d+\.prompt\.md$")
_TIP = re.compile(r"^Commits on the branch:\n([0-9a-f]{7,40}) ", re.M)  # `git log --oneline`: newest commit first


def reviewed_commit(project: Path, ticket_id: str, change: str) -> str | None:
    """The commit a recorded review saw: the newest line of the `Commits on the branch` log of its change block,
    resolved in `project` and required to be on the ticket's branch. None when it cannot be established."""
    found = _TIP.search(change)
    tip = _rev(project, found.group(1)) if found else None
    if tip is None:
        return None
    for ref in (f"refs/heads/forge/{ticket_id}", f"refs/remotes/origin/forge/{ticket_id}"):
        if (
            _rev(project, ref)
            and subprocess.run(
                ["git", *HOOKS_OFF, "-C", str(project), "merge-base", "--is-ancestor", tip, ref],
                capture_output=True,
                check=False,
                env=git_env(["merge-base"]),
            ).returncode
            == 0
        ):
            return tip
    return None


def recorded_cases(project: Path, count: int) -> list[Case]:
    """The first `count` recorded tickets of a forge project that reached review: their request, triage, plan,
    build and verify artifacts of the last cycle, and the change block of their last recorded review prompt."""
    root = Path(project) / ".forge" / "state" / "tickets"
    cases = []
    folders = [p for p in root.iterdir() if p.is_dir()] if root.is_dir() else []
    folders.sort(key=lambda p: (len(p.name), p.name))
    for folder in folders:
        prompts = sorted(
            (folder / "logs").glob("*-c*-*.prompt.md"), key=lambda p: int(p.stem.split("-")[-1].split(".")[0])
        ) if (folder / "logs").is_dir() else []  # fmt: skip
        reviews = [
            p for p in reversed(prompts) if p.name.startswith(("reviewer-", "signer-")) and _CYCLE.search(p.name)
        ]
        # the newest review prompt with a change block fixes the cycle: its diff is replayed with that cycle's build
        found = next(
            ((p, m) for p in reviews if (m := _CHANGE.search(p.read_text(encoding="utf-8", errors="replace")))), None
        )
        if found is None or not (folder / "triage.md").is_file():
            continue
        source_prompt, change = found[0], found[1].group(2)
        cycle = int(_CYCLE.search(source_prompt.name).group(1))
        if not (folder / f"build-{cycle}.md").is_file():
            continue
        names = ("triage.md", "plan.md", f"build-{cycle}.md", f"verify-{cycle}.md")
        reviews_of_cycle = sorted(p.name for p in folder.glob(f"review-{cycle}-*.md"))
        artifacts = {
            # replayed as cycle 1; the signer and the council get the recorded reviews and signoff, the same in both
            # layouts, as production gives them the reviews and signoff of their cycle
            re.sub(rf"^(build|verify|review)-{cycle}(?=[-.])", r"\1-1", n): (folder / n).read_text(encoding="utf-8")
            for n in (*names, *reviews_of_cycle, "signoff.md")
            if (folder / n).is_file()
        }
        try:
            risk, surfaces = roles.triage_fields(artifacts["triage.md"])
        except roles.VerdictError:
            continue
        text = source_prompt.read_text(encoding="utf-8", errors="replace")
        title = m.group(1) if (m := _TITLE.search(text)) else folder.name
        source, ref = (m.group(1), m.group(2).strip()) if (m := _SOURCE.search(text)) else ("ab", folder.name)
        request = (folder / "source.md").read_text(encoding="utf-8") if (folder / "source.md").is_file() else title
        # the reviewers read the code, not only the diff: replay the commit the review prompt names as the tip of the
        # branch (the branch may have moved on since), and only when it is still reachable from the ticket's branch
        head = reviewed_commit(Path(project), folder.name, change)
        if head is None:
            continue
        cases.append(
            Case(folder.name, title, request, risk or "medium", tuple(surfaces), artifacts, change=change,
                 source=source, ref=ref, tag=f"{folder.name}, {source}:{ref}", repo=Path(project), head=head)
        )  # fmt: skip
        if len(cases) == count:
            break
    return cases


# ---------------------------------------------------------------------------------------------------------------
# Scratch project


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *HOOKS_OFF, "-C", str(cwd), *args], check=True, capture_output=True, env=git_env(args))


def _rev(repo: Path, ref: str) -> str | None:
    proc = subprocess.run(
        ["git", *HOOKS_OFF, "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
        env=git_env(["rev-parse"]),
    )
    return proc.stdout.strip() or None


def scratch_project(folder: Path, source: Path | None = None, base: str | None = None) -> Path:
    """An empty project with a local bare origin, like the one `forge init` expects; with `source`, a local clone of
    that project instead (its origin is the source checkout, which is only read), so recorded tickets replay with
    their code. The clone is put on `base`, the source's configured base branch, not on whatever branch the source
    happens to have checked out (a ticket branch the scratch tickets would then try to check out a second time)."""
    origin, project = folder / "origin.git", folder / "project"
    if source is not None:
        subprocess.run(
            ["git", *HOOKS_OFF, "clone", "-q", "--no-hardlinks", str(source), str(project)],
            check=True,
            capture_output=True,
            env=git_env(["clone"]),
        )
        if base:
            done = subprocess.run(
                ["git", *HOOKS_OFF, "-C", str(project), "checkout", "-q", base],
                capture_output=True,
                text=True,
                env=git_env(["checkout"]),
            )
            if done.returncode != 0:
                raise ValueError(f"the base branch {base!r} of {source} is not in its clone: {done.stderr.strip()}")
        exclude = project / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n.forge/state/\n")
        return project
    subprocess.run(
        ["git", *HOOKS_OFF, "init", "-q", "--bare", "-b", "main", str(origin)],
        check=True,
        capture_output=True,
        env=git_env(["init"]),
    )
    _git(folder, "init", "-q", "-b", "main", str(project))
    (project / ".gitignore").write_text(".forge/state/\n", encoding="utf-8", newline="\n")
    (project / "README.md").write_text("A/B scratch project\n", encoding="utf-8", newline="\n")
    for args in (
        ("add", "-A"),
        ("-c", "user.name=forge-ab", "-c", "user.email=forge-ab@example.invalid", "commit", "-q", "-m", "chore: init"),
        ("remote", "add", "origin", str(origin)),
        ("push", "-q", "origin", "main"),
        ("fetch", "-q", "--no-tags", "origin"),
    ):
        _git(project, *args)
    return project


def stage(cfg: Any, store: Any, case: Case) -> tuple[Any, Case]:
    """Create the case's ticket in the scratch store, at review of cycle 1, with its artifacts and branch. A recorded
    ticket keeps its source and ref, and its recorded commit tag is rewritten to the scratch ticket's id in the change
    and the artifacts (the same text for both layouts), so the replay never shows a commit naming another ticket."""
    from agent_factory import gitops

    ticket = store.create_ticket(case.source, case.ref or case.name, case.title, case.request)
    ticket = store.update(ticket.id, risk=case.risk, surfaces=list(case.surfaces))
    if case.tag:
        tag = roles.commit_tag(ticket)
        case = dataclasses.replace(
            case,
            change=case.change.replace(f"({case.tag})", f"({tag})") if case.change else case.change,
            artifacts={name: text.replace(f"({case.tag})", f"({tag})") for name, text in case.artifacts.items()},
        )
    adir = Path(store.artifact_dir(ticket.id))
    for name, text in case.artifacts.items():  # named for cycle 1 (recorded_cases renames the replayed cycle)
        (adir / name).write_text(text, encoding="utf-8", newline="\n")
    worktree = gitops.ensure_worktree(cfg, ticket)
    if case.head:  # the code the recorded reviewers read: the ticket branch of the cloned source project
        _git(worktree, "reset", "-q", "--hard", case.head)
    if case.files:
        for path, text in case.files.items():
            (worktree / path).parent.mkdir(parents=True, exist_ok=True)
            (worktree / path).write_text(text, encoding="utf-8", newline="\n")
        _git(worktree, "add", "-A")
        identity = ("-c", "user.name=forge-ab", "-c", "user.email=forge-ab@example.invalid")
        _git(worktree, *identity, "commit", "-q", "-m", f"feat: {case.title.lower()} ({roles.commit_tag(ticket)})")
    return ticket, case


# ---------------------------------------------------------------------------------------------------------------
# Calls


@dataclass(frozen=True)
class Call:
    fanout: str
    role: str
    seat: str = ""
    persona: str | None = None


def plan_calls(cfg: Any, ticket: Any, seats: int, steps: Sequence[str]) -> list[Call]:
    from agent_factory.ext import council, council_run

    calls: list[Call] = []
    if "review" in steps:
        calls += [Call("review", role) for role in roles.panel_for(cfg, ticket)]
        calls.append(Call("review", "signer"))
    if "council" in steps and seats:
        library = {p.name: p for p in council.builtin_personas()}
        for name in [n for n in DEFAULT_SEATS if n in library][:seats]:
            seat = SimpleNamespace(seat=name, advisory=False, decisive=False)
            calls.append(Call("council", "council", name, council_run.persona_section(library[name], seat)))
    return calls


Runner = Callable[[str, Path, Path], Any]

VIOLATION = "read-only-violation"  # the detail of a call after which a watched checkout differed (never a verdict)
NOT_RESTORED = "checkout not restored"
MAX_VIOLATIONS = 2  # a case whose runtime keeps editing the checkout is stopped at the second violation


def is_violation(row: dict[str, Any]) -> bool:
    return str(row.get("detail", "")).startswith(VIOLATION)


def case_aborted(rows: Sequence[dict[str, Any]]) -> bool:
    """A case stops once a checkout could not be restored or the runtime violated read-only again."""
    flagged = [r for r in rows if is_violation(r)]
    return len(flagged) >= MAX_VIOLATIONS or any(NOT_RESTORED in str(r["detail"]) for r in flagged)


def checkout_state(path: Path) -> tuple[str | None, str]:
    """(branch, commit) a checkout is on, to put it back after a call that moved or committed."""
    from agent_factory import gitops

    branch = gitops.git(path, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip() or None
    head = gitops.git(path, "rev-parse", "--verify", "--quiet", "HEAD", check=False).stdout.strip()
    return branch, head


def restore_checkouts(states: dict[Path, tuple[str | None, str]], before: dict[str, str]) -> bool:
    """Put every checkout back on its pre-call branch and commit, without tracked or untracked changes (ignored files,
    the forge state, stay). True when each checkout then matches its pre-call snapshot again."""
    from agent_factory import agent, gitops

    try:
        for path, (branch, head) in states.items():
            if not head:
                return False
            if branch:
                gitops.git(path, "checkout", "-q", "-f", branch.removeprefix("refs/heads/"))
            else:
                gitops.git(path, "checkout", "-q", "-f", "--detach", head)
            gitops.git(path, "reset", "-q", "--hard", head)
            gitops.git(path, "clean", "-q", "-ffd")
        return not agent.changed_since(before, list(states))
    except (gitops.GitError, OSError):
        return False


def run_case(
    cfg: Any,
    store: Any,
    ticket: Any,
    case: Case,
    layout: str,
    calls: Sequence[Call],
    runtime: Any,
    kind: str,
    model: str | None,
    profile: str | None,
    timeout_s: int,
    logs: Path,
    *,
    stop: Callable[[Sequence[dict[str, Any]]], bool] = lambda _rows: False,
) -> list[dict[str, Any]]:
    from agent_factory import agent
    from agent_factory.ext import budget
    from agent_factory.runtimes import READ_ONLY

    layout_cfg = dataclasses.replace(cfg, prompt_layout=layout)
    rows: list[dict[str, Any]] = []
    first: dict[str, str] = {}
    positions: dict[str, int] = {}
    worktree = Path(ticket.worktree)
    watched = list(dict.fromkeys([worktree, Path(cfg.project_root)]))  # what `_attempt_slot` watches for a reviewer
    for call in calls:
        if stop(rows) or case_aborted(rows):
            break
        prompt = roles.build_prompt(layout_cfg, store, ticket, call.role, 1, persona=call.persona, change=case.change)
        positions[call.fanout] = positions.get(call.fanout, 0) + 1
        head = first.setdefault(call.fanout, prompt)
        label = f"{case.name}-{layout}-{call.fanout}{positions[call.fanout]}-{call.seat or call.role}"
        log_path = logs / f"{label}.log"
        states = {path: checkout_state(path) for path in watched}
        policy = envlist.load(Path(cfg.project_root), cfg.base_branch).role(runtime.name, call.role)
        # like production (E-2), the call runs in a throwaway checkout of the replayed head, hooks off
        dest = gitops.review_checkout_dir(Path(cfg.project_root) / ".forge" / "state") / f"ab-{secrets.token_hex(3)}"
        with gitops.review_checkout(Path(cfg.project_root), worktree, dest) as review:
            before = agent.snapshots([review, *watched])
            started = time.perf_counter()
            result = runtime.run(prompt, review, READ_ONLY, model, profile, timeout_s, log_path, policy=policy)
            latency = time.perf_counter() - started
            changed = agent.changed_since(before, [review, *watched])
        context = {"persona": call.seat} if call.role == "council" else None
        restored = True
        if changed:
            restored = restore_checkouts(states, before)  # the next call, and the other layout, see clean code
        # like a production attempt (agent.py): a changed checkout, a timed-out or a failed run is never a verdict
        if changed:
            ok = False
            verdict = f"{VIOLATION}{'' if restored else f' ({NOT_RESTORED})'}: changed {', '.join(changed)}"
        elif result.timed_out:
            ok, verdict = False, f"no result within {timeout_s}s"
        elif result.exit_code != 0:
            ok, verdict = False, f"{runtime.name} exited with {result.exit_code}"
        else:
            ok, verdict = roles.validate_artifact(call.role, result.final_text, context)
        usd, source = budget.attempt_cost(cfg, result.usage)
        rows.append(
            {
                "ticket": case.name,
                "layout": layout,
                "fanout": call.fanout,
                "position": positions[call.fanout],
                "role": call.role,
                "seat": call.seat,
                "runtime": runtime.name,
                "model": (result.usage or {}).get("model") or model or "",
                "prompt_chars": len(prompt),
                "shared_prefix_chars": len(os.path.commonprefix([head, prompt])),
                **normalise(kind, result.usage),
                "usd": usd,
                "cost_source": source,
                "latency_s": round(latency, 3),
                "exit_code": result.exit_code,
                "verdict": verdict if ok else "",
                "valid": ok,
                "detail": "" if ok else verdict[:200],
            }
        )
    return rows


# ---------------------------------------------------------------------------------------------------------------
# Report


def _sum(rows: Iterable[dict[str, Any]], key: str) -> float:
    return sum(float(row[key]) for row in rows if row.get(key) not in (None, ""))


def _share(read: float, total: float) -> str:
    return f"{100 * read / total:.1f}%" if total else "n/a"


def agreement(rows: Sequence[dict[str, Any]]) -> tuple[int, int]:
    """(agreeing, compared): calls whose verdict word is the same in both layouts, among calls valid in both."""
    by_key: dict[tuple[str, str, str], dict[str, str]] = {}
    for row in rows:
        if row["valid"]:
            by_key.setdefault((row["ticket"], row["role"], row["seat"]), {})[row["layout"]] = row["verdict"]
    pairs = [v for v in by_key.values() if len(v) == len(roles.PROMPT_LAYOUTS)]
    return sum(1 for v in pairs if len(set(v.values())) == 1), len(pairs)


def _usd(rows: Sequence[dict[str, Any]]) -> str:
    """Total USD, or `unpriced` when no call reported or priced a cost (a subscription CLI)."""
    if rows and all(r["cost_source"] == "unpriced" for r in rows):
        return "unpriced"
    return f"{_sum(rows, 'usd'):.4f}"


def summary(rows: Sequence[dict[str, Any]], runtime: str, source: str, tickets: int) -> str:
    violations = [r for r in rows if is_violation(r)]
    rows = [r for r in rows if not is_violation(r)]  # a call that changed the checkout is no verdict and no cost sample
    lines = [
        f"# Prompt layout A/B: {runtime}, {tickets} ticket(s), {source}",
        "",
        "| Layout | Calls | Valid | Prompt tokens | Cache read | Uncached input | Cache write | Output"
        " | Cache-read share, calls 2..N | USD | Mean latency s | Mean shared prefix chars, calls 2..N |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for layout in roles.PROMPT_LAYOUTS:
        mine = [r for r in rows if r["layout"] == layout]
        later = [r for r in mine if int(r["position"]) > 1]
        prefix = statistics.mean(int(r["shared_prefix_chars"]) for r in later) if later else 0
        latency = statistics.mean(float(r["latency_s"]) for r in mine) if mine else 0
        priced = [r for r in mine if r.get("prompt_tokens") not in (None, "")]
        uncached = _sum(priced, "prompt_tokens") - _sum(priced, "cache_read_tokens")
        lines.append(
            f"| {layout} | {len(mine)} | {sum(1 for r in mine if r['valid'])} | {_sum(mine, 'prompt_tokens'):.0f}"
            f" | {_sum(mine, 'cache_read_tokens'):.0f} | {uncached:.0f} | {_sum(mine, 'cache_write_tokens'):.0f}"
            f" | {_sum(mine, 'output_tokens'):.0f}"
            f" | {_share(_sum(later, 'cache_read_tokens'), _sum(later, 'prompt_tokens'))}"
            f" | {_usd(mine)} | {latency:.1f} | {prefix:.0f} |"
        )
    agree, compared = agreement(rows)
    usd = {layout: _sum([r for r in rows if r["layout"] == layout], "usd") for layout in roles.PROMPT_LAYOUTS}
    first, second = usd[roles.PERSONA_FIRST], usd[roles.SHARED_PREFIX]
    delta = f"{100 * (second - first) / first:+.1f}%" if first else "n/a"
    lines += [
        "",
        f"- Verdict agreement between the layouts: {agree} of {compared} calls valid in both"
        + (f" ({100 * agree / compared:.0f}%)." if compared else "."),
        f"- USD shared-prefix vs persona-first: {delta}.",
        f"- Unpriced calls: {sum(1 for r in rows if r['cost_source'] == 'unpriced')}.",
        f"- Read-only violations: {len(violations)} call(s) changed a read-only checkout (put back before the next"
        " call); they are left out of the table, the agreement and the USD comparison.",
        "- Calls run one after another; the layout order alternates per ticket. Token counts are normalised per CLI"
        " (Claude and OpenCode: prompt = input + cache read + cache write; Codex and Hermes: prompt = input).",
    ]
    return "\n".join(lines) + "\n"


def write_outputs(rows: Sequence[dict[str, Any]], out: Path, text: str) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    csv_path, md_path = out / "prompt-ab.csv", out / "prompt-ab.md"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    md_path.write_text(text, encoding="utf-8", newline="\n")
    return csv_path, md_path


# ---------------------------------------------------------------------------------------------------------------
# Run


def run_ab(
    cfg: Any,
    cases: Sequence[Case],
    runtime_name: str,
    *,
    model: str | None = None,
    profile: str | None = None,
    seats: int = 3,
    steps: Sequence[str] = STEPS,
    timeout_s: int = 600,
    max_usd: float = 1.0,
    base_branch: str | None = None,
    work: Path,
    log: Callable[[str], None] = lambda _line: None,
) -> list[dict[str, Any]]:
    """Every case through both layouts on `runtime_name` (resolved in `cfg`). Stops before a call once the reported
    spend reaches `max_usd`. `base_branch` is the base branch of the project the recorded tickets come from (default:
    `cfg.base_branch`)."""
    from agent_factory.runtimes import get_runtime
    from agent_factory.state import Store

    sources = {case.repo for case in cases if case.repo is not None}
    if len(sources) > 1:
        raise ValueError("recorded tickets of one A/B run must come from one project")
    project = scratch_project(work, next(iter(sources), None), base_branch or cfg.base_branch)
    base = subprocess.run(
        ["git", *HOOKS_OFF, "-C", str(project), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        env=git_env(["rev-parse"]),
    ).stdout.strip()
    scratch_cfg = dataclasses.replace(
        cfg, project_root=project, base_branch=base, verify_commands=[], prompt_layout=roles.PERSONA_FIRST
    )
    runtime = get_runtime(scratch_cfg, runtime_name)
    kind = roles.runtime_identity(scratch_cfg, runtime_name)
    logs = work / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []

    def spent(current: Sequence[dict[str, Any]] = ()) -> bool:
        return _sum([*rows, *current], "usd") >= max_usd

    with Store(project) as store:
        for index, case in enumerate(cases):
            ticket, case = stage(scratch_cfg, store, case)
            calls = plan_calls(scratch_cfg, ticket, seats, steps)
            order = roles.PROMPT_LAYOUTS if index % 2 == 0 else tuple(reversed(roles.PROMPT_LAYOUTS))
            for layout in order:
                if spent():
                    log(f"stopped: spend reached ${max_usd:.2f}")
                    return rows
                new = run_case(
                    scratch_cfg, store, ticket, case, layout, calls, runtime, kind, model, profile, timeout_s, logs,
                    stop=spent,
                )  # fmt: skip
                rows += new
                log(f"{case.name} {layout}: {len(new)} calls, ${_sum(new, 'usd'):.4f}")
                if case_aborted(new):
                    log(f"{case.name}: stopped, the runtime changed the read-only checkout ({VIOLATION})")
                    break
    return rows


def cmd_ab(args: argparse.Namespace) -> int:
    from agent_factory.config import load_config, parse_config

    root = Path(args.project_root)
    cfg = load_config(root) if (root / ".forge" / "config.toml").is_file() else parse_config(root, "")
    source = Path(args.source_project) if args.source_project else root
    source_cfg = cfg
    if source != root and (source / ".forge" / "config.toml").is_file():
        source_cfg = load_config(source)  # the base branch of the project the tickets come from
    cases = fixture_cases(args.tickets) if args.source == "fixtures" else recorded_cases(source, args.tickets)
    if not cases:
        print(f"forge ab: no recorded ticket with a review prompt under {source}")
        return 1
    steps = tuple(s for s in args.steps.split(",") if s)
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        print(f"forge ab: unknown step(s) {', '.join(unknown)} (known: {', '.join(STEPS)})")
        return 2
    out = Path(args.out) if args.out else root / ".forge" / "state" / "ab" / time.strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory(prefix="forge-ab-", ignore_cleanup_errors=True) as scratch:
        rows = run_ab(
            cfg, cases, args.runtime, model=args.model, profile=args.profile, seats=args.seats, steps=steps,
            timeout_s=int(args.timeout_minutes * 60), max_usd=args.max_usd, base_branch=source_cfg.base_branch,
            work=Path(scratch), log=print,
        )  # fmt: skip
        text = summary(rows, args.runtime, args.source, len(cases))
        csv_path, md_path = write_outputs(rows, out, text)
        if args.keep_logs:
            import shutil

            shutil.copytree(Path(scratch) / "logs", out / "logs", dirs_exist_ok=True)
    print(text)
    print(f"CSV: {csv_path}\nSummary: {md_path}")
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("ab", help="A/B experiments (prompts: the two [prompts] layouts)")
    sub = parser.add_subparsers(dest="ab_command", metavar="<experiment>", required=True)
    prompts = sub.add_parser("prompts", help="replay tickets through both prompt layouts on one runtime")
    prompts.add_argument("--tickets", type=int, default=3, help="number of tickets to replay (default 3)")
    prompts.add_argument("--runtime", required=True, help="runtime name (built in or a [runtimes.<name>] entry)")
    prompts.add_argument("--model", default=None)
    prompts.add_argument("--profile", default=None, help="Hermes profile")
    prompts.add_argument("--source", choices=("fixtures", "recorded"), default="fixtures")
    prompts.add_argument("--from", dest="source_project", default=None, help="project with recorded tickets")
    prompts.add_argument("--seats", type=int, default=3, help="council seats per ticket (default 3)")
    prompts.add_argument("--steps", default="review,council", help="comma list of: review, council")
    prompts.add_argument("--timeout-minutes", type=float, default=10.0)
    prompts.add_argument("--max-usd", type=float, default=1.0, help="stop before a call once this much is spent")
    prompts.add_argument("--out", default=None, help="output folder (default .forge/state/ab/<timestamp>)")
    prompts.add_argument("--keep-logs", action="store_true", help="copy the prompts and CLI logs to the output")
    prompts.set_defaults(func=cmd_ab)
